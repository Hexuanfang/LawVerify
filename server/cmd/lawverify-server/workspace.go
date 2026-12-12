package main

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"regexp"
	"strconv"
	"strings"
)

const maxWorkspaceFile = 100 * 1024 * 1024

var workspaceID = regexp.MustCompile(`^[a-zA-Z0-9-]{1,80}$`)
var workspaceHash = regexp.MustCompile(`^[a-f0-9]{64}$`)
var errWorkspaceConflict = errors.New("VERSION_CONFLICT")
var errWorkspaceDuplicateName = errors.New("DUPLICATE_CASE_NAME")

type workspaceRequest struct {
	ProtocolVersion int             `json:"protocolVersion"`
	Op              string          `json:"op"`
	CaseID          string          `json:"caseId"`
	Revision        int64           `json:"revision"`
	File            string          `json:"file"`
	Hash            string          `json:"hash"`
	Snapshot        json.RawMessage `json:"snapshot"`
	Legal           legalRequest    `json:"legal"`
}

type workspaceSnapshot struct {
	Revision int64           `json:"revision"`
	Digest   string          `json:"digest"`
	Snapshot json.RawMessage `json:"snapshot"`
}

func runWorkspace(directory, staging string, input io.Reader, output io.Writer) error {
	if err := os.MkdirAll(directory, 0700); err != nil {
		return err
	}
	root, err := os.OpenRoot(directory)
	if err != nil {
		return err
	}
	defer root.Close()
	stage, err := os.OpenRoot(staging)
	if err != nil {
		return err
	}
	defer stage.Close()
	for _, folder := range []string{"blobs", "cases", "trash", "deleted"} {
		if err := root.MkdirAll(folder, 0700); err != nil {
			return err
		}
	}
	stream, encoder := scanner(input), json.NewEncoder(output)
	legal := newLegalService()
	defer func() {
		legal.mu.Lock()
		defer legal.mu.Unlock()
		for _, job := range legal.jobs {
			job.cancel()
		}
	}()
	for stream.Scan() {
		var req workspaceRequest
		response := reply{}
		var result any
		var failure error
		if json.Unmarshal(stream.Bytes(), &req) != nil || req.ProtocolVersion != 1 {
			response.Error = "无效的工作区请求。"
		} else {
			switch req.Op {
			case "startLegalSearch", "startLegalDetail", "readLegalJob", "cancelLegalJob":
				result, failure = legal.handle(req.Op, req.Legal)
				if failure != nil {
					response.Error = failure.Error()
				}
			default:
				result, failure = handleWorkspace(root, stage, req)
				if errors.Is(failure, errWorkspaceConflict) {
					response.Error = "VERSION_CONFLICT"
				} else if errors.Is(failure, errWorkspaceDuplicateName) {
					response.Error = "DUPLICATE_CASE_NAME"
				} else if failure != nil {
					if os.Getenv("LAWVERIFY_CI_WORKSPACE_DIAGNOSTICS") == "1" {
						fmt.Fprintf(os.Stderr, "workspace diagnostic: %s: %v\n", req.Op, failure)
					}
					response.Error = "本机工作区读写失败，请检查应用数据目录和磁盘空间后重试。"
				}
			}
		}
		if response.Error == "" {
			response.Result, err = json.Marshal(result)
			if err != nil || len(response.Result) >= maxMessage-256 {
				response.Result = nil
				response.Error = "本机工作区快照过大或无法读取。"
			}
		}
		if err := encoder.Encode(response); err != nil {
			return err
		}
	}
	return stream.Err()
}

