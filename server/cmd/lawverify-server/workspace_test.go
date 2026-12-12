package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"sync"
	"testing"
)

func TestWorkspaceRestart(t *testing.T) {
	directory, staging := t.TempDir(), t.TempDir()
	var output bytes.Buffer
	send := func(requests string) []reply {
		t.Helper()
		output.Reset()
		if err := runWorkspace(directory, staging, bytes.NewBufferString(requests), &output); err != nil {
			t.Fatal(err)
		}
		decoder := json.NewDecoder(&output)
		var responses []reply
		for decoder.More() {
			var response reply
			if err := decoder.Decode(&response); err != nil {
				t.Fatal(err)
			}
			responses = append(responses, response)
		}
		return responses
	}
	file := []byte("PK\x03\x04合成工作稿")
	if err := os.WriteFile(staging+"/input-1.bin", file, 0600); err != nil {
		t.Fatal(err)
	}
	hash := workspaceDigest(file)
	snapshot := fmt.Sprintf(`{"schemaVersion":1,"id":"case-1","name":"合成案卷","materials":[],"documents":[{"id":"doc-1","workingFile":{"hash":"%s"},"nextReviewNumber":4,"items":[{"reviewNumber":3,"box":{"original":{"quote":"乙方"},"current":[{"text":"丙方"}]}},{"kind":"omission","field":"证据来源"},{"kind":"coverage","position":"第 2 页"}]}]}`, hash)
	save := fmt.Sprintf(`{"protocolVersion":1,"op":"saveDocumentProjection","caseId":"case-1","revision":0,"snapshot":%s}`, snapshot)
	first := send(`{"protocolVersion":1,"op":"storeWorkspaceBlob","file":"input-1.bin"}` + "\n" + save + "\n")
	if len(first) != 2 || first[0].Error != "" || first[1].Error != "" || string(first[1].Result) != "1" {
		t.Fatalf("save failed: %+v", first)
	}
	reopen := send(`{"protocolVersion":1,"op":"listWorkspaceCases"}` + "\n" +
		`{"protocolVersion":1,"op":"loadWorkspaceCase","caseId":"case-1"}` + "\n" +
		fmt.Sprintf(`{"protocolVersion":1,"op":"stageWorkspaceBlob","hash":"%s","file":"input-2.bin"}`, hash) + "\n" + save + "\n")
	if len(reopen) != 4 || string(reopen[0].Result) != `["case-1"]` || reopen[2].Error != "" || string(reopen[3].Result) != "1" {
		t.Fatalf("restore failed: %+v", reopen)
	}
	var restored workspaceSnapshot
	if err := json.Unmarshal(reopen[1].Result, &restored); err != nil || restored.Revision != 1 || string(restored.Snapshot) != snapshot {
		t.Fatalf("wrong snapshot: %+v, %v", restored, err)
	}
	if actual, err := os.ReadFile(staging + "/input-2.bin"); err != nil || !bytes.Equal(actual, file) {
		t.Fatalf("wrong draft: %q, %v", actual, err)
	}
}

func TestWorkspaceRequiresNumberForInsertedCheck(t *testing.T) {
	req := workspaceRequest{CaseID: "case-1"}
	req.Snapshot = json.RawMessage(`{"schemaVersion":1,"id":"case-1","name":"编号回归","materials":[],"documents":[{"id":"doc-1","nextReviewNumber":2,"items":[{"kind":"omission","inserted":true}]}]}`)
	if err := validateWorkspace(nil, req); err == nil || err.Error() != "invalid review number" {
		t.Fatalf("saved a displayed item without its review number: %v", err)
	}
}

