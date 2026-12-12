package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

type doclingTestTransport func(*http.Request) (*http.Response, error)

func (transport doclingTestTransport) RoundTrip(request *http.Request) (*http.Response, error) {
	return transport(request)
}

func TestDoclingDelegatesSegmentationAndMatching(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case doclingAnalyze:
			data, err := io.ReadAll(r.Body)
			if err != nil || string(data) != "docx fixture" || r.URL.Query().Get("include_layout") != "false" {
				t.Errorf("unexpected segmentation input: %v", err)
			}
			io.WriteString(w, `{"chunks":[{"id":1,"start":1,"end":1,"text":"原文分片"}]}`)
		case doclingMatch:
			var input struct{ Queries, Segments []string }
			if err := json.NewDecoder(r.Body).Decode(&input); err != nil || len(input.Queries) != 1 || len(input.Segments) != 2 || input.Queries[0] != "原文分片" || input.Segments[1] != "第二份材料" {
				t.Errorf("unexpected evidence request: %+v", input)
			}
			io.WriteString(w, `[[{"segment":1,"similarity":0.62,"basis":"text","differences":[]},{"segment":0,"similarity":0.98,"basis":"amount","differences":[]}]]`)
		default:
			http.NotFound(w, r)
		}
	}))
	defer server.Close()
	t.Setenv("LAWVERIFY_DOCLING_URL", server.URL)
	root, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	if err := root.WriteFile("input-1.docx", []byte("docx fixture"), 0600); err != nil {
		t.Fatal(err)
	}
	service := &verificationService{}
	segmented, err := service.segmentDocling(context.Background(), root, "input-1.docx")
	if err != nil {
		t.Fatal(err)
	}
	var chunks []documentChunk
	if err := json.Unmarshal(segmented, &chunks); err != nil {
		t.Fatal(err)
	}
	result, err := match(request{CaseID: "case-1", Chunks: chunks, Evidence: []evidence{
		{CaseID: "case-1", MaterialID: "m1", RegionID: "r1", Revision: 1, Text: "第一份材料"},
		{CaseID: "case-1", MaterialID: "m2", RegionID: "r2", Revision: 1, Text: "第二份材料"},
	}}, context.Background(), service)
	if err != nil {
		t.Fatal(err)
	}
	var rows []struct {
		Matches []struct{ Source evidence }
	}
	if err := json.Unmarshal(result, &rows); err != nil || len(rows) != 1 || len(rows[0].Matches) != 2 || rows[0].Matches[0].Source.MaterialID != "m2" {
		t.Fatalf("Docling order was not preserved, or source could not be resolved: %s", result)
	}
}

func TestDoclingFailureReturnsUpstreamStatus(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer server.Close()
	t.Setenv("LAWVERIFY_DOCLING_URL", server.URL)
	var reply []any
	err := (&verificationService{}).matchDocling(t.Context(), []string{"分片"}, []string{"材料"}, &reply)
	if err == nil || err.Error() != "Docling /api/provenance/match 返回 HTTP 503，请检查分支服务日志。" {
		t.Fatalf("expected recorded upstream failure, got %v", err)
	}
}

func TestBundledDoclingHasNoFixedVerificationDeadline(t *testing.T) {
	previous := doclingHTTP.Transport
	t.Cleanup(func() { doclingHTTP.Transport = previous })
	doclingHTTP.Transport = doclingTestTransport(func(request *http.Request) (*http.Response, error) {
		if deadline, ok := request.Context().Deadline(); ok {
			t.Fatalf("bundled verification still has a fixed HTTP deadline: %v", deadline)
		}
		return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader(`[[]]`))}, nil
	})
	service := &verificationService{
		directory: "bundled-runtime",
		process:   &verificationProcess{port: 5003, done: make(chan struct{})},
	}
	var reply []any
	if err := service.matchDocling(t.Context(), []string{"分片"}, []string{"材料"}, &reply); err != nil {
		t.Fatal(err)
	}
}

func TestBundledDoclingStopsUnresponsiveProcess(t *testing.T) {
	done := make(chan struct{})
	service := &verificationService{
		directory: "bundled-runtime",
		process:   &verificationProcess{port: 5003, done: done, shutdown: func() { close(done) }},
	}
	ctx := t.Context()
	const connectionError = "Docling 服务连接失败或超时，请检查分支服务及运行日志。"
	if err := service.transportError(ctx, doclingMatch, context.DeadlineExceeded, connectionError); err.Error() != connectionError || service.process == nil {
		t.Fatalf("dial timeout stopped the service or changed the error: %v", err)
	}
	failed, cancel := context.WithCancelCause(ctx)
	cancel(errDoclingUnresponsive)
	if err := service.transportError(failed, doclingMatch, failed.Err(), connectionError); !errors.Is(err, errDoclingUnresponsive) {
		t.Fatalf("expected the bundled health-check error, got %v", err)
	}
	if service.process != nil {
		t.Fatal("timed-out bundled service still owns the worker")
	}
}

func TestDoclingMonitorDetectsExit(t *testing.T) {
	done := make(chan struct{})
	close(done)
	if err := monitorDoclingProcess(t.Context(), done, nil, nil); !errors.Is(err, errDoclingExited) {
		t.Fatalf("expected process exit, got %v", err)
	}
}

func TestDoclingMonitorResetsMissedProbesOnRecovery(t *testing.T) {
	results := []bool{false, false, true, false, false, false}
	ticks := make(chan time.Time, len(results))
	for range results {
		ticks <- time.Time{}
	}
	checked := 0
	err := monitorDoclingProcess(t.Context(), make(chan struct{}), ticks, func(context.Context) bool {
		result := results[checked]
		checked++
		return result
	})
	if !errors.Is(err, errDoclingUnresponsive) || checked != len(results) {
		t.Fatalf("expected three consecutive failed probes after recovery, checked %d: %v", checked, err)
	}
}
