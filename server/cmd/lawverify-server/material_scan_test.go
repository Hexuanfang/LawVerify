package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"sync/atomic"
	"testing"
	"time"
)

func TestScanImagePublishesCurrentMaterialOnce(t *testing.T) {
	stage := t.TempDir()
	inbox, err := os.OpenRoot(stage)
	if err != nil {
		t.Fatal(err)
	}
	defer inbox.Close()
	workspace := t.TempDir()
	if err := os.MkdirAll(filepath.Join(workspace, "cases", "case-1"), 0700); err != nil {
		t.Fatal(err)
	}
	source := []byte("synthetic image")
	hash := fmt.Sprintf("%x", sha256.Sum256(source))
	cache := &materialCache{workspace: workspace, version: "test"}
	artifact := fmt.Sprintf(`{"schemaVersion":1,"jobId":"old","materialId":"old","sourceSha256":%q,"parseRevision":1,"status":"ready","segments":[{"id":"r1","sequence":1,"text":"sample","locator":{"page":1}}]}`, hash)
	cache.write("case-1", cache.key(hash, ".png"), []byte(artifact))
	if err := inbox.WriteFile("input-1.png", source, 0600); err != nil {
		t.Fatal(err)
	}
	if err := inbox.WriteFile("request.json", []byte(`{"protocolVersion":1,"op":"parse","file":"input-1.png","materialId":"image","parseRevision":2,"caseId":"case-1","singleScanWorker":true}`), 0600); err != nil {
		t.Fatal(err)
	}
	w := &worker{ctx: context.Background(), cache: cache}
	serveScanImage(inbox, stage, w, "page-1-image")
	serveScanImage(inbox, stage, w, "page-2-image")
	data, err := inbox.ReadFile("response.json")
	if err != nil {
		t.Fatal(err)
	}
	var response reply
	if err := json.Unmarshal(data, &response); err != nil || response.Error != "" || response.RequestID != "page-1-image" {
		t.Fatalf("unexpected reply: %s", data)
	}
	if err := validateArtifact(response.Result, "page-1-image", "image", hash, 2); err != nil {
		t.Fatal(err)
	}
	if _, err := inbox.Stat("request.json"); !os.IsNotExist(err) {
		t.Fatalf("expected the request to be consumed: %v", err)
	}
}

func scanResult(page int) []materialSegment {
	return []materialSegment{{Text: strconv.Itoa(page)}}
}

func TestScanPagesUsesOneWorkerWhenMemoryIsLow(t *testing.T) {
	var calls []int
	var released bool
	pages := scanPages(context.Background(), 3, func(_ context.Context, page int) []materialSegment {
		calls = append(calls, page)
		return scanResult(page)
	}, func(context.Context, int) []materialSegment {
		t.Fatal("started a second worker with low memory")
		return nil
	}, func() { released = true }, func(bool) bool { return false }, nil)
	if pages == nil || !released || !slices.Equal(calls, []int{1, 2, 3}) {
		t.Fatalf("pages=%v calls=%v released=%v", pages, calls, released)
	}
}

func TestScanPagesPreservesProgressOnDowngrade(t *testing.T) {
	for _, fail := range []bool{false, true} {
		name := "memory pressure"
		if fail {
			name = "page failure"
		}
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			secondStarted := make(chan struct{})
			firstAccepted := make(chan struct{})
			released := make(chan struct{})
			var pressure atomic.Bool
			var firstCalls int
			var updates []int
			pages := scanPages(ctx, 3, func(ctx context.Context, page int) []materialSegment {
				if page == 1 {
					firstCalls++
					select {
					case <-secondStarted:
					case <-ctx.Done():
						return nil
					}
				}
				if page == 2 {
					select {
					case <-released:
					default:
						t.Error("retried page before releasing the second worker")
					}
				}
				return scanResult(page)
			}, func(ctx context.Context, _ int) []materialSegment {
				close(secondStarted)
				if fail {
					select {
					case <-firstAccepted:
					case <-ctx.Done():
					}
				} else {
					<-ctx.Done()
				}
				return nil
			}, func() { close(released) }, func(bool) bool { return !pressure.Load() }, func(done, _ int) {
				updates = append(updates, done)
				if done == 1 {
					if !fail {
						pressure.Store(true)
					}
					close(firstAccepted)
				}
			})
			if len(pages) != 3 || firstCalls != 1 || !slices.Equal(updates, []int{1, 2, 3}) {
				t.Fatalf("pages=%v firstCalls=%d progress=%v", pages, firstCalls, updates)
			}
			for index, page := range pages {
				if page[0].Text != strconv.Itoa(index+1) {
					t.Fatalf("wrong page order: %v", pages)
				}
			}
		})
	}
}