func TestWorkspaceDeleteAndRestart(t *testing.T) {
	directory, staging, external := t.TempDir(), t.TempDir(), t.TempDir()
	send := func(req workspaceRequest, want string) {
		t.Helper()
		req.ProtocolVersion = 1
		var input, output bytes.Buffer
		if err := json.NewEncoder(&input).Encode(req); err != nil {
			t.Fatal(err)
		}
		if err := runWorkspace(directory, staging, &input, &output); err != nil {
			t.Fatal(err)
		}
		var response reply
		if err := json.Unmarshal(output.Bytes(), &response); err != nil {
			t.Fatal(err)
		}
		if response.Error != want && !(response.Error == "" && string(response.Result) == want) {
			t.Fatalf("%s %s: %s %s, want %q", req.Op, req.CaseID, response.Error, response.Result, want)
		}
	}
	snapshot := func(id, name string, revision int64, sample bool, hashes ...string) workspaceRequest {
		t.Helper()
		materials := make([]map[string]any, 0, len(hashes))
		for _, hash := range hashes {
			materials = append(materials, map[string]any{"file": map[string]string{"hash": hash}, "readingMarkdown": "合成解析缓存"})
		}
		data, err := json.Marshal(map[string]any{"schemaVersion": 1, "id": id, "name": name, "sample": sample,
			"materials": materials, "documents": []any{}})
		if err != nil {
			t.Fatal(err)
		}
		return workspaceRequest{Op: "saveDocumentProjection", CaseID: id, Revision: revision, Snapshot: data}
	}
	store := func(id, text string) string {
		t.Helper()
		file := "input-1.bin"
		if err := os.WriteFile(filepath.Join(staging, file), []byte(text), 0600); err != nil {
			t.Fatal(err)
		}
		hash := workspaceDigest([]byte(text))
		send(workspaceRequest{Op: "storeWorkspaceBlob", File: file, CaseID: id}, `"`+hash+`"`)
		return hash
	}
	check := func(file string, exists bool) {
		t.Helper()
		_, err := os.Stat(file)
		if (exists && err != nil) || (!exists && !errors.Is(err, fs.ErrNotExist)) {
			t.Fatalf("%s: expected exists=%t, stat returned %v", file, exists, err)
		}
	}
	for _, name := range []string{"原件.txt", "下载副本.docx"} {
		if err := os.WriteFile(filepath.Join(external, name), []byte(name), 0600); err != nil {
			t.Fatal(err)
		}
	}
	unique := store("", "仅旧版历史引用")
	shared := store("", "其他案件旧版本仍引用")
	owned := store("case-1", "已导入但尚未保存快照")
	draft := store("", "旧版登记的合成工作稿")
	send(snapshot("sample", "甲诉乙", 0, true), "1")
	send(snapshot("case-1", "甲诉乙", 0, false, unique, shared), "1")
	withDraft := snapshot("case-1", "甲诉乙", 1, false, shared)
	var projection map[string]any
	if err := json.Unmarshal(withDraft.Snapshot, &projection); err != nil {
		t.Fatal(err)
	}
	projection["documents"] = []any{map[string]any{"id": "doc-1", "workingFile": map[string]string{"hash": draft}, "items": []any{}}}
	updated, err := json.Marshal(projection)
	if err != nil {
		t.Fatal(err)
	}
	withDraft.Snapshot = updated
	send(withDraft, "2")
	send(snapshot("case-2", "　甲诉乙 ", 0, false), "DUPLICATE_CASE_NAME")
	send(snapshot("case-2", "另一案件", 0, false, shared), "1")
	send(snapshot("case-2", "另一案件", 1, false), "2")
	remove := workspaceRequest{Op: "deleteWorkspaceCase", CaseID: "case-1", Revision: 1}
	send(remove, "VERSION_CONFLICT")
	check(filepath.Join(directory, "cases", "case-1", "2.json"), true)
	remove.Revision = 2
	send(remove, "true")
	send(remove, "true")
	check(filepath.Join(directory, "cases", "case-1"), false)
	check(filepath.Join(directory, "trash", "case-1"), false)
	check(filepath.Join(directory, "blobs", unique), false)
	check(filepath.Join(directory, "blobs", owned), false)
	check(filepath.Join(directory, "blobs", draft), false)
	check(filepath.Join(directory, "blobs", shared), true)
	check(filepath.Join(external, "原件.txt"), true)
	check(filepath.Join(external, "下载副本.docx"), true)
	send(workspaceRequest{Op: "stageWorkspaceBlob", File: "input-2.bin", Hash: shared}, "true")
	send(workspaceRequest{Op: "listWorkspaceCases"}, `["case-2","sample"]`)
	send(workspaceRequest{Op: "loadWorkspaceCase", CaseID: "case-1"}, "null")
	send(snapshot("case-1", "已删除", 0, false), "VERSION_CONFLICT")
	send(snapshot("case-3", "甲诉乙", 0, false), "1")
	// 模拟移出列表之后退出，下一次打开重试清理。
	if err := os.Rename(filepath.Join(directory, "cases", "case-2"), filepath.Join(directory, "trash", "case-2")); err != nil {
		t.Fatal(err)
	}
	send(workspaceRequest{Op: "listWorkspaceCases"}, `["case-3","sample"]`)
	check(filepath.Join(directory, "trash", "case-2"), false)
	check(filepath.Join(directory, "blobs", shared), false)
}

func TestWorkspaceConcurrentCaseName(t *testing.T) {
	directory, staging := t.TempDir(), t.TempDir()
	var group sync.WaitGroup
	results := make(chan string, 2)
	for _, id := range []string{"case-first", "case-second"} {
		group.Go(func() {
			var output bytes.Buffer
			input := fmt.Sprintf(`{"protocolVersion":1,"op":"saveDocumentProjection","caseId":%q,"snapshot":{"schemaVersion":1,"id":%q,"name":"同步创建","materials":[],"documents":[]}}`, id, id)
			if err := runWorkspace(directory, staging, bytes.NewBufferString(input), &output); err != nil {
				results <- err.Error()
				return
			}
			var response reply
			if err := json.Unmarshal(output.Bytes(), &response); err != nil {
				results <- err.Error()
				return
			}
			results <- response.Error
		})
	}
	group.Wait()
	close(results)
	counts := map[string]int{}
	for response := range results {
		counts[response]++
	}
	if counts[""] != 1 || counts["DUPLICATE_CASE_NAME"] != 1 {
		t.Fatalf("expected one saved case and one duplicate error: %v", counts)
	}
}

func TestWorkspaceConcurrentRevision(t *testing.T) {
	root, err := os.OpenRoot(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()
	const directory = "cases/case-1"
	var group sync.WaitGroup
	results := make(chan error, 2)
	for _, name := range []string{"竞争一", "竞争二"} {
		group.Go(func() {
			snapshot := fmt.Sprintf(`{"schemaVersion":1,"id":"case-1","name":%q,"materials":[],"documents":[]}`, name)
			_, err := saveWorkspace(root, directory, nil, workspaceRequest{CaseID: "case-1", Snapshot: json.RawMessage(snapshot)})
			results <- err
		})
	}
	group.Wait()
	close(results)
	var committed, conflicts int
	for err := range results {
		switch {
		case err == nil:
			committed++
		case errors.Is(err, errWorkspaceConflict):
			conflicts++
		default:
			t.Fatal(err)
		}
	}
	current, err := latestWorkspace(root, directory)
	if err != nil || current == nil || current.Revision != 1 || committed != 1 || conflicts != 1 {
		t.Fatalf("expected one publication: %+v, %v, %d commits, %d conflicts", current, err, committed, conflicts)
	}
	if _, err := root.Stat(directory + "/2.json"); !errors.Is(err, fs.ErrNotExist) {
		t.Fatalf("unexpected second revision: %v", err)
	}
}
