package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"
)

type legalSource struct {
	ID       string `json:"id"`
	Kind     string `json:"kind"`
	Name     string `json:"name"`
	Location string `json:"location,omitempty"`
	Version  string `json:"version,omitempty"`
	Date     string `json:"date,omitempty"`
	Court    string `json:"court,omitempty"`
	Level    string `json:"level,omitempty"`
	Link     string `json:"url,omitempty"`
	Excerpt  string `json:"excerpt,omitempty"`
	Text     string `json:"text,omitempty"`
}

type legalUpdate struct {
	ChunkID    int               `json:"chunkId"`
	Kind       string            `json:"kind"`
	State      string            `json:"state"`
	Message    string            `json:"message,omitempty"`
	Sources    []legalSource     `json:"sources,omitempty"`
	Tool       string            `json:"tool,omitempty"`
	Query      json.RawMessage   `json:"query,omitempty"`
	RequestID  string            `json:"requestId,omitempty"`
	CheckedAt  string            `json:"checkedAt,omitempty"`
	Articles   []statuteCitation `json:"articles,omitempty"`
	ArticleKey string            `json:"articleKey,omitempty"`
}

type legalRequest struct {
	JobID             string                  `json:"jobId"`
	After             int                     `json:"after"`
	Chunks            []documentChunk         `json:"chunks"`
	Completed         map[int]map[string]bool `json:"completed"`
	CompletedArticles []string                `json:"completedArticles"`
	Source            *legalSource            `json:"source"`
}

type legalJob struct {
	updates []legalUpdate
	detail  *legalSource
	failure string
	done    bool
	cancel  context.CancelFunc
}

type gatewayUnavailable struct {
	error
	unknown bool
}

type legalSession struct {
	id    string
	ready bool
}

type legalService struct {
	mu            sync.Mutex
	jobs          map[string]*legalJob
	slot          chan struct{}
	client        *http.Client
	base          string
	token         string
	sessions      map[string]*legalSession
	primary       string
	budget        int
	lastRequestID string
}

