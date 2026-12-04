package main

import (
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"sync/atomic"
	"time"
)

const iterations = 180_000_000

func checksum(value uint32) uint32 {
	for i := 0; i < iterations; i++ {
		value ^= value << 13
		value ^= value >> 17
		value ^= value << 5
	}
	return value
}

func save(path string, body []byte) error {
	f, err := os.Create(path)
	if err != nil {
		return err
	}
	defer f.Close()
	if _, err = f.Write(body); err != nil {
		return err
	}
	return f.Sync()
}

func main() {
	if len(os.Args) != 3 {
		log.Fatal("expected assets and output directories")
	}
	root, output := os.Args[1], os.Args[2]
	var saves atomic.Uint64
	handler := func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Connection", "close")
		w.Header().Set("Cache-Control", "no-store")
		var body []byte
		var err error
		switch r.Method + " " + r.URL.Path {
		case "GET /":
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			body, err = os.ReadFile(filepath.Join(root, "index.html"))
		case "GET /fixture.docx":
			w.Header().Set("Content-Type", "application/octet-stream")
			body, err = os.ReadFile(filepath.Join(root, "fixture.docx"))
		case "GET /ping":
			body = []byte("ready")
		case "GET /cpu/1", "GET /cpu/2":
			seed, _ := strconv.Atoi(r.URL.Path[len("/cpu/"):])
			body = []byte(strconv.FormatUint(uint64(checksum(uint32(seed))), 10))
		case "POST /save", "POST /result":
			var input []byte
			input, err = io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
			if err == nil && r.URL.Path == "/save" {
				path := filepath.Join(output, fmt.Sprintf("save-%d.bin", saves.Add(1)-1))
				err = save(path, input)
			} else if err == nil {
				tmp := filepath.Join(output, "browser.tmp")
				if err = os.WriteFile(tmp, input, 0600); err == nil {
					err = os.Rename(tmp, filepath.Join(output, "browser.json"))
				}
			}
			body = []byte("ok")
		default:
			w.WriteHeader(http.StatusNotFound)
			return
		}
		if err != nil {
			log.Print(err)
			w.WriteHeader(http.StatusInternalServerError)
			return
		}
		_, _ = w.Write(body)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:38087")
	if err != nil {
		log.Fatal(err)
	}
	fmt.Println("ready", os.Getpid())
	server := http.Server{Handler: http.HandlerFunc(handler), ReadHeaderTimeout: 5 * time.Second}
	log.Fatal(server.Serve(listener))
}
