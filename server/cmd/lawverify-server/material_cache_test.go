package main

import (
	"errors"
	"os"
	"path/filepath"
	"testing"
)

func TestMaterialCacheRespectsCaseLifetime(t *testing.T) {
	workspace := t.TempDir()
	for _, name := range []string{"cases/first", "cases/second", "trash", "deleted"} {
		if err := os.MkdirAll(filepath.Join(workspace, filepath.FromSlash(name)), 0700); err != nil {
			t.Fatal(err)
		}
	}
	cache := &materialCache{workspace: workspace, version: "test"}
	key := cache.key("hash", ".pdf")
	raw := []byte(`{"schemaVersion":1,"jobId":"old","materialId":"source","sourceSha256":"hash","parseRevision":1,"status":"ready","warnings":[],"coverage":{"pageCount":1,"readablePages":[1],"gaps":[]},"segments":[{"id":"r1","sequence":1,"kind":"ocr","text":"text","locator":{"page":1}}]}`)
	cache.write("first", key, raw)
	if cache.read("second", key, "hash") != nil || cache.read("first", key, "different") != nil {
		t.Fatal("cache reused outside its case or source")
	}
	hit := cache.read("first", key, "hash")
	if hit == nil || hit.MaterialID != "" || hit.ParseRevision != 0 {
		t.Fatal("cache missing or retained old material identity")
	}
	if _, err := hit.marshalFor(request{MaterialID: "current", Revision: 9}, "new", "hash"); err != nil {
		t.Fatal(err)
	}
	file := filepath.Join(workspace, "cases", "first", "material-cache-v1", key)
	if err := os.WriteFile(file, []byte("damaged"), 0600); err != nil {
		t.Fatal(err)
	}
	if cache.read("first", key, "hash") != nil {
		t.Fatal("accepted damaged cache")
	}
	if err := os.Rename(filepath.Join(workspace, "cases", "first"), filepath.Join(workspace, "trash", "first")); err != nil {
		t.Fatal(err)
	}
	cache.write("first", key, raw)
	if _, err := os.Stat(filepath.Join(workspace, "cases", "first")); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("cache recreated a deleted case: %v", err)
	}
}
