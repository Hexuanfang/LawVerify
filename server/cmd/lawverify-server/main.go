package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const maxMessage = 16 * 1024 * 1024
const maxFile = 100 * 1024 * 1024

var stageName = regexp.MustCompile(`^input-[0-9]+\.[a-z0-9]{1,12}$`)

type request struct {
	ProtocolVersion  int             `json:"protocolVersion"`
	Page             int             `json:"page"`
	Op               string          `json:"op"`
	File             string          `json:"file"`
	MaterialID       string          `json:"materialId"`
	Revision         int             `json:"parseRevision"`
	Supplement       bool            `json:"supplement"`
	SingleScanWorker bool            `json:"singleScanWorker"`
	CaseID           string          `json:"caseId"`
	Chunks           []documentChunk `json:"chunks"`
	Evidence         []evidence      `json:"evidence"`
}

type documentChunk struct {
	ID       int      `json:"id"`
	Start    int      `json:"start"`
	End      int      `json:"end"`
	Headings []string `json:"headings"`
	Text     string   `json:"text"`
}

type evidence struct {
	CaseID     string `json:"caseId"`
	MaterialID string `json:"materialId"`
	RegionID   string `json:"regionId"`
	Revision   int    `json:"parseRevision"`
	Text       string `json:"text"`
}

type reply struct {
	RequestID string          `json:"requestId"`
	Result    json.RawMessage `json:"result,omitempty"`
	Error     string          `json:"error,omitempty"`
}

type worker struct {
	ctx             context.Context
	process         *exec.Cmd
	in              io.WriteCloser
	out             *bufio.Scanner
	dir             string
	pages           *worker
	cache           *materialCache
	progress        func(int, int)
	importCompanion bool
	verification    verificationService
}

func scanner(input io.Reader) *bufio.Scanner {
	stream := bufio.NewScanner(input)
	stream.Buffer(make([]byte, 64*1024), maxMessage)
	return stream
}

func (w *worker) pythonCommand(ctx context.Context, entry string, args ...string) (*exec.Cmd, error) {
	python := os.Getenv("LAWVERIFY_PARSER_PYTHON")
	if python == "" {
		python = "python3"
		if os.PathSeparator == '\\' {
			var err error
			python, err = exec.LookPath("python.exe")
			if err != nil {
				return nil, err
			}
			if strings.Contains(strings.ToLower(filepath.ToSlash(python)), "/microsoft/windowsapps/") {
				return nil, errors.New("找不到可用的 Python 运行时。")
			}
		}
	}
	process := exec.CommandContext(ctx, python, append([]string{"-X", "utf8", "-B", "-u", "-c", entry}, args...)...)
	process.Dir = w.dir
	for _, variable := range process.Environ() {
		name, _, _ := strings.Cut(strings.ToUpper(variable), "=")
		if name != "LAWVERIFY_CLOUD_TOKEN" && name != "LAWVERIFY_INTERNAL_PARSE_CACHE" && name != "LAWVERIFY_INTERNAL_PAGE_PROGRESS" && name != "LAWVERIFY_INTERNAL_IMPORT_COMPANION" && name != "LAWVERIFY_INTERNAL_VERIFICATION_DIR" {
			process.Env = append(process.Env, variable)
		}
	}
	process.Env = append(process.Env, "HF_HUB_OFFLINE=1", "TRANSFORMERS_OFFLINE=1", "PYTHONUTF8=1", "PYTHONDONTWRITEBYTECODE=1")
	configureWorkerCommand(process)
	return process, nil
}

func (w *worker) start() error {
	// 免安装 Python 使用隔离的搜索路径，显式从受控的 parser 工作目录加载 worker。
	const entry = "import runpy, sys; sys.path.insert(0, ''); runpy.run_module('worker', run_name='__main__', alter_sys=True)"
	process, err := w.pythonCommand(w.ctx, entry)
	if err != nil {
		return err
	}
	process.Stderr = os.Stderr
	input, err := process.StdinPipe()
	if err != nil {
		return err
	}
	output, err := process.StdoutPipe()
	if err != nil {
		input.Close()
		return err
	}
	if err := process.Start(); err != nil {
		input.Close()
		output.Close()
		return err
	}
	w.process, w.in, w.out = process, input, scanner(output)
	log.Printf("本地材料解析进程已启动：PID %d", process.Process.Pid)
	return nil
}

