package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestValidateArtifact(t *testing.T) {
	valid := `{"schemaVersion":1,"jobId":"task-1","materialId":"material","sourceSha256":"sha","parseRevision":2,"status":"ready","coverage":{"pageCount":1,"readablePages":[1],"gaps":[]},"segments":[{"sequence":1,"id":"r1","text":"付款","locator":{"page":1,"box":[0,0.1,0.8,1]}}]}`
	if err := validateArtifact([]byte(valid), "task-1", "material", "sha", 2); err != nil {
		t.Fatal(err)
	}
	for _, invalid := range []string{
		strings.Replace(valid, `"parseRevision":2`, `"parseRevision":1`, 1),
		strings.Replace(valid, `"page":1`, `"page":2`, 1),
		strings.Replace(valid, `[0,0.1,0.8,1]`, `[0,0.1,0.8,2]`, 1),
	} {
		if validateArtifact([]byte(invalid), "task-1", "material", "sha", 2) == nil {
			t.Fatalf("accepted invalid artifact %s", invalid)
		}
	}
}

func TestMatchRejectsEvidenceFromOtherCase(t *testing.T) {
	req := request{CaseID: "one", Evidence: []evidence{{CaseID: "two", MaterialID: "material", RegionID: "r1", Revision: 1, Text: "原文"}}}
	if _, err := match(req, t.Context(), &verificationService{}); err == nil {
		t.Fatal("accepted another case's evidence")
	}
}

func TestFileAuthorization(t *testing.T) {
	dir := t.TempDir()
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	if _, err := handle(request{ProtocolVersion: 1, Op: "parse", File: "../input-1.pdf"}, root, dir, nil, "task-1"); err == nil {
		t.Fatal("accepted a path outside staging")
	}
	target := filepath.Join(t.TempDir(), "original")
	if err := os.WriteFile(target, []byte("private"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, filepath.Join(dir, "input-1.pdf")); err != nil {
		t.Skip("symlinks unavailable on this host")
	}
	if _, err := handle(request{ProtocolVersion: 1, Op: "parse", File: "input-1.pdf"}, root, dir, nil, "task-1"); err == nil {
		t.Fatal("accepted a symbolic link")
	}
}