func handleWorkspace(root, stage *os.Root, req workspaceRequest) (any, error) {
	if req.Op != "loadWorkspaceCase" && req.Op != "stageWorkspaceBlob" {
		lock, err := root.OpenFile(".workspace-lock", os.O_RDWR|os.O_CREATE, 0600)
		if err != nil {
			return nil, fmt.Errorf("open workspace lock: %w", err)
		}
		defer lock.Close()
		if err := lockWorkspace(lock); err != nil {
			return nil, fmt.Errorf("acquire workspace lock: %w", err)
		}
	}
	switch req.Op {
	case "listWorkspaceCases":
		return listWorkspaceCases(root)
	case "loadWorkspaceCase", "saveDocumentProjection", "deleteWorkspaceCase":
		if !workspaceID.MatchString(req.CaseID) || req.Revision < 0 {
			return nil, errors.New("invalid case ID or revision")
		}
		directory := path.Join("cases", req.CaseID)
		current, err := latestWorkspace(root, directory)
		if err != nil {
			return nil, err
		}
		if req.Op == "loadWorkspaceCase" {
			return current, nil
		}
		if req.Op == "deleteWorkspaceCase" {
			return true, deleteWorkspaceCase(root, req, current)
		}
		if err := requireLiveWorkspaceID(root, req.CaseID); err != nil {
			return nil, err
		}
		return saveWorkspace(root, directory, current, req)
	case "storeWorkspaceBlob", "stageWorkspaceBlob":
		if !stageName.MatchString(req.File) || path.Ext(req.File) != ".bin" {
			return nil, errors.New("invalid staging file")
		}
		if req.Op == "storeWorkspaceBlob" {
			data, err := readWorkspaceFile(stage, req.File, maxWorkspaceFile)
			if err != nil {
				return nil, err
			}
			hash := workspaceDigest(data)
			if req.CaseID != "" {
				if err := claimWorkspaceBlob(root, req.CaseID, hash); err != nil {
					return nil, err
				}
			}
			err = publishWorkspaceFile(root, path.Join("blobs", hash), data)
			if errors.Is(err, fs.ErrExist) {
				err = nil
			}
			return hash, err
		}
		if !workspaceHash.MatchString(req.Hash) {
			return nil, errors.New("invalid blob reference")
		}
		data, err := readWorkspaceFile(root, path.Join("blobs", req.Hash), maxWorkspaceFile)
		if err != nil || workspaceDigest(data) != req.Hash {
			return nil, errors.New("invalid blob data")
		}
		return true, publishWorkspaceFile(stage, req.File, data)
	default:
		return nil, errors.New("invalid workspace operation")
	}
}

func latestWorkspace(root *os.Root, directory string) (*workspaceSnapshot, error) {
	entries, err := fs.ReadDir(root.FS(), directory)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var latest int64
	for _, entry := range entries {
		stem, ok := strings.CutSuffix(entry.Name(), ".json")
		if !ok || !entry.Type().IsRegular() {
			continue
		}
		if version, err := strconv.ParseInt(stem, 10, 64); err == nil && stem == strconv.FormatInt(version, 10) && version > latest {
			latest = version
		}
	}
	if latest == 0 {
		return nil, nil
	}
	return readWorkspaceVersion(root, directory, latest)
}

func readWorkspaceVersion(root *os.Root, directory string, revision int64) (*workspaceSnapshot, error) {
	data, err := readWorkspaceFile(root, path.Join(directory, fmt.Sprintf("%d.json", revision)), maxMessage)
	var saved workspaceSnapshot
	if err != nil || json.Unmarshal(data, &saved) != nil || saved.Revision != revision || !json.Valid(saved.Snapshot) {
		return nil, errors.New("invalid workspace snapshot")
	}
	return &saved, nil
}

func saveWorkspace(root *os.Root, directory string, current *workspaceSnapshot, req workspaceRequest) (any, error) {
	digest := workspaceDigest(req.Snapshot)
	var revision int64
	if current != nil {
		revision = current.Revision
		// 回执丢失后允许原样重试，已有更新的版本仍返回冲突。
		if revision-1 == req.Revision && current.Digest == digest {
			return revision, nil
		}
	}
	if req.Revision != revision {
		return nil, errWorkspaceConflict
	}
	if err := validateWorkspace(root, req); err != nil {
		return nil, err
	}
	if err := checkWorkspaceCaseName(root, current, req); err != nil {
		return nil, err
	}
	next := revision + 1
	data, err := json.Marshal(workspaceSnapshot{next, digest, req.Snapshot})
	if err != nil || len(data) >= maxMessage-256 {
		return nil, errors.New("oversized workspace snapshot")
	}
	err = root.MkdirAll(directory, 0700)
	if errors.Is(err, fs.ErrExist) {
		// 并发创建上级目录时，Go 1.25.0 可能提前返回目录已存在。
		err = root.MkdirAll(directory, 0700)
	}
	if err != nil {
		return nil, err
	}
	err = publishWorkspaceFile(root, path.Join(directory, fmt.Sprintf("%d.json", next)), data)
	if errors.Is(err, fs.ErrExist) {
		return nil, errWorkspaceConflict
	}
	return next, err
}