func newLegalService() *legalService {
	base, _ := url.Parse(strings.TrimRight(os.Getenv("LAWVERIFY_CLOUD_URL"), "/"))
	var address string
	if base != nil && (base.Scheme == "https" || base.Scheme == "http" && net.ParseIP(base.Hostname()).IsLoopback()) && base.Host != "" && base.User == nil && base.Path == "" && base.RawQuery == "" && base.Fragment == "" {
		address = base.String()
	}
	budget, err := strconv.Atoi(os.Getenv("LAWVERIFY_MCP_CALL_BUDGET"))
	if err != nil || budget < 1 || budget > 200 {
		budget = 24
	}
	return &legalService{
		jobs: make(map[string]*legalJob), slot: make(chan struct{}, 1),
		client: &http.Client{Timeout: 18 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
		base:   address, token: strings.TrimSpace(os.Getenv("LAWVERIFY_CLOUD_TOKEN")), budget: budget,
		sessions: make(map[string]*legalSession), primary: os.Getenv("LAWVERIFY_MCP_PRIMARY"),
	}
}

func (s *legalService) handle(op string, req legalRequest) (any, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	switch op {
	case "startLegalSearch", "startLegalDetail":
		if op == "startLegalSearch" && (!validChunks(req.Chunks) || len(req.Chunks) == 0 || req.Source != nil) {
			return nil, errors.New("文书分片无效。")
		}
		if op == "startLegalDetail" && (len(req.Chunks) != 0 || req.Source == nil || req.Source.ID == "" || len(req.Source.ID) > 200 || req.Source.Kind != "statute" && req.Source.Kind != "case") {
			return nil, errors.New("法源引用无效。")
		}
		if s.base == "" || s.token == "" {
			return map[string]any{"state": "disabled", "message": "在线法源会话未配置。"}, nil
		}
		if len(s.jobs) >= 16 {
			return nil, errors.New("法源任务过多，请稍后再试。")
		}
		id := rand.Text()
		ctx, cancel := context.WithTimeout(context.Background(), 12*time.Minute)
		job := &legalJob{cancel: cancel}
		s.jobs[id] = job
		go s.run(ctx, job, req)
		return map[string]string{"jobId": id, "state": "running"}, nil
	case "readLegalJob", "cancelLegalJob":
		job := s.jobs[req.JobID]
		if job == nil {
			return nil, errors.New("法源任务已结束或本机服务已重启，请重新核验。")
		}
		if op == "cancelLegalJob" {
			job.cancel()
			delete(s.jobs, req.JobID)
			return true, nil
		}
		if req.After < 0 || req.After > len(job.updates) {
			return nil, errors.New("法源任务进度无效。")
		}
		end := min(req.After+32, len(job.updates))
		more := end < len(job.updates)
		return map[string]any{"updates": append([]legalUpdate{}, job.updates[req.After:end]...), "after": end,
			"more": more, "done": job.done && !more, "detail": job.detail, "message": job.failure}, nil
	}
	return nil, errors.New("无法识别法源操作。")
}

func (s *legalService) run(ctx context.Context, job *legalJob, req legalRequest) {
	defer job.cancel()
	defer func() {
		s.mu.Lock()
		job.done = true
		s.mu.Unlock()
	}()
	select {
	case s.slot <- struct{}{}:
		defer func() { <-s.slot }()
	case <-ctx.Done():
		s.mu.Lock()
		job.failure = "法源任务等待超时。"
		s.mu.Unlock()
		return
	}
	if req.Source != nil {
		detail, err := s.detail(ctx, *req.Source)
		s.mu.Lock()
		if err != nil {
			job.failure = err.Error()
		} else {
			job.detail = &detail
		}
		s.mu.Unlock()
		return
	}
	tried := 0
	cache := make(map[string]legalUpdate)
	completedArticles := make(map[string]string, len(req.CompletedArticles))
	for _, key := range req.CompletedArticles {
		for _, citation := range statuteCitations(key) {
			if _, exists := completedArticles[citation.Key]; !exists {
				completedArticles[citation.Key] = key
			}
		}
	}
	var stopped string
	var firstFailure string
	var limited bool
	publish := func(result legalUpdate) {
		s.mu.Lock()
		job.updates = append(job.updates, result)
		s.mu.Unlock()
	}
	lookup := func(chunkID int, kind, articleKey string, query legalQuery) bool {
		key := articleKey
		if key == "" {
			key = query.tool + string(query.args)
		}
		result, cached := cache[key]
		if !cached {
			switch {
			case query.tool == "":
				result.State, result.Message = "skipped", "缺少可用于检索的引用或争点。"
			case ctx.Err() != nil:
				s.mu.Lock()
				job.failure = "法源任务已停止，已取得的结果仍可查看。"
				s.mu.Unlock()
				return false
			case stopped != "":
				result.State, result.Message = "paused", stopped
			case tried >= s.budget:
				result.State, result.Message = "paused", "已达本轮法源检索调用上限。"
				limited = true
			default:
				primary, backup := query, pkulawQuery(query, kind)
				if s.primary == "pkulaw" {
					primary, backup = backup, primary
				}
				tried++
				var err error
				result, err = s.searchUpdate(ctx, primary, kind)
				var unavailable gatewayUnavailable
				exactEmpty := articleKey != "" && result.State == "empty"
				if (err != nil || exactEmpty) && ctx.Err() == nil && !errors.As(err, &unavailable) {
					if tried < s.budget {
						first := result
						tried++
						result, err = s.searchUpdate(ctx, backup, kind)
						if err != nil {
							if exactEmpty {
								first.Message = "未命中对应法条。"
							}
							result.Message = fmt.Sprintf("%s（请求 %s）%s；%s：%s", primary.provider(), first.RequestID, first.Message, backup.provider(), result.Message)
						}
					} else if err != nil {
						result.State = "paused"
						limited = true
					}
				}
				result.CheckedAt = time.Now().UTC().Format(time.RFC3339)
				if err != nil {
					if firstFailure == "" {
						firstFailure = result.Message
					}
					if errors.As(err, &unavailable) {
						// 网关不可用或扣点状态未知时，暂停后续付费请求。
						stopped = result.Message
						if unavailable.unknown {
							result.State = "unknown"
						}
					}
				}
			}
			cache[key] = result
		}
		result.ChunkID, result.Kind, result.ArticleKey = chunkID, kind, articleKey
		publish(result)
		return true
	}
	for _, chunk := range req.Chunks {
		articles := statuteCitations(chunk.Text)
		if len(articles) > 0 {
			for i := range articles {
				articles[i].ReuseKey = completedArticles[articles[i].Key]
			}
			publish(legalUpdate{ChunkID: chunk.ID, Kind: "statute", State: "running", Articles: articles})
			for _, article := range articles {
				if article.ReuseKey == "" && !lookup(chunk.ID, "statute", article.Key, article.query()) {
					return
				}
			}
		} else if !req.Completed[chunk.ID]["statute"] && !lookup(chunk.ID, "statute", "", sourceQuery(chunk.Text, "statute")) {
			return
		}
		if !req.Completed[chunk.ID]["case"] && !lookup(chunk.ID, "case", "", sourceQuery(chunk.Text, "case")) {
			return
		}
	}
	if firstFailure != "" || limited {
		s.mu.Lock()
		job.failure = firstFailure
		if limited {
			job.failure = "已达本轮法源检索调用上限。可继续检索剩余法源。"
		}
		s.mu.Unlock()
	}
}

func (s *legalService) searchUpdate(ctx context.Context, query legalQuery, kind string) (legalUpdate, error) {
	s.lastRequestID = ""
	sources, err := s.search(ctx, query, kind)
	result := legalUpdate{Tool: query.tool, Query: query.args, RequestID: s.lastRequestID, Sources: sources}
	switch {
	case err != nil:
		result.State, result.Message = "failed", err.Error()
	case len(sources) == 0:
		result.State = "empty"
	default:
		result.State = "ready"
	}
	return result, err
}

type legalQuery struct {
	tool string
	args json.RawMessage
}

var caseRef = regexp.MustCompile(`[(（][0-9]{4}[)）][\p{Han}0-9]{2,22}[0-9]+号`)

func toolQuery(tool string, arguments map[string]any) legalQuery {
	encoded, _ := json.Marshal(arguments)
	return legalQuery{tool: tool, args: encoded}
}

func sourceQuery(text, kind string) legalQuery {
	if kind == "case" {
		if number := caseRef.FindString(text); number != "" {
			return toolQuery("yuandian_search_judicial_cases", map[string]any{"case_number": number, "top_k": 3})
		}
	}
	terms := []string{}
	for _, term := range []string{"民间借贷", "买卖合同", "劳动合同", "建设工程", "房屋租赁", "保证责任", "合同解除", "违约金", "违约责任", "诉讼时效", "管辖异议", "不当得利", "知识产权", "损害赔偿", "举证责任", "利息", "退款", "欠款", "买卖", "借款", "解除", "抵押", "继承", "劳动争议", "侵权"} {
		if strings.Contains(text, term) && !strings.Contains(strings.Join(terms, " "), term) {
			terms = append(terms, term)
			if len(terms) == 4 {
				break
			}
		}
	}
	if len(terms) == 0 {
		return legalQuery{}
	}
	tool := "yuandian_semantic_search_cases"
	if kind == "statute" {
		tool = "yuandian_semantic_search_legal_articles"
	}
	return toolQuery(tool, map[string]any{"query": strings.Join(terms, " "), "limit": 3, "rewrite_enabled": false})
}

type rpcReply struct {
	ID     string          `json:"id"`
	Result json.RawMessage `json:"result"`
	Error  json.RawMessage `json:"error"`
}

func (s *legalService) rpc(ctx context.Context, query legalQuery, session *legalSession, method string, params map[string]any) (json.RawMessage, error) {
	id, err := requestUUID()
	if err != nil {
		return nil, err
	}
	body := map[string]any{"jsonrpc": "2.0", "method": method}
	if !strings.HasPrefix(method, "notifications/") {
		body["id"] = id
	}
	if query.tool == "search_law_articles" {
		if params == nil {
			params = make(map[string]any)
		}
		params["_meta"] = map[string]string{"lawverify/source": "statute"}
	}
	if params != nil {
		body["params"] = params
	}
	raw, err := json.Marshal(body)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, "POST", s.base+"/api/ai/mcp/"+query.provider(), bytes.NewReader(raw))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+s.token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	req.Header.Set("X-Ai-Request-Id", id)
	if session.id != "" && method != "initialize" {
		req.Header.Set("Mcp-Session-Id", session.id)
	}
	response, err := s.client.Do(req)
	s.lastRequestID = id
	if err != nil {
		session.ready = false
		return nil, gatewayUnavailable{error: fmt.Errorf("云端法源请求状态未知，可按请求编号 %s 查询。", id), unknown: true}
	}
	defer response.Body.Close()
	if response.StatusCode != 200 && response.StatusCode != 202 && response.StatusCode != 204 {
		session.ready = false
		var failure struct {
			Error struct{ Code string }
		}
		_ = json.NewDecoder(io.LimitReader(response.Body, 8192)).Decode(&failure)
		err := fmt.Errorf("云端法源请求返回 HTTP %d，编号 %s。", response.StatusCode, id)
		switch failure.Error.Code {
		case "AI_UPSTREAM_FAILED", "MCP_NOT_CONFIGURED", "AI_CONFIG_INVALID", "MCP_TOOL_FORBIDDEN":
			return nil, err
		default:
			return nil, gatewayUnavailable{error: err}
		}
	}
	if id := response.Header.Get("Mcp-Session-Id"); id != "" {
		session.id = id
	}
	if strings.HasPrefix(method, "notifications/") {
		return nil, nil
	}
	data, err := io.ReadAll(io.LimitReader(response.Body, 3*1024*1024+1))
	if err != nil || len(data) > 3*1024*1024 {
		return nil, gatewayUnavailable{error: fmt.Errorf("法源响应无法读取或超过大小限制，编号 %s。", id), unknown: true}
	}
	reply, err := parseRPC(data, response.Header.Get("Content-Type"), id)
	if err != nil {
		return nil, fmt.Errorf("%s 请求编号 %s。", err, id)
	}
	return reply, nil
}

