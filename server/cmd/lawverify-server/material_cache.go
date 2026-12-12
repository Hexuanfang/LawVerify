package main

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"time"
)

const materialCacheAge = 7 * 24 * time.Hour

var materialCacheName = regexp.MustCompile(`^[a-f0-9]{64}\.json$`)

type materialCache struct {
	workspace string
	version   string
}

func newMaterialCache(dir, parser string) *materialCache {
	if !filepath.IsAbs(dir) {
		return nil
	}
	stamp := sha256.New()
	for _, path := range []string{
		filepath.Join(parser, "requirements.txt"), filepath.Join(parser, "worker"),
		os.Getenv("LAWVERIFY_PARSER_PYTHON"), os.Getenv("LAWVERIFY_DOCLING_MODEL_DIR"),
		os.Getenv("LAWVERIFY_OCR_MODEL_DIR"), os.Getenv("LAWVERIFY_E5_MODEL_DIR"),
	} {
		if path == "" {
			return nil
		}
		resolved, err := filepath.EvalSymlinks(path)
		if err != nil {
			return nil
		}
		fmt.Fprintln(stamp, resolved)
		if err = filepath.WalkDir(resolved, func(name string, entry fs.DirEntry, err error) error {
			if err != nil || entry.IsDir() || filepath.Ext(name) == ".pyc" {
				return err
			}
			info, err := os.Stat(name)
			if err != nil {
				return err
			}
			fmt.Fprintf(stamp, "%s %d %d\n", name, info.Size(), info.ModTime().UnixNano())
			return nil
		}); err != nil {
			return nil
		}
	}
	if executable, err := os.Executable(); err == nil {
		if info, err := os.Stat(executable); err == nil {
			fmt.Fprintf(stamp, "lawverify %d %d\n", info.Size(), info.ModTime().UnixNano())
		}
	}
	return &materialCache{dir, fmt.Sprintf("%x", stamp.Sum(nil))}
}

func (c *materialCache) key(hash, extension string) string {
	return fmt.Sprintf("%x.json", sha256.Sum256([]byte("material-v1\n"+c.version+"\n"+hash+"\n"+extension)))
}

func (a *materialArtifact) cacheable() bool {
	return a.SchemaVersion == 1 && a.Status == "ready" && len(a.Segments) != 0 &&
		len(a.Warnings) == 0 && len(a.Coverage.Gaps) == 0
}

func (c *materialCache) open(caseID string, create bool) (*os.Root, func(), error) {
	workspace, err := os.OpenRoot(c.workspace)
	if err != nil {
		return nil, nil, err
	}
	defer workspace.Close()
	lock, err := workspace.OpenFile(".workspace-lock", os.O_RDWR|os.O_CREATE, 0600)
	if err != nil {
		return nil, nil, err
	}
	release := true
	defer func() {
		if release {
			_ = lock.Close()
		}
	}()
	if err := lockWorkspace(lock); err != nil {
		return nil, nil, err
	}
	if err = requireLiveWorkspaceID(workspace, caseID); err != nil {
		return nil, nil, err
	}
	caseDir, err := workspace.OpenRoot(filepath.Join("cases", caseID))
	if err != nil {
		return nil, nil, err
	}
	defer caseDir.Close()
	const cacheDir = "material-cache-v1"
	if create {
		if err := caseDir.MkdirAll(cacheDir, 0700); err != nil {
			return nil, nil, err
		}
	}
	root, err := caseDir.OpenRoot(cacheDir)
	if err != nil {
		return nil, nil, err
	}
	release = false
	return root, func() { _ = root.Close(); _ = lock.Close() }, nil
}

func (c *materialCache) read(caseID, key, hash string) *materialArtifact {
	root, closeScope, err := c.open(caseID, false)
	if err != nil {
		return nil
	}
	defer closeScope()
	info, err := root.Lstat(key)
	if err != nil || !info.Mode().IsRegular() || info.Size() > maxMessage || time.Since(info.ModTime()) > materialCacheAge {
		return nil
	}
	file, err := root.Open(key)
	if err != nil {
		return nil
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, maxMessage+1))
	var artifact materialArtifact
	if err != nil || len(data) > maxMessage || json.Unmarshal(data, &artifact) != nil ||
		!artifact.cacheable() || artifact.SourceSHA256 != hash {
		return nil
	}
	return &artifact
}

func (c *materialCache) write(caseID, key string, raw []byte) {
	if c == nil || key == "" {
		return
	}
	var artifact materialArtifact
	if json.Unmarshal(raw, &artifact) != nil || !artifact.cacheable() {
		return
	}
	artifact.MaterialID, artifact.JobID, artifact.ParseRevision = "", "", 0
	data, err := json.Marshal(artifact)
	if err != nil {
		return
	}
	root, closeScope, err := c.open(caseID, true)
	if err != nil {
		return
	}
	defer closeScope()
	temporary := ".parse-" + rand.Text() + ".tmp"
	file, err := root.OpenFile(temporary, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return
	}
	defer root.Remove(temporary)
	_, writeErr := file.Write(data)
	closeErr := file.Close()
	if writeErr == nil && closeErr == nil && root.Rename(temporary, key) == nil {
		trimMaterialCache(root)
	}
}

func trimMaterialCache(root *os.Root) {
	entries, err := fs.ReadDir(root.FS(), ".")
	if err != nil {
		return
	}
	files := make([]fs.FileInfo, 0, len(entries))
	for _, entry := range entries {
		if materialCacheName.MatchString(entry.Name()) {
			if info, err := entry.Info(); err == nil && info.Mode().IsRegular() {
				files = append(files, info)
			}
		}
	}
	sort.Slice(files, func(i, j int) bool { return files[i].ModTime().After(files[j].ModTime()) })
	var bytes int64
	for i, file := range files {
		bytes += file.Size()
		if i >= 128 || bytes > 128*1024*1024 || time.Since(file.ModTime()) > materialCacheAge {
			_ = root.Remove(file.Name())
		}
	}
}