func validateWorkspace(root *os.Root, req workspaceRequest) error {
	type fileRef struct{ Hash string }
	type document struct {
		ID                string
		File, WorkingFile *fileRef
		NextReviewNumber  *int64
		Items             []struct {
			ReviewNumber int64
			Kind         string
			Inserted     bool
		}
	}
	var snapshot struct {
		SchemaVersion int
		ID, Name      string
		Materials     []struct{ File *fileRef }
		Documents     []document
	}
	if json.Unmarshal(req.Snapshot, &snapshot) != nil || snapshot.SchemaVersion != 1 || snapshot.ID != req.CaseID || snapshot.Name == "" || snapshot.Documents == nil || snapshot.Materials == nil {
		return errors.New("invalid workspace snapshot shape")
	}
	validateFile := func(ref *fileRef) error {
		if ref == nil {
			return nil
		}
		if !workspaceHash.MatchString(ref.Hash) {
			return errors.New("invalid file reference")
		}
		info, err := root.Lstat(path.Join("blobs", ref.Hash))
		if err != nil || !info.Mode().IsRegular() {
			return errors.New("missing workspace file")
		}
		return nil
	}
	for _, material := range snapshot.Materials {
		if err := validateFile(material.File); err != nil {
			return err
		}
	}
	ids := map[string]bool{}
	for _, doc := range snapshot.Documents {
		if !workspaceID.MatchString(doc.ID) || ids[doc.ID] || doc.Items == nil {
			return errors.New("invalid workspace document")
		}
		ids[doc.ID] = true
		if err := validateFile(doc.File); err != nil {
			return err
		}
		if err := validateFile(doc.WorkingFile); err != nil {
			return err
		}
		if doc.NextReviewNumber != nil {
			used := map[int64]bool{}
			for _, item := range doc.Items {
				if item.ReviewNumber == 0 && !item.Inserted && (item.Kind == "omission" || item.Kind == "coverage") {
					continue
				}
				if item.ReviewNumber < 1 || item.ReviewNumber >= *doc.NextReviewNumber || used[item.ReviewNumber] {
					return errors.New("invalid review number")
				}
				used[item.ReviewNumber] = true
			}
		}
	}
	return nil
}

func readWorkspaceFile(root *os.Root, name string, limit int64) ([]byte, error) {
	info, err := root.Lstat(name)
	if err != nil || !info.Mode().IsRegular() || info.Size() > limit {
		return nil, errors.New("invalid workspace file")
	}
	file, err := root.Open(name)
	if err != nil {
		return nil, err
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, limit+1))
	if err != nil || int64(len(data)) != info.Size() {
		return nil, errors.New("incomplete workspace file")
	}
	return data, nil
}

func publishWorkspaceFile(root *os.Root, name string, data []byte) error {
	directory := path.Dir(name)
	temporary := path.Join(directory, ".draft-"+rand.Text())
	file, err := root.OpenFile(temporary, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		return err
	}
	defer root.Remove(temporary)
	_, writeErr := io.Copy(file, bytes.NewReader(data))
	if err := errors.Join(writeErr, file.Sync(), file.Close()); err != nil {
		return err
	}
	// 同目录硬链接只发布完整的新文件，同版本无法覆盖另一进程的提交。
	if err := root.Link(temporary, name); err != nil {
		return err
	}
	if dir, err := root.Open(directory); err == nil {
		_ = dir.Sync()
		_ = dir.Close()
	}
	return nil
}

func workspaceDigest(data []byte) string {
	digest := sha256.Sum256(data)
	return hex.EncodeToString(digest[:])
}