func requestUUID() (string, error) {
	var value [16]byte
	if _, err := rand.Read(value[:]); err != nil {
		return "", err
	}
	value[6] = (value[6] & 0x0f) | 0x40
	value[8] = (value[8] & 0x3f) | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", value[:4], value[4:6], value[6:8], value[8:10], value[10:]), nil
}

func parseRPC(raw []byte, contentType, id string) (json.RawMessage, error) {
	frames := [][]byte{raw}
	if strings.HasPrefix(contentType, "text/event-stream") {
		frames = nil
		normalized := bytes.ReplaceAll(raw, []byte("\r\n"), []byte("\n"))
		for _, event := range bytes.Split(normalized, []byte("\n\n")) {
			var lines [][]byte
			for _, line := range bytes.Split(event, []byte("\n")) {
				if value, ok := bytes.CutPrefix(line, []byte("data:")); ok {
					lines = append(lines, bytes.TrimSpace(value))
				}
			}
			frames = append(frames, bytes.Join(lines, []byte("\n")))
		}
	}
	for _, data := range frames {
		var reply rpcReply
		if json.Unmarshal(data, &reply) == nil && reply.ID == id {
			if len(reply.Error) != 0 && string(reply.Error) != "null" || len(reply.Result) == 0 {
				return nil, errors.New("MCP 返回工具错误。")
			}
			return reply.Result, nil
		}
	}
	return nil, errors.New("MCP 回执格式或请求编号无效。")
}

