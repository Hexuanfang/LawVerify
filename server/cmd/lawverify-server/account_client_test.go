package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestAccountClient(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/account/login":
			body, _ := io.ReadAll(r.Body)
			if r.Method != http.MethodPost || r.Header.Get("Content-Type") != "application/json" || string(body) != `{"email":"demo@example.test"}` {
				t.Errorf("unexpected login request: %s %s", r.Method, r.URL.Path)
			}
			io.WriteString(w, `{"success":true,"data":{"token":"test-token"}}`)
		case "/api/account/profile":
			if r.Method != http.MethodGet || r.Header.Get("Authorization") != "Bearer test-token" {
				t.Errorf("unexpected profile request: %s %s", r.Method, r.URL.Path)
			}
			w.WriteHeader(http.StatusUnauthorized)
			io.WriteString(w, `{"success":false,"error":{"code":"INVALID_SESSION"}}`)
		case "/api/account/logout":
			w.Header().Set("Location", "/different-endpoint")
			w.WriteHeader(http.StatusTemporaryRedirect)
			io.WriteString(w, `{"success":false}`)
		default:
			t.Errorf("unexpected request: %s %s", r.Method, r.URL.Path)
		}
	}))
	defer server.Close()

	for _, tc := range []struct {
		request string
		status  int
	}{
		{`{"action":"login","body":{"email":"demo@example.test"}}`, 200},
		{`{"action":"profile","token":"test-token"}`, 401},
		{`{"action":"logout","token":"test-token"}`, 307},
	} {
		var output bytes.Buffer
		if err := runAccount(strings.NewReader(tc.request), &output, server.URL); err != nil {
			t.Fatal(err)
		}
		var response struct{ Status int }
		if err := json.Unmarshal(output.Bytes(), &response); err != nil || response.Status != tc.status {
			t.Fatalf("expected status %d, got %d (%v)", tc.status, response.Status, err)
		}
	}
	if err := runAccount(strings.NewReader(`{"action":"../../ai"}`), io.Discard, server.URL); err == nil {
		t.Fatal("accepted an unknown action")
	}
	if _, err := accountBase("http://example.test"); err == nil {
		t.Fatal("accepted a non-loopback HTTP origin")
	}
}