func (w *worker) stop() {
	if w.process != nil {
		w.in.Close()
		_ = w.process.Process.Kill()
		_ = w.process.Wait()
		w.process = nil
	}
}

func (w *worker) call(message map[string]any, requestID string) (json.RawMessage, error) {
	return w.callContext(w.ctx, message, requestID)
}

func (w *worker) callContext(ctx context.Context, message map[string]any, requestID string) (json.RawMessage, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	newProcess := w.process == nil
	if newProcess {
		if err := w.start(); err != nil {
			log.Printf("启动 Python: %v", err)
			return nil, errors.New("无法启动本地 Docling 解析进程，请检查 Python 配置。")
		}
	}
	type result struct {
		reply reply
		err   error
	}
	done := make(chan result, 1)
	in, out := w.in, w.out
	go func() {
		if newProcess {
			var ready struct {
				ProtocolVersion int `json:"protocolVersion"`
				SchemaVersion   int `json:"schemaVersion"`
			}
			if !out.Scan() || json.Unmarshal(out.Bytes(), &ready) != nil ||
				ready.ProtocolVersion != 1 || ready.SchemaVersion != 1 {
				done <- result{err: errors.New("Docling 解析进程未就绪或协议版本不兼容。")}
				return
			}
		}
		if message == nil {
			done <- result{}
			return
		}
		err := json.NewEncoder(in).Encode(message)
		var response reply
		if err == nil {
			if !out.Scan() {
				err = errors.New("Docling 解析进程提前退出或回执过大。")
			} else {
				err = json.Unmarshal(out.Bytes(), &response)
				if err != nil || response.RequestID != requestID {
					err = errors.New("Docling 解析回执无效。")
				}
			}
		}
		done <- result{response, err}
	}()
	timer := time.NewTimer(4 * time.Minute)
	defer timer.Stop()
	select {
	case result := <-done:
		if result.err != nil {
			w.stop()
			return nil, result.err
		}
		if result.reply.Error != "" {
			return nil, errors.New(result.reply.Error)
		}
		return result.reply.Result, nil
	case <-timer.C:
		w.stop()
		return nil, errors.New("本地解析或匹配超时，请缩小材料范围后重试。")
	case <-ctx.Done():
		w.stop()
		return nil, ctx.Err()
	}
}

type locator struct {
	Page      int         `json:"page,omitempty"`
	Paragraph int         `json:"paragraph,omitempty"`
	Box       []float64   `json:"box,omitempty"`
	Boxes     [][]float64 `json:"boxes,omitempty"`
}

func validBox(box []float64) bool {
	return len(box) == 4 && box[0] >= 0 && box[1] >= 0 && box[0] < box[2] &&
		box[1] < box[3] && box[2] <= 1 && box[3] <= 1
}

func validateArtifact(raw []byte, id, materialID, hash string, revision int) error {
	var artifact materialArtifact
	if json.Unmarshal(raw, &artifact) != nil || artifact.SchemaVersion != 1 || artifact.JobID != id ||
		artifact.MaterialID != materialID || artifact.SourceSHA256 != hash || artifact.ParseRevision != revision ||
		(artifact.Status != "ready" && artifact.Status != "needs_input") ||
		(artifact.Status == "ready") != (len(artifact.Segments) > 0) {
		return errors.New("分段产物与当前材料任务不匹配。")
	}
	if artifact.Coverage.Count != nil {
		count := *artifact.Coverage.Count
		if count < 1 || count > 500 || count != len(artifact.Coverage.Readable)+len(artifact.Coverage.Gaps) {
			return errors.New("分段产物的页级覆盖不完整。")
		}
		seen := make(map[int]bool, count)
		for _, number := range artifact.Coverage.Readable {
			if number < 1 || number > count || seen[number] {
				return errors.New("分段产物的可读页码无效。")
			}
			seen[number] = true
		}
		for _, gap := range artifact.Coverage.Gaps {
			if gap.Page < 1 || gap.Page > count || seen[gap.Page] || gap.Reason == "" {
				return errors.New("分段产物的缺页记录无效。")
			}
			seen[gap.Page] = true
		}
	}
	ids := map[string]bool{}
	for i, segment := range artifact.Segments {
		loc := segment.Locator
		if segment.Sequence != i+1 || segment.ID == "" || ids[segment.ID] || strings.TrimSpace(segment.Text) == "" ||
			loc.Page < 0 || loc.Paragraph < 0 ||
			(artifact.Coverage.Count != nil && loc.Page > *artifact.Coverage.Count) ||
			(len(loc.Box) != 0 && (!validBox(loc.Box) || loc.Page < 1)) {
			return errors.New("分段编号或位置无效。")
		}
		for _, box := range loc.Boxes {
			if !validBox(box) || loc.Page < 1 {
				return errors.New("OCR 行位置无效。")
			}
		}
		ids[segment.ID] = true
	}
	return nil
}