func (s *legalService) call(ctx context.Context, query legalQuery) (map[string]any, error) {
	lane := query.provider()
	if query.tool == "search_law_articles" {
		lane += ":statute"
	}
	session := s.sessions[lane]
	if session == nil {
		session = &legalSession{}
		s.sessions[lane] = session
	}
	if !session.ready {
		session.id = ""
		_, err := s.rpc(ctx, query, session, "initialize", map[string]any{"protocolVersion": "2024-11-05", "capabilities": map[string]any{},
			"clientInfo": map[string]string{"name": "LawVerify", "version": "1"}})
		if err != nil {
			return nil, err
		}
		if _, err := s.rpc(ctx, query, session, "notifications/initialized", nil); err != nil {
			return nil, err
		}
		session.ready = true
	}
	result, err := s.rpc(ctx, query, session, "tools/call", map[string]any{"name": query.tool, "arguments": query.args})
	if err != nil {
		return nil, err
	}
	var toolResult struct {
		IsError bool                    `json:"isError"`
		Body    map[string]any          `json:"structuredContent"`
		Content []struct{ Text string } `json:"content"`
	}
	if json.Unmarshal(result, &toolResult) != nil || toolResult.IsError {
		return nil, errors.New("MCP 工具调用失败或供应商暂无访问权限。")
	}
	if toolResult.Body == nil {
		for _, content := range toolResult.Content {
			var data map[string]any
			if json.Unmarshal([]byte(content.Text), &data) == nil && data != nil {
				toolResult.Body = data
				break
			}
		}
	}
	if toolResult.Body == nil || query.provider() != "pkulaw" && toolResult.Body["success"] != true || toolResult.Body["success"] == false {
		return nil, errors.New("供应商未返回有效法源结果。")
	}
	return toolResult.Body, nil
}

