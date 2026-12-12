package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const accountWebsite = "https://lawverify.zhijing.fun"

func accountBase(raw string) (*url.URL, error) {
	if raw = strings.TrimSpace(raw); raw == "" {
		raw = accountWebsite
	}
	base, err := url.Parse(raw)
	if err != nil || base.Hostname() == "" || base.User != nil || base.RawQuery != "" || base.ForceQuery || base.Fragment != "" || strings.Trim(base.Path, "/") != "" {
		return nil, errors.New("平台账号服务地址无效。")
	}
	host := base.Hostname()
	if base.Scheme != "https" && (base.Scheme != "http" || (host != "localhost" && !net.ParseIP(host).IsLoopback())) {
		return nil, errors.New("平台账号服务须使用 HTTPS 或本机回环地址。")
	}
	return base, nil
}

func runAccount(input io.Reader, output io.Writer, address string) error {
	var in struct {
		Action string
		Token  string
		Body   json.RawMessage
	}
	payload, err := io.ReadAll(io.LimitReader(input, 16*1024+1))
	if err != nil || len(payload) > 16*1024 || json.Unmarshal(payload, &in) != nil {
		return errors.New("无效的平台账号请求。")
	}
	method := http.MethodPost
	switch in.Action {
	case "profile":
		method = http.MethodGet
	case "login", "register", "sms/send", "phone/login", "phone/register", "logout":
	default:
		return errors.New("不支持的平台账号操作。")
	}
	base, err := accountBase(address)
	if err != nil {
		return err
	}
	base.Path = "/api/account/" + in.Action
	base.RawPath = ""
	req, err := http.NewRequest(method, base.String(), bytes.NewReader(in.Body))
	if err != nil {
		return errors.New("无法创建平台账号请求。")
	}
	if len(in.Body) > 0 {
		req.Header.Set("Content-Type", "application/json")
	}
	if in.Token != "" {
		req.Header.Set("Authorization", "Bearer "+in.Token)
	}
	client := http.Client{Timeout: 12 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	res, err := client.Do(req)
	if err != nil {
		return errors.New("暂时无法连接平台账号服务，请稍后重试。")
	}
	defer res.Body.Close()
	body, err := io.ReadAll(io.LimitReader(res.Body, 256*1024+1))
	if err != nil || len(body) > 256*1024 || !json.Valid(body) {
		return errors.New("平台账号服务返回了无效回执，请稍后重试。")
	}
	return json.NewEncoder(output).Encode(struct {
		Status   int             `json:"status"`
		Envelope json.RawMessage `json:"envelope"`
	}{res.StatusCode, body})
}
