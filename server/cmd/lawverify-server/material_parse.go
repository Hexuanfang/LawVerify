package main

import (
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"
)

type materialSegment struct {
	ID       string  `json:"id"`
	Sequence int     `json:"sequence"`
	Kind     string  `json:"kind"`
	Text     string  `json:"text"`
	Locator  locator `json:"locator"`
}

type materialCoverage struct {
	Count    *int  `json:"pageCount"`
	Readable []int `json:"readablePages"`
	Gaps     []struct {
		Page   int    `json:"page"`
		Reason string `json:"reason"`
	} `json:"gaps"`
}

type materialArtifact struct {
	SchemaVersion int               `json:"schemaVersion"`
	JobID         string            `json:"jobId"`
	MaterialID    string            `json:"materialId"`
	SourceSHA256  string            `json:"sourceSha256"`
	ParseRevision int               `json:"parseRevision"`
	Status        string            `json:"status"`
	Warnings      []string          `json:"warnings"`
	Coverage      materialCoverage  `json:"coverage"`
	Segments      []materialSegment `json:"segments"`
}

func (a *materialArtifact) marshalFor(req request, id, hash string) (json.RawMessage, error) {
	a.JobID, a.MaterialID, a.SourceSHA256, a.ParseRevision = id, req.MaterialID, hash, req.Revision
	if a.Warnings == nil {
		a.Warnings = []string{}
	}
	if a.Coverage.Readable == nil {
		a.Coverage.Readable = []int{}
	}
	if a.Coverage.Gaps == nil {
		a.Coverage.Gaps = make([]struct {
			Page   int    `json:"page"`
			Reason string `json:"reason"`
		}, 0)
	}
	data, err := json.Marshal(a)
	if err != nil || len(data) > maxMessage-4096 {
		return nil, errors.New("分段产物过大或无法读取。")
	}
	return data, validateArtifact(data, id, req.MaterialID, hash, req.Revision)
}

func parseMaterial(req request, root *os.Root, stage string, w *worker, id, hash string) (json.RawMessage, error) {
	ctx := w.ctx
	if w.importCompanion {
		var stop context.CancelFunc
		ctx, stop = context.WithCancel(w.ctx)
		defer stop()
		go func(ctx context.Context) {
			ticker := time.NewTicker(250 * time.Millisecond)
			defer ticker.Stop()
			for scanMemoryAllowsSecondWorker(false) {
				select {
				case <-ctx.Done():
					return
				case <-ticker.C:
				}
			}
			stop()
		}(ctx)
	}
	ext := filepath.Ext(req.File)
	if req.SingleScanWorker && w.pages != nil {
		w.pages.stop()
	}
	key := ""
	if w.cache != nil && !req.Supplement && workspaceID.MatchString(req.CaseID) {
		key = w.cache.key(hash, ext)
		if artifact := w.cache.read(req.CaseID, key, hash); artifact != nil {
			if data, err := artifact.marshalFor(req, id, hash); err == nil {
				if w.progress != nil && artifact.Coverage.Count != nil && *artifact.Coverage.Count > 1 {
					w.progress(*artifact.Coverage.Count, *artifact.Coverage.Count)
				}
				return data, nil
			}
		}
	}
	if ext == ".pdf" && !req.Supplement && w.pages != nil {
		if data := parseScan(ctx, req, root, stage, w, id, hash); data != nil {
			w.cache.write(req.CaseID, key, data)
			return data, nil
		}
	}
	data, err := parseWithWorker(ctx, req, root, stage, w, id, hash)
	if w.importCompanion && ctx.Err() != nil && w.ctx.Err() == nil {
		return nil, errors.New("IMPORT_COMPANION_MEMORY")
	}
	if err == nil {
		w.cache.write(req.CaseID, key, data)
	}
	return data, err
}

func parseWithWorker(ctx context.Context, req request, root *os.Root, stage string, w *worker, id, hash string) (json.RawMessage, error) {
	output := req.File + ".json"
	defer root.Remove(output)
	defer root.Remove(req.File + ".tmp")
	message := map[string]any{
		"protocolVersion": 1, "op": "parse", "requestId": id, "jobId": id,
		"inputPath": filepath.Join(stage, req.File), "outputPath": filepath.Join(stage, output),
		"sourceSha256": hash, "materialId": req.MaterialID, "parseRevision": req.Revision, "supplement": req.Supplement,
	}
	if _, err := w.callContext(ctx, message, id); err != nil {
		return nil, err
	}
	result, err := root.Open(output)
	if err != nil {
		return nil, errors.New("解析进程未生成分段产物。")
	}
	defer result.Close()
	data, err := io.ReadAll(io.LimitReader(result, maxMessage+1))
	if err != nil || len(data) > maxMessage {
		return nil, errors.New("分段产物过大或无法读取。")
	}
	return data, validateArtifact(data, id, req.MaterialID, hash, req.Revision)
}