func valueOf(item map[string]any, keys ...string) string {
	for _, key := range keys {
		if value, ok := item[key].(string); ok && strings.TrimSpace(value) != "" {
			return strings.TrimSpace(value)
		}
	}
	return ""
}

func publicSourceURL(item map[string]any) string {
	value := valueOf(item, "url", "citation")
	address, err := url.Parse(value)
	if err != nil || address.Scheme != "https" || address.Host == "" || address.User != nil || valueOf(item, "share_expires_at") != "" || strings.Contains(strings.ToLower(valueOf(item, "share_access")), "private") {
		return ""
	}
	for key := range address.Query() {
		for _, marker := range []string{"token", "auth", "signature", "key", "session", "expire"} {
			if strings.Contains(strings.ToLower(key), marker) {
				return ""
			}
		}
	}
	return address.String()
}

func sourceFrom(item map[string]any, kind string) legalSource {
	source := legalSource{Kind: kind, Link: publicSourceURL(item), Excerpt: valueOf(item, "snippet", "summary", "excerpt", "abstract")}
	if kind == "statute" {
		source.ID, source.Name = valueOf(item, "article_id"), valueOf(item, "regulation_name")
		source.Location, source.Version = valueOf(item, "article_number", "number"), valueOf(item, "regulation_id")
		source.Date, source.Level = valueOf(item, "effective_date"), valueOf(item, "validity_status")
	} else {
		source.ID, source.Name = valueOf(item, "case_id", "scid", "id", "doc_id", "wenshu_id"), valueOf(item, "case_title", "title", "name")
		source.Location, source.Date = valueOf(item, "case_number", "caseNumber", "ah"), valueOf(item, "decision_date", "judgment_date")
		source.Court, source.Level = valueOf(item, "court", "court_name", "courtName"), valueOf(item, "case_kind", "case_source", "level")
		source.Version = valueOf(item, "version", "revision")
	}
	if source.Name == "" {
		source.Name = source.Location
	}
	return source
}

