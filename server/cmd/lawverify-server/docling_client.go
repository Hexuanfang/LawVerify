package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

const doclingAnalyze = "/api/semantic/analyze"
const doclingMatch = "/api/provenance/match"
const externalDoclingTimeout = 2 * time.Minute
const doclingProbeInterval = 5 * time.Second
const doclingProbeTimeout = 3 * time.Second
const doclingMissedProbes = 3

var errDoclingExited = errors.New("随包 Docling 核验进程已退出，请重新核验。")
var errDoclingUnresponsive = errors.New("随包 Docling 核验服务持续无响应，请重新核验。")

var doclingHTTP = &http.Client{
	Transport:     &http.Transport{DialContext: (&net.Dialer{Timeout: 3 * time.Second}).DialContext},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

func (service *verificationService) callDocling(ctx context.Context, endpoint, parameters, kind string, body io.Reader, target any) (err error) {
	defer func() {
		if err != nil {
			log.Printf("Docling 调用失败 %s: %s", endpoint, err)
		}
	}()
	address := strings.TrimRight(os.Getenv("LAWVERIFY_DOCLING_URL"), "/")
	if service.directory != "" {
		address, err = service.address(ctx)
		if err != nil {
			return err
		}
	} else if address == "" {
		address = "http://127.0.0.1:5003"
	}
	parsed, err := url.Parse(address)
	if err != nil || parsed.Scheme != "http" || !net.ParseIP(parsed.Hostname()).IsLoopback() || parsed.User != nil || parsed.Port() == "" || parsed.Path != "" || parsed.RawQuery != "" || parsed.Fragment != "" {
		return errors.New("Docling 服务地址须使用带端口的本机回环 HTTP 地址。")
	}
	requestContext, cancel := service.requestContext(ctx, address)
	defer cancel()
	req, err := http.NewRequestWithContext(requestContext, http.MethodPost, address+endpoint+parameters, body)
	if err != nil {
		return errors.New("无法构造 Docling 调用请求。")
	}
	req.Header.Set("Content-Type", kind)
	req.Header.Set("Accept", "application/json")
	response, err := doclingHTTP.Do(req)
	if err != nil {
		return service.transportError(requestContext, endpoint, err, "Docling 服务连接失败或超时，请检查分支服务及运行日志。")
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("Docling %s 返回 HTTP %d，请检查分支服务日志。", endpoint, response.StatusCode)
	}
	raw, err := io.ReadAll(io.LimitReader(response.Body, maxMessage+1))
	if err != nil {
		return service.transportError(requestContext, endpoint, err, fmt.Sprintf("Docling %s 回执无法读取或格式无效。", endpoint))
	}
	if len(raw) > maxMessage || json.Unmarshal(raw, target) != nil {
		return fmt.Errorf("Docling %s 回执无法读取或格式无效。", endpoint)
	}
	return nil
}

func (service *verificationService) requestContext(parent context.Context, address string) (context.Context, context.CancelFunc) {
	if service.directory == "" {
		return context.WithTimeout(parent, externalDoclingTimeout)
	}
	ctx, cancel := context.WithCancelCause(parent)
	done := service.process.done
	go func() {
		ticker := time.NewTicker(doclingProbeInterval)
		defer ticker.Stop()
		cancel(monitorDoclingProcess(ctx, done, ticker.C, func(ctx context.Context) bool {
			return doclingResponds(ctx, address)
		}))
	}()
	return ctx, func() { cancel(nil) }
}

func monitorDoclingProcess(ctx context.Context, done <-chan struct{}, ticks <-chan time.Time, responds func(context.Context) bool) error {
	missed := 0
	for {
		select {
		case <-ctx.Done():
			return context.Cause(ctx)
		case <-done:
			return errDoclingExited
		case <-ticks:
			if responds(ctx) {
				missed = 0
				continue
			}
			missed++
			if missed == doclingMissedProbes {
				return errDoclingUnresponsive
			}
		}
	}
}

func doclingResponds(ctx context.Context, address string) bool {
	ctx, cancel := context.WithTimeout(ctx, doclingProbeTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, address+"/api/semantic/status", nil)
	if err != nil {
		return false
	}
	response, err := doclingHTTP.Do(req)
	if err != nil {
		return false
	}
	defer response.Body.Close()
	_, err = io.Copy(io.Discard, io.LimitReader(response.Body, 1024))
	return err == nil && response.StatusCode == http.StatusOK
}

func (service *verificationService) transportError(requestContext context.Context, endpoint string, err error, message string) error {
	log.Printf("Docling HTTP %s: %v", endpoint, err)
	cause := context.Cause(requestContext)
	if errors.Is(cause, errDoclingExited) || errors.Is(cause, errDoclingUnresponsive) {
		service.stop()
		return cause
	}
	return errors.New(message)
}

func (service *verificationService) segmentDocling(ctx context.Context, root *os.Root, fileName string) (json.RawMessage, error) {
	if !stageName.MatchString(fileName) || !strings.HasSuffix(fileName, ".docx") {
		return nil, errors.New("Docling 语义分片需要已暂存的 DOCX 文书。")
	}
	info, err := root.Lstat(fileName)
	if err != nil || !info.Mode().IsRegular() || info.Size() < 1 || info.Size() > 20*1024*1024 {
		return nil, errors.New("待分片的 DOCX 为空、不可用或超过 Docling 支持的 20 MB。")
	}
	file, err := root.Open(fileName)
	if err != nil {
		return nil, errors.New("无法读取待分片的 DOCX 文件。")
	}
	defer file.Close()
	var result struct {
		Chunks []documentChunk `json:"chunks"`
	}
	if err := service.callDocling(ctx, doclingAnalyze, "?suffix=.docx&include_layout=false", "application/octet-stream", file, &result); err != nil {
		return nil, err
	}
	if !validChunks(result.Chunks) {
		log.Printf("Docling 调用失败 %s: 分片回执超限或编号无效", doclingAnalyze)
		return nil, errors.New("Docling 分片回执超出本机范围或编号无效。")
	}
	return json.Marshal(result.Chunks)
}

func (service *verificationService) matchDocling(ctx context.Context, queries, segments []string, target any) error {
	encoded, err := json.Marshal(map[string][]string{"queries": queries, "segments": segments})
	if err != nil {
		return err
	}
	return service.callDocling(ctx, doclingMatch, "", "application/json", bytes.NewReader(encoded), target)
}