func handle(req request, root *os.Root, stage string, w *worker, id string) (json.RawMessage, error) {
	if req.ProtocolVersion != 1 {
		return nil, errors.New("本地解析协议版本不兼容。")
	}
	message := map[string]any{"protocolVersion": 1, "op": req.Op, "requestId": id}
	switch req.Op {
	case "parse", "word", "render":
		if !stageName.MatchString(req.File) {
			return nil, errors.New("无效的本机文件授权。")
		}
		info, err := root.Lstat(req.File)
		if err != nil || !info.Mode().IsRegular() || info.Size() < 1 {
			return nil, errors.New("文件不可用或为空。")
		}
		if info.Size() > maxFile {
			return nil, errors.New("文件超过 100 MB。")
		}
		file, err := root.Open(req.File)
		if err != nil {
			return nil, errors.New("无法读取已授权文件。")
		}
		hash := sha256.New()
		n, err := io.Copy(hash, io.LimitReader(file, maxFile+1))
		file.Close()
		if err != nil || n != info.Size() {
			return nil, errors.New("文件已变化，请重新选择。")
		}
		hashValue := fmt.Sprintf("%x", hash.Sum(nil))
		message["inputPath"] = filepath.Join(stage, req.File)
		message["sourceSha256"] = hashValue
		if req.Op == "render" {
			if req.Page < 1 || filepath.Ext(req.File) != ".pdf" {
				return nil, errors.New("PDF 页码或格式无效。")
			}
			message["page"] = req.Page
		}
		if req.Op != "parse" {
			return w.call(message, id)
		}
		if req.MaterialID == "" || len(req.MaterialID) > 128 || req.Revision < 1 {
			return nil, errors.New("材料编号或解析修订无效。")
		}
		return parseMaterial(req, root, stage, w, id, hashValue)
	case "segment":
		return w.verification.segmentDocling(w.ctx, root, req.File)
	case "match":
		return match(req, w.ctx, &w.verification)
	default:
		return nil, errors.New("不支持此本机操作。")
	}
}

func match(req request, ctx context.Context, verification *verificationService) (json.RawMessage, error) {
	if req.CaseID == "" || len(req.Evidence) > 3000 || !validChunks(req.Chunks) {
		return nil, errors.New("核验内容超出批次限制。")
	}
	texts := make([]string, len(req.Evidence))
	for i, region := range req.Evidence {
		if region.CaseID != req.CaseID || region.MaterialID == "" || region.RegionID == "" || region.Revision < 1 ||
			strings.TrimSpace(region.Text) == "" {
			return nil, errors.New("证据区域无效或不属于当前案件。")
		}
		texts[i] = region.Text
	}
	queries := make([]string, len(req.Chunks))
	for i, chunk := range req.Chunks {
		queries[i] = chunk.Text
	}
	type candidate struct {
		Segment     int      `json:"segment"`
		Similarity  float64  `json:"similarity"`
		Basis       string   `json:"basis"`
		Differences []string `json:"differences"`
		Source      evidence `json:"source"`
	}
	matches := make([][]candidate, len(req.Chunks))
	if len(queries) != 0 && len(texts) != 0 {
		if err := verification.matchDocling(ctx, queries, texts, &matches); err != nil {
			return nil, err
		}
	} else {
		for i := range matches {
			matches[i] = []candidate{}
		}
	}
	if matches == nil || len(matches) != len(req.Chunks) {
		log.Printf("Docling 调用失败 %s: 回执与请求分片数不一致", doclingMatch)
		return nil, errors.New("匹配回执格式无效。")
	}
	type row struct {
		Chunk   documentChunk `json:"chunk"`
		Matches []candidate   `json:"matches"`
	}
	rows := make([]row, len(matches))
	for i, candidates := range matches {
		if candidates == nil || len(candidates) > 3 {
			log.Printf("Docling 调用失败 %s: 候选数量与回执约定不符", doclingMatch)
			return nil, errors.New("每个分片只能返回最多三条候选。")
		}
		for j, item := range candidates {
			if item.Segment < 0 || item.Segment >= len(req.Evidence) || item.Similarity < -1 || item.Similarity > 1 {
				log.Printf("Docling 调用失败 %s: 候选指标或区域编号无效", doclingMatch)
				return nil, errors.New("匹配返回了无效的区域或分数。")
			}
			candidates[j].Source = req.Evidence[item.Segment]
		}
		rows[i] = row{Chunk: req.Chunks[i], Matches: candidates}
	}
	return json.Marshal(rows)
}

