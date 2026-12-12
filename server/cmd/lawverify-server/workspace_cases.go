package main

import (
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path"
	"strconv"
	"strings"
)

func caseDirectories(root *os.Root, folder string) ([]string, error) {
	entries, err := fs.ReadDir(root.FS(), folder)
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return nil, err
	}
	ids := make([]string, 0, len(entries))
	for _, entry := range entries {
		if entry.IsDir() && workspaceID.MatchString(entry.Name()) {
			ids = append(ids, entry.Name())
		}
	}
	return ids, nil
}

func listWorkspaceCases(root *os.Root) ([]string, error) {
	pending, err := caseDirectories(root, "trash")
	if err != nil {
		return nil, err
	}
	for _, id := range pending {
		// 清理可在下次启动时继续，其余案件仍可正常打开。
		_ = purgeWorkspaceCase(root, id)
	}
	return caseDirectories(root, "cases")
}

func checkWorkspaceCaseName(root *os.Root, current *workspaceSnapshot, req workspaceRequest) error {
	type identity struct {
		Name   string
		Sample bool
	}
	var next, previous identity
	if err := json.Unmarshal(req.Snapshot, &next); err != nil {
		return err
	}
	if next.Sample {
		return nil
	}
	name := strings.TrimSpace(next.Name)
	if name == "" {
		return errors.New("empty case name")
	}
	if current != nil {
		if err := json.Unmarshal(current.Snapshot, &previous); err != nil {
			return err
		}
		if !previous.Sample && strings.TrimSpace(previous.Name) == name {
			return nil
		}
	}
	ids, err := caseDirectories(root, "cases")
	if err != nil {
		return err
	}
	for _, id := range ids {
		if id == req.CaseID {
			continue
		}
		saved, err := latestWorkspace(root, path.Join("cases", id))
		if err != nil {
			return err
		}
		if saved == nil {
			continue
		}
		var other identity
		if err := json.Unmarshal(saved.Snapshot, &other); err != nil {
			return err
		}
		if !other.Sample && strings.TrimSpace(other.Name) == name {
			return errWorkspaceDuplicateName
		}
	}
	return nil
}

func workspacePathExists(root *os.Root, name string) (bool, error) {
	_, err := root.Lstat(name)
	if errors.Is(err, fs.ErrNotExist) {
		return false, nil
	}
	return err == nil, err
}

func requireLiveWorkspaceID(root *os.Root, id string) error {
	for _, folder := range []string{"deleted", "trash"} {
		exists, err := workspacePathExists(root, path.Join(folder, id))
		if err != nil {
			return err
		}
		if exists {
			return errWorkspaceConflict
		}
	}
	return nil
}

func claimWorkspaceBlob(root *os.Root, id, hash string) error {
	if !workspaceID.MatchString(id) {
		return errors.New("invalid case ID")
	}
	if err := requireLiveWorkspaceID(root, id); err != nil {
		return err
	}
	directory := path.Join("cases", id, "files")
	if err := root.MkdirAll(directory, 0700); err != nil {
		return err
	}
	err := publishWorkspaceFile(root, path.Join(directory, hash), nil)
	if errors.Is(err, fs.ErrExist) {
		return nil
	}
	return err
}

func collectWorkspaceBlobs(root *os.Root, directory string, collect func(string)) error {
	entries, err := fs.ReadDir(root.FS(), path.Join(directory, "files"))
	if err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	for _, entry := range entries {
		if entry.Type().IsRegular() && workspaceHash.MatchString(entry.Name()) {
			collect(entry.Name())
		}
	}
	entries, err = fs.ReadDir(root.FS(), directory)
	if err != nil {
		return err
	}
	for _, entry := range entries {
		stem, ok := strings.CutSuffix(entry.Name(), ".json")
		revision, err := strconv.ParseInt(stem, 10, 64)
		if !ok || err != nil || revision < 1 || strconv.FormatInt(revision, 10) != stem || !entry.Type().IsRegular() {
			continue
		}
		saved, err := readWorkspaceVersion(root, directory, revision)
		if err != nil {
			return err
		}
		type fileRef struct{ Hash string }
		var refs struct {
			Materials []struct{ File *fileRef }
			Documents []struct{ File, WorkingFile *fileRef }
		}
		if err := json.Unmarshal(saved.Snapshot, &refs); err != nil {
			return err
		}
		add := func(ref *fileRef) {
			if ref != nil && workspaceHash.MatchString(ref.Hash) {
				collect(ref.Hash)
			}
		}
		for _, material := range refs.Materials {
			add(material.File)
		}
		for _, document := range refs.Documents {
			add(document.File)
			add(document.WorkingFile)
		}
	}
	return nil
}

func removableWorkspaceBlobs(root *os.Root, directory, exclude string) (map[string]bool, error) {
	blobs := map[string]bool{}
	if err := collectWorkspaceBlobs(root, directory, func(hash string) { blobs[hash] = true }); err != nil {
		return nil, err
	}
	ids, err := caseDirectories(root, "cases")
	if err != nil {
		return nil, err
	}
	for _, id := range ids {
		if len(blobs) == 0 {
			break
		}
		if id != exclude {
			if err := collectWorkspaceBlobs(root, path.Join("cases", id), func(hash string) { delete(blobs, hash) }); err != nil {
				return nil, err
			}
		}
	}
	return blobs, nil
}

func deleteWorkspaceCase(root *os.Root, req workspaceRequest, current *workspaceSnapshot) error {
	if current == nil {
		return purgeWorkspaceCase(root, req.CaseID)
	}
	if req.Revision != current.Revision {
		return errWorkspaceConflict
	}
	var identity struct{ Sample bool }
	if err := json.Unmarshal(current.Snapshot, &identity); err != nil || identity.Sample {
		return errors.New("sample or invalid case")
	}
	directory, trash := path.Join("cases", req.CaseID), path.Join("trash", req.CaseID)
	blobs, err := removableWorkspaceBlobs(root, directory, req.CaseID)
	if err != nil {
		return err
	}
	if err := root.Rename(directory, trash); err != nil {
		return err
	}
	syncWorkspaceDirectory(root, "cases")
	syncWorkspaceDirectory(root, "trash")
	return finishWorkspaceDeletion(root, req.CaseID, blobs)
}

func purgeWorkspaceCase(root *os.Root, id string) error {
	directory := path.Join("trash", id)
	pending, err := workspacePathExists(root, directory)
	if err != nil || !pending {
		return err
	}
	finished, err := workspacePathExists(root, path.Join("deleted", id))
	if err != nil {
		return err
	}
	if finished {
		return root.RemoveAll(directory)
	}
	blobs, err := removableWorkspaceBlobs(root, directory, "")
	if err != nil {
		return err
	}
	return finishWorkspaceDeletion(root, id, blobs)
}

func finishWorkspaceDeletion(root *os.Root, id string, blobs map[string]bool) error {
	for hash := range blobs {
		if err := root.Remove(path.Join("blobs", hash)); err != nil && !errors.Is(err, fs.ErrNotExist) {
			return err
		}
	}
	syncWorkspaceDirectory(root, "blobs")
	// 保留空标记，避免其他窗口把已删除案件重新提交到原 ID。
	if err := publishWorkspaceFile(root, path.Join("deleted", id), nil); err != nil {
		return err
	}
	if err := root.RemoveAll(path.Join("trash", id)); err != nil {
		return err
	}
	syncWorkspaceDirectory(root, "trash")
	return nil
}

func syncWorkspaceDirectory(root *os.Root, directory string) {
	if dir, err := root.Open(directory); err == nil {
		_ = dir.Sync()
		_ = dir.Close()
	}
}