func (s *legalService) search(ctx context.Context, query legalQuery, kind string) ([]legalSource, error) {
	body, err := s.call(ctx, query)
	if err != nil {
		return nil, err
	}
	if query.provider() == "pkulaw" {
		return pkulawSources(body, query, kind)
	}
	var data any = body["results"]
	if kind == "case" {
		for _, key := range []string{"result", "results", "data"} {
			if body[key] != nil {
				data = body[key]
				break
			}
		}
	}
	if item, ok := data.(map[string]any); ok {
		for _, key := range []string{"law_article_list", "lst", "document", "case_document_list", "cases", "items"} {
			if item[key] != nil {
				data = item[key]
				break
			}
		}
	}
	rows, ok := data.([]any)
	if !ok {
		return nil, errors.New("供应商返回的法源列表格式无法识别。")
	}
	var sources []legalSource
	ids := make(map[string]bool)
	var article struct {
		Name  string `json:"regulation_name"`
		Label string `json:"keyword"`
	}
	if query.tool == "yuandian_search_legal_articles" {
		_ = json.Unmarshal(query.args, &article)
	}
	usable := false
	for _, row := range rows {
		item, _ := row.(map[string]any)
		source := sourceFrom(item, kind)
		if source.ID == "" || source.Name == "" {
			continue
		}
		usable = true
		if article.Name != "" && !matchesStatuteArticle(source, article.Name, article.Label) {
			continue
		}
		key := source.ID + "\x00" + source.Version
		if !ids[key] {
			sources = append(sources, source)
			ids[key] = true
			if len(sources) == 3 {
				break
			}
		}
	}
	if len(rows) > 0 && !usable {
		return nil, errors.New("供应商未返回可关联的法源标识。")
	}
	return sources, nil
}

var sourceHTML = regexp.MustCompile(`(?is)<(?:br\s*/?|/(?:p|div|li|tr|h[1-6]))\s*>|</?[a-z][^>]*>`)

func cleanSourceText(text string) string {
	if !strings.HasPrefix(text, "<") {
		return text
	}
	return strings.TrimSpace(html.UnescapeString(sourceHTML.ReplaceAllStringFunc(text, func(tag string) string {
		if strings.HasPrefix(tag, "</") || strings.HasPrefix(strings.ToLower(tag), "<br") {
			return "\n"
		}
		return ""
	})))
}

func (s *legalService) detail(ctx context.Context, source legalSource) (legalSource, error) {
	if strings.HasPrefix(source.ID, pkulawSourcePrefix) {
		return source, nil
	}
	query := toolQuery("yuandian_get_legal_article_detail", map[string]any{"article_id": source.ID})
	if source.Kind == "case" {
		query = toolQuery("yuandian_get_case_detail", map[string]any{"case_id": source.ID})
	}
	body, err := s.call(ctx, query)
	if err != nil {
		return legalSource{}, err
	}
	rows, ok := body["data"].([]any)
	if !ok {
		rows = []any{body["data"]}
	}
	for _, row := range rows {
		item, _ := row.(map[string]any)
		detail := sourceFrom(item, source.Kind)
		if detail.ID != source.ID || source.Version != "" && detail.Version != source.Version {
			continue
		}
		if source.Kind == "case" {
			normalize := strings.NewReplacer("（", "(", "）", ")", " ", "", "\u3000", "")
			if source.Location != "" && normalize.Replace(detail.Location) != normalize.Replace(source.Location) {
				continue
			}
			detail.Text = valueOf(item, "full_text", "full_content", "document_content", "body")
			if detail.Text == "" {
				content := valueOf(item, "content")
				if strings.Contains(content, "裁判如下") || strings.Contains(content, "判决如下") || strings.Contains(content, "裁定如下") || strings.Contains(content, "本院认为") {
					detail.Text = content
				}
			}
		} else {
			detail.Text = valueOf(item, "content", "full_text", "full_content")
		}
		detail.Text = cleanSourceText(detail.Text)
		if detail.Excerpt == "" {
			detail.Excerpt = source.Excerpt
		}
		if detail.Location == "" {
			detail.Location = source.Location
		}
		if detail.Text == "" && detail.Excerpt == "" {
			return legalSource{}, errors.New("该来源暂未提供可查看的原文。")
		}
		return detail, nil
	}
	return legalSource{}, errors.New("详情回执未返回所选来源及版本。")
}