func validChunks(chunks []documentChunk) bool {
	if chunks == nil || len(chunks) > 400 {
		return false
	}
	previous := 0
	for index, chunk := range chunks {
		if chunk.ID != index+1 || chunk.Start != previous+1 || chunk.End < chunk.Start || chunk.End > 3000 || strings.TrimSpace(chunk.Text) == "" {
			return false
		}
		previous = chunk.End
	}
	return true
}

func main() {
	if len(os.Args) == 2 && os.Args[1] == "--account" {
		if err := runAccount(os.Stdin, os.Stdout, os.Getenv("LAWVERIFY_ACCOUNT_URL")); err != nil {
			log.Print(err)
			os.Exit(1)
		}
		return
	}
	if len(os.Args) == 4 && os.Args[1] == "--workspace" {
		if err := runWorkspace(os.Args[2], os.Args[3], os.Stdin, os.Stdout); err != nil {
			log.Fatal(err)
		}
		return
	}
	if len(os.Args) != 3 {
		log.Fatal("用法：lawverify-server <受控暂存目录> <parser 目录>")
	}
	stage, err := filepath.Abs(os.Args[1])
	if err != nil {
		log.Fatal(err)
	}
	root, err := os.OpenRoot(stage)
	if err != nil {
		log.Fatal(err)
	}
	defer root.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	// Tauri 一次只发送一条请求，就绪前暂存它，读取端仍能监听到关闭。
	requests := make(chan []byte, 1)
	// 即使正在等待 Python 回执，也能收到 App 关闭管道的信号。
	go func() {
		defer close(requests)
		defer cancel()
		input := scanner(os.Stdin)
		for input.Scan() {
			select {
			case requests <- bytes.Clone(input.Bytes()):
			case <-ctx.Done():
				return
			}
		}
	}()
	w := &worker{ctx: ctx, dir: os.Args[2], importCompanion: os.Getenv("LAWVERIFY_INTERNAL_IMPORT_COMPANION") == "1"}
	if directory := os.Getenv("LAWVERIFY_INTERNAL_VERIFICATION_DIR"); directory != "" && !w.importCompanion && os.Getenv("LAWVERIFY_DOCLING_URL") == "" {
		w.verification.directory = directory
		defer w.verification.stop()
		if err := w.verification.start(ctx); err != nil {
			log.Printf("启动文书核验服务: %v", err)
		}
	}
	defer w.stop()
	w.pages = &worker{ctx: ctx, dir: w.dir}
	defer w.pages.stop()
	w.cache = newMaterialCache(os.Getenv("LAWVERIFY_INTERNAL_PARSE_CACHE"), w.dir)
	if os.Getenv("LAWVERIFY_INTERNAL_PAGE_PROGRESS") == "1" {
		w.progress = func(done, total int) {
			fmt.Fprintf(os.Stdout, "{\"pageProgress\":[%d,%d]}\n", done, total)
		}
	}
	if _, err := w.call(nil, ""); err != nil && ctx.Err() == nil {
		log.Printf("解析进程启动失败: %v", err)
	}
	output := json.NewEncoder(os.Stdout)
	serial := 0
	for message := range requests {
		serial++
		id := fmt.Sprintf("task-%d", serial)
		var req request
		response := reply{RequestID: id}
		decoder := json.NewDecoder(bytes.NewReader(message))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&req) != nil || decoder.Decode(new(any)) != io.EOF {
			response.Error = "本机请求格式无效。"
		} else {
			result, err := handle(req, root, stage, w, id)
			if err != nil {
				response.Error = err.Error()
			} else {
				response.Result = result
			}
		}
		if ctx.Err() != nil {
			return
		}
		if err := output.Encode(response); err != nil {
			return
		}
	}
}