//go:embed render_scan.py
var renderScan string

func parseScan(ctx context.Context, req request, root *os.Root, stage string, w *worker, id, hash string) json.RawMessage {
	// 辅助 worker 只占用本次扫描任务的额外内存预算。
	defer w.pages.stop()
	dir, err := os.MkdirTemp(stage, "scan-")
	if err != nil {
		return nil
	}
	defer os.RemoveAll(dir)
	ctx, cancel := context.WithTimeout(ctx, 4*time.Minute)
	defer cancel()
	renderCtx, stopRender := context.WithTimeout(ctx, time.Minute)
	command, err := w.pythonCommand(renderCtx, renderScan, filepath.Join(stage, req.File), dir, hash)
	if err != nil {
		stopRender()
		return nil
	}
	raw, err := command.Output()
	stopRender()
	count, parseErr := strconv.Atoi(strings.TrimSpace(string(raw)))
	if err != nil || parseErr != nil || count < 2 || count > 500 {
		return nil
	}
	if w.progress != nil {
		w.progress(0, count)
	}
	ocr := func(lane *worker) scanPageOCR {
		return func(ctx context.Context, page int) []materialSegment {
			input := req
			input.File = filepath.Join(filepath.Base(dir), fmt.Sprintf("page-%d.png", page))
			file, err := root.Open(input.File)
			if err != nil {
				return nil
			}
			digest := sha256.New()
			n, err := io.Copy(digest, io.LimitReader(file, maxFile+1))
			file.Close()
			if err != nil || n == 0 || n > maxFile {
				return nil
			}
			data, err := parseWithWorker(ctx, input, root, stage, lane, fmt.Sprintf("%s-page-%d", id, page), fmt.Sprintf("%x", digest.Sum(nil)))
			var artifact materialArtifact
			if err != nil || json.Unmarshal(data, &artifact) != nil || !artifact.cacheable() ||
				artifact.Coverage.Count == nil || *artifact.Coverage.Count != 1 {
				return nil
			}
			return artifact.Segments
		}
	}
	var secondary scanPageOCR
	primary := ocr(w)
	if !req.SingleScanWorker {
		secondary = ocr(w.pages)
	} else {
		log.Print("扫描 PDF：为导入分流保留内存，使用单 worker。")
		if inbox, err := root.OpenRoot(req.File + ".inbox"); err == nil {
			defer inbox.Close()
			imageStage := filepath.Join(stage, req.File+".inbox")
			pageOCR := primary
			primary = func(ctx context.Context, page int) []materialSegment {
				if page > 1 && ctx.Err() == nil {
					serveScanImage(inbox, imageStage, w, fmt.Sprintf("%s-image-%d", id, page))
				}
				return pageOCR(ctx, page)
			}
		}
	}
	pages := scanPages(ctx, count, primary, secondary, w.pages.stop, scanMemoryAllowsSecondWorker, w.progress)
	if pages == nil {
		if w.progress != nil {
			w.progress(0, 0)
		}
		return nil
	}
	artifact := materialArtifact{SchemaVersion: 1, Status: "ready", Coverage: materialCoverage{Count: &count}}
	for index, page := range pages {
		artifact.Coverage.Readable = append(artifact.Coverage.Readable, index+1)
		for _, segment := range page {
			segment.Sequence = len(artifact.Segments) + 1
			segment.ID = fmt.Sprintf("r%d", segment.Sequence)
			segment.Locator.Page = index + 1
			artifact.Segments = append(artifact.Segments, segment)
		}
	}
	data, err := artifact.marshalFor(req, id, hash)
	if err != nil {
		if w.progress != nil {
			w.progress(0, 0)
		}
		return nil
	}
	return data
}

func serveScanImage(inbox *os.Root, stage string, w *worker, id string) {
	raw, err := readWorkspaceFile(inbox, "request.json", 4096)
	if err != nil || inbox.Remove("request.json") != nil {
		return
	}
	var req request
	response := reply{RequestID: id}
	if json.Unmarshal(raw, &req) != nil || req.Op != "parse" || req.Supplement || !req.SingleScanWorker {
		response.Error = "无效的扫描图像解析请求。"
	} else {
		switch req.File {
		case "input-1.png", "input-1.jpeg", "input-1.jpg", "input-1.webp":
			if info, err := inbox.Lstat(req.File); err != nil || info.Size() > 20*1024*1024 {
				response.Error = "待解析的图像不可用或超过 20 MiB。"
			} else {
				log.Print("扫描 PDF：在页间处理一份图像材料。")
				response.Result, err = handle(req, inbox, stage, w, id)
				if err != nil {
					response.Error = err.Error()
				}
			}
		default:
			response.Error = "无效的扫描图像解析输入。"
		}
	}
	data, err := json.Marshal(response)
	if err == nil && len(data) <= maxMessage {
		if err := publishWorkspaceFile(inbox, "response.json", data); err != nil {
			log.Printf("扫描 PDF：图像回执发布失败：%v", err)
		}
	}
}

type scanPageOCR func(context.Context, int) []materialSegment

func scanPages(ctx context.Context, count int, primary, secondary scanPageOCR, releaseSecondary func(), allowsParallel func(bool) bool, progress func(int, int)) [][]materialSegment {
	pages := make([][]materialSegment, count)
	done, chars, segments := 0, 0, 0
	accept := func(page int, result []materialSegment) bool {
		if len(result) == 0 {
			return false
		}
		segments += len(result)
		for _, segment := range result {
			chars += utf8.RuneCountInString(segment.Text)
		}
		if segments > 20_000 || chars > 500_000 {
			return false
		}
		pages[page-1] = result
		done++
		if progress != nil {
			progress(done, count)
		}
		return true
	}
	if secondary != nil {
		if !allowsParallel(true) {
			releaseSecondary()
			log.Print("扫描 PDF：可用内存不足，使用单 worker。")
		} else if !scanPagesInParallel(ctx, count, primary, secondary, releaseSecondary, allowsParallel, accept) {
			return nil
		}
	}
	for index, page := range pages {
		if ctx.Err() != nil {
			return nil
		}
		if page == nil && !accept(index+1, primary(ctx, index+1)) {
			return nil
		}
	}
	return pages
}

func scanPagesInParallel(ctx context.Context, count int, primary, secondary scanPageOCR, releaseSecondary func(), allowsParallel func(bool) bool, accept func(int, []materialSegment) bool) bool {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	secondaryCtx, stopSecondary := context.WithCancel(ctx)
	defer stopSecondary()
	var downgraded atomic.Bool
	secondaryDone := make(chan struct{})
	secondaryReleased := make(chan struct{})
	downgrade := func(reason string) {
		if downgraded.CompareAndSwap(false, true) {
			log.Printf("扫描 PDF：%s，切换为单 worker 继续剩余页。", reason)
			stopSecondary()
			go func() {
				<-secondaryDone
				releaseSecondary()
				close(secondaryReleased)
			}()
		}
	}
	type pageResult struct {
		number   int
		segments []materialSegment
	}
	results := make(chan pageResult)
	var workers sync.WaitGroup
	for lane, ocr := range []scanPageOCR{primary, secondary} {
		laneCtx := ctx
		if lane == 1 {
			laneCtx = secondaryCtx
		}
		workers.Go(func() {
			if lane == 1 {
				defer close(secondaryDone)
			}
			for page := lane + 1; page <= count && laneCtx.Err() == nil && !downgraded.Load(); page += 2 {
				if !allowsParallel(false) {
					downgrade("可用内存不足")
					return
				}
				result := ocr(laneCtx, page)
				if len(result) == 0 {
					if laneCtx.Err() == nil {
						downgrade("并行页解析失败")
					}
					return
				}
				results <- pageResult{page, result}
			}
		})
	}
	go func() { workers.Wait(); close(results) }()
	monitor := time.NewTicker(250 * time.Millisecond)
	defer monitor.Stop()
	for {
		select {
		case page, ok := <-results:
			if !ok {
				if downgraded.Load() {
					<-secondaryReleased
				} else if ctx.Err() != nil {
					releaseSecondary()
				}
				return ctx.Err() == nil
			}
			if ctx.Err() == nil && !accept(page.number, page.segments) {
				cancel()
			}
		case <-monitor.C:
			if ctx.Err() == nil && !downgraded.Load() && !allowsParallel(false) {
				downgrade("可用内存不足")
			}
		}
	}
}
