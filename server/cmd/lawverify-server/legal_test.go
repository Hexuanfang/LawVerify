package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func TestAppendixStatutesRetryExactEmpty(t *testing.T) {
	const civil = "中华人民共和国民法典"
	const partnership = "中华人民共和国合伙企业法"
	const procedure = "中华人民共和国民事诉讼法"
	articles := []struct{ law, label string }{
		{civil, "第九百六十七条"}, {civil, "第九百六十八条"}, {civil, "第九百六十九条"},
		{civil, "第九百七十二条"}, {civil, "第九百七十八条"}, {civil, "第五百九十二条"},
		{partnership, "第十六条"}, {partnership, "第二十条"}, {partnership, "第三十三条"}, {procedure, "第六十八条"},
	}
	var text strings.Builder
	for i, reference := range articles {
		fmt.Fprintf(&text, "%d. 《%s》\n%s（合成附录条目）\n", i+1, reference.law, reference.label)
	}
	var primary, backup atomic.Int32
	gateway := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var request struct {
			ID, Method string
			Params     struct {
				Name      string
				Arguments json.RawMessage
			}
		}
		if err := json.NewDecoder(r.Body).Decode(&request); err != nil {
			t.Error(err)
			w.WriteHeader(400)
			return
		}
		switch request.Method {
		case "initialize":
			w.Header().Set("Mcp-Session-Id", "appendix-test")
			fmt.Fprintf(w, `{"id":%q,"result":{}}`, request.ID)
		case "notifications/initialized":
			w.WriteHeader(202)
		case "tools/call":
			var arguments struct {
				Search string `json:"query_text"`
				Law    string `json:"regulation_name"`
				Label  string `json:"keyword"`
			}
			if err := json.Unmarshal(request.Params.Arguments, &arguments); err != nil {
				t.Error(err)
			}
			switch request.Params.Name {
			case "search_law_articles":
				primary.Add(1)
				result := "[]"
				citation := statuteCitations(arguments.Search)
				if len(citation) == 1 && citation[0].Regulation == civil {
					result = fmt.Sprintf(`[{"gid":%q,"law_title":"民法典","article_label":%q,"article_content":"合成法条摘录"}]`, citation[0].Article, citation[0].Article)
				}
				fmt.Fprintf(w, `{"id":%q,"result":{"structuredContent":{"result":%s}}}`, request.ID, result)
			case "yuandian_search_legal_articles":
				backup.Add(1)
				version := "（2006年修订）"
				if arguments.Law == procedure {
					version = "（2023年修正）"
				}
				fmt.Fprintf(w, `{"id":%q,"result":{"structuredContent":{"success":true,"results":[
					{"article_id":"wrong","regulation_name":"另一法律","article_number":%q},
					{"article_id":"backup","regulation_name":%q,"article_number":%q,"snippet":"合成法条摘录"}
				]}}}`, request.ID, arguments.Label, arguments.Law+version, arguments.Label)
			default:
				t.Errorf("unexpected tool %s", request.Params.Name)
				w.WriteHeader(400)
			}
		}
	}))
	defer gateway.Close()
	t.Setenv("LAWVERIFY_CLOUD_URL", gateway.URL)
	t.Setenv("LAWVERIFY_CLOUD_TOKEN", "appendix-test")
	t.Setenv("LAWVERIFY_MCP_PRIMARY", "pkulaw")
	t.Setenv("LAWVERIFY_MCP_CALL_BUDGET", "24")
	service := newLegalService()
	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	job := &legalJob{cancel: cancel}
	service.run(ctx, job, legalRequest{
		Chunks:    []documentChunk{{ID: 1, Start: 1, End: 10, Text: text.String()}},
		Completed: map[int]map[string]bool{1: {"case": true}},
	})
	if len(job.updates) != 11 || len(job.updates[0].Articles) != 10 {
		t.Fatalf("expected ten planned and queried citations, got %+v", job.updates)
	}
	for i, update := range job.updates[1:] {
		if update.State != "ready" || len(update.Sources) != 1 {
			t.Errorf("%s %s: %+v", articles[i].law, articles[i].label, update)
		}
	}
	if primary.Load() != 10 || backup.Load() != 4 {
		t.Fatalf("primary calls = %d, backup calls = %d", primary.Load(), backup.Load())
	}
}

func TestStatuteCodeQueries(t *testing.T) {
	tests := []struct {
		name, text, regulation, article string
	}{
		{"出资义务", "《中华人民共和国民法典》第九百六十八条规定：", "中华人民共和国民法典", "第九百六十八条"},
		{"合伙财产", "根据《中华人民共和国民法典》第九百六十九条：", "中华人民共和国民法典", "第九百六十九条"},
		{"亏损分担", "根据《中华人民共和国民法典》第九百七十二条之规定", "中华人民共和国民法典", "第九百七十二条"},
		{"民法典简称", "《民法典》第九百七十二条明确规定", "中华人民共和国民法典", "第九百七十二条"},
		{"阿拉伯数字", "《民法典》第972条", "中华人民共和国民法典", "第972条"},
		{"生态环境法典全称", "《中华人民共和国生态环境法典》　第一千二百四十二条", "中华人民共和国生态环境法典", "第一千二百四十二条"},
		{"生态环境法典简称", "《生态环境法典》\n第一条", "中华人民共和国生态环境法典", "第一条"},
		{"其他法典", "《示例国民法典》第一条", "示例国民法典", "第一条"},
		{"现有法律名称", "《中华人民共和国民事诉讼法》第一条", "中华人民共和国民事诉讼法", "第一条"},
		{"普通书名", "详见《现代汉语词典》第一条", "", ""},
		{"大陆法典无书名号", "依据民法典第九百七十二条", "中华人民共和国民法典", "第九百七十二条"},
		{"外国法典无书名号", "依据法国民法典第一条", "", ""},
		{"无条号", "依据《民法典》", "", ""},
		{"同一分片多个条号", "《民法典》第九百六十八条、第九百六十九条", "中华人民共和国民法典", "第九百六十八条"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			citations := statuteCitations(tt.text)
			if tt.regulation == "" {
				if len(citations) > 0 {
					t.Fatalf("unexpected citations: %+v", citations)
				}
				return
			}
			if len(citations) == 0 {
				t.Fatal("missing statute citation")
			}
			query := citations[0].query()
			expected := toolQuery("yuandian_search_legal_articles", map[string]any{
				"regulation_name": tt.regulation, "keyword": tt.article, "top_k": 3,
			})
			if query.tool != expected.tool || string(query.args) != string(expected.args) {
				t.Fatalf("query = %s %s, want %s %s", query.tool, query.args, expected.tool, expected.args)
			}
		})
	}
}

func TestPKULawFiltersCodeArticle(t *testing.T) {
	query := pkulawQuery(statuteCitations("《民法典》第九百七十二条")[0].query(), "statute")
	var body map[string]any
	if err := json.Unmarshal([]byte(`{"result":[
		{"gid":"wrong","law_title":"中华人民共和国民法典","article_label":"第九百六十九条","article_content":"合伙财产"},
		{"gid":"right","law_title":"民法典","article_label":"第972条","article_content":"亏损分担"}
	]}`), &body); err != nil {
		t.Fatal(err)
	}
	sources, err := pkulawSources(body, query, "statute")
	if err != nil || len(sources) != 1 || sources[0].ID != "pkulaw:right:第972条" {
		t.Fatalf("sources = %+v, error = %v", sources, err)
	}
}

func TestStatuteCitationList(t *testing.T) {
	text := "依据《民法典》第九百六十八、969条及第９７２条第一款和第九百七十二条第（二）项，结合《生态环境法典》第一千二百四十二条。《刑法》第133条之一。"
	got := statuteCitations(text)
	want := []string{
		"《中华人民共和国民法典》第968条",
		"《中华人民共和国民法典》第969条",
		"《中华人民共和国民法典》第972条",
		"《中华人民共和国生态环境法典》第1242条",
		"《刑法》第133条之1",
	}
	if len(got) != len(want) {
		t.Fatalf("got %d citations: %+v", len(got), got)
	}
	for i, key := range want {
		if got[i].Key != key {
			t.Errorf("citation %d = %q, want %q", i, got[i].Key, key)
		}
	}
	if strings.Join(got[2].References, "/") != "第９７２条第一款/第九百七十二条第（二）项" {
		t.Fatalf("references = %+v", got[2].References)
	}
}

func TestLegalSearchAndDetail(t *testing.T) {
	var calls atomic.Int32
	exactCalls := make(chan string, 8)
	cloud := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if (r.URL.Path != "/api/ai/mcp/yuandian" && r.URL.Path != "/api/ai/mcp/pkulaw") || r.Header.Get("Authorization") != "Bearer test-session" || len(r.Header.Get("X-Ai-Request-Id")) != 36 {
			t.Error("unexpected gateway route, session or request id")
			w.WriteHeader(400)
			return
		}
		var request struct {
			ID, Method string
			Params     struct {
				Name      string
				Arguments map[string]any
				Meta      map[string]string `json:"_meta"`
			}
		}
		if json.NewDecoder(r.Body).Decode(&request) != nil {
			t.Error("invalid request")
			w.WriteHeader(400)
			return
		}
		session := "test-mcp"
		if r.URL.Path == "/api/ai/mcp/pkulaw" {
			session = "test-pkulaw"
			if request.Params.Meta["lawverify/source"] == "statute" {
				session = "test-pkulaw-law"
			}
		}
		if request.Method != "initialize" && r.Header.Get("Mcp-Session-Id") != session {
			t.Error("MCP session not propagated")
		}
		switch request.Method {
		case "initialize":
			w.Header().Set("Mcp-Session-Id", session)
			fmt.Fprintf(w, `{"id":%q,"result":{}}`, request.ID)
		case "notifications/initialized":
			w.WriteHeader(202)
		case "tools/call":
			calls.Add(1)
			var body string
			switch request.Params.Name {
			case "yuandian_search_legal_articles":
				article, _ := request.Params.Arguments["keyword"].(string)
				if request.Params.Arguments["regulation_name"] != "中华人民共和国民法典" {
					t.Errorf("unexpected regulation: %+v", request.Params.Arguments)
				}
				exactCalls <- article
				body = fmt.Sprintf(`{"success":true,"results":[
					{"article_id":"wrong","regulation_name":"民法典","article_number":"第一条"},
					{"article_id":%q,"regulation_name":"民法典","article_number":%q}]}`, article, article)
			case "yuandian_semantic_search_legal_articles":
				if request.Params.Arguments["query"] == "退款" {
					w.WriteHeader(http.StatusPaymentRequired)
					return
				}
				if request.Params.Arguments["query"] == "违约金" {
					body = `{"success":false}`
					break
				}
				if request.Params.Arguments["query"] != "借款" {
					t.Error("unexpected query fields", request.Params.Arguments)
				}
				body = `{"success":true,"results":{"law_article_list":[{"article_id":"a1","regulation_name":"测试法律","article_number":"第一条","regulation_id":"v1"}]}}`
			case "yuandian_semantic_search_cases":
				body = `{"success":true,"results":[{"case_id":"c1","case_number":"（2020）测试1号","title":"测试裁判"}]}`
			case "yuandian_get_legal_article_detail":
				if request.Params.Arguments["article_id"] != "a1" {
					t.Error("unexpected source selector")
				}
				body = `{"success":true,"data":{"article_id":"a1","regulation_name":"测试法律","regulation_id":"v1","content":"测试条文原文"}}`
			case "search_law_articles":
				if session != "test-pkulaw-law" || r.URL.Path != "/api/ai/mcp/pkulaw" {
					t.Error("北大法宝法条检索走错会话")
				}
				if request.Params.Arguments["query_text"] == "借款" {
					body = `{"success":false}`
					break
				}
				body = `{"result":[{"gid":"p1","law_title":"测试法律","article_label":"第二条","article_content":"备用法条原文","citation":"https://www.pkulaw.com/law/test"}]}`
			case "search_cases":
				if session != "test-pkulaw" || request.Params.Arguments["text"] != "借款" {
					t.Error("北大法宝类案路由或参数不正确")
				}
				body = `{"authoritative_cases":[],"ordinary_cases":[{"gid":"p2","title":"备用案例","case_number":"（2020）测试2号","identified":"案例要旨","url":"https://www.pkulaw.com/case/test"}]}`
			default:
				t.Errorf("unexpected tool %s", request.Params.Name)
			}
			if strings.Contains(request.Params.Name, "cases") {
				w.Header().Set("Content-Type", "text/event-stream")
				fmt.Fprintf(w, "event: message\ndata: {\"id\":%q,\"result\":{\"content\":[{\"text\":%q}]}}\n\n", request.ID, body)
			} else {
				fmt.Fprintf(w, `{"id":%q,"result":{"structuredContent":%s}}`, request.ID, body)
			}
		}
	}))
	defer cloud.Close()
	t.Setenv("LAWVERIFY_CLOUD_URL", cloud.URL)
	t.Setenv("LAWVERIFY_CLOUD_TOKEN", "test-session")
	t.Setenv("LAWVERIFY_MCP_CALL_BUDGET", "24")
	t.Setenv("LAWVERIFY_MCP_PRIMARY", "yuandian")
	service := newLegalService()
	waitJob := func(op string, req legalRequest) map[string]any {
		t.Helper()
		value, err := service.handle(op, req)
		if err != nil {
			t.Fatal(err)
		}
		id := value.(map[string]string)["jobId"]
		defer service.handle("cancelLegalJob", legalRequest{JobID: id})
		for deadline := time.Now().Add(4 * time.Second); time.Now().Before(deadline); time.Sleep(time.Millisecond) {
			value, err = service.handle("readLegalJob", legalRequest{JobID: id})
			if err != nil {
				t.Fatal(err)
			}
			result := value.(map[string]any)
			if result["done"].(bool) {
				return result
			}
		}
		t.Fatal("job did not complete")
		return nil
	}
	result := waitJob("startLegalSearch", legalRequest{Chunks: []documentChunk{
		{ID: 1, Start: 1, End: 1, Text: "张三陈述借款事实。"},
		{ID: 2, Start: 2, End: 2, Text: "李四否认借款事实。"},
	}})
	updates := result["updates"].([]legalUpdate)
	if len(updates) != 4 || calls.Load() != 2 || updates[0].State != "ready" || updates[1].State != "ready" || updates[2].ChunkID != 2 || updates[2].Sources[0].ID != "a1" {
		t.Fatalf("unexpected lookup results: %+v; calls %v", updates, calls.Load())
	}
	detail := waitJob("startLegalDetail", legalRequest{Source: &updates[0].Sources[0]})
	if source := detail["detail"].(*legalSource); source == nil || source.Text != "测试条文原文" {
		t.Fatalf("unexpected detail: %+v", detail)
	}
	partial := waitJob("startLegalSearch", legalRequest{Chunks: []documentChunk{
		{ID: 1, Start: 1, End: 1, Text: "请求违约金。"},
	}})
	updates = partial["updates"].([]legalUpdate)
	if len(updates) != 2 || updates[0].State != "ready" || updates[0].Tool != "search_law_articles" || updates[1].State != "ready" || updates[1].Tool != "yuandian_semantic_search_cases" || partial["message"] != "" {
		t.Fatalf("应仅回退失败的法条检索: %+v", partial)
	}
	before := calls.Load()
	detail = waitJob("startLegalDetail", legalRequest{Source: &updates[0].Sources[0]})
	if source := detail["detail"].(*legalSource); source == nil || source.Text != "备用法条原文" || calls.Load() != before {
		t.Fatalf("备用法条应使用已取得的原文: %+v", detail)
	}
	service = newLegalService()
	service.primary = "pkulaw"
	reverse := waitJob("startLegalSearch", legalRequest{Chunks: []documentChunk{{ID: 1, Start: 1, End: 1, Text: "借款。"}}})
	updates = reverse["updates"].([]legalUpdate)
	if updates[0].Tool != "yuandian_semantic_search_legal_articles" || updates[0].State != "ready" || updates[1].Tool != "search_cases" || updates[1].State != "ready" || updates[1].Sources[0].Text != "" || updates[1].Sources[0].Link == "" || updates[1].Sources[0].Excerpt == "" {
		t.Fatalf("应反向回退且保留案例的来源语义: %+v", reverse)
	}
	service.primary = "yuandian"
	before = calls.Load()
	blocked := waitJob("startLegalSearch", legalRequest{Chunks: []documentChunk{{ID: 1, Start: 1, End: 1, Text: "退款。"}}})
	updates = blocked["updates"].([]legalUpdate)
	if updates[0].State != "failed" || updates[1].State != "paused" || calls.Load() != before+1 {
		t.Fatalf("云端账户余额不足应暂停后续付费请求: %+v", blocked)
	}

	service = newLegalService()
	service.budget = 1
	req := legalRequest{Chunks: []documentChunk{
		{ID: 1, Start: 1, End: 1, Text: "根据《民法典》第九百六十八条、第969条。"},
		{ID: 2, Start: 2, End: 2, Text: "依据《中华人民共和国民法典》第968条第一款。"},
	}, Completed: map[int]map[string]bool{1: {"case": true}, 2: {"case": true}}}
	partial = waitJob("startLegalSearch", req)
	updates = partial["updates"].([]legalUpdate)
	if len(updates) != 5 || len(updates[0].Articles) != 2 || updates[1].State != "ready" ||
		len(updates[1].Sources) != 1 || updates[1].Sources[0].ID != "第九百六十八条" ||
		updates[2].State != "paused" || updates[4].State != "ready" || len(exactCalls) != 1 {
		t.Fatalf("法条应按共享预算检索，保留命中并复用重复查询: %+v", partial)
	}
	if article := <-exactCalls; article != "第九百六十八条" {
		t.Fatalf("first queried article = %s", article)
	}

	saved := "《民法典》第九百六十八条"
	req.CompletedArticles = []string{saved}
	resumed := waitJob("startLegalSearch", req)
	updates = resumed["updates"].([]legalUpdate)
	if len(updates) != 3 || updates[0].Articles[0].ReuseKey != saved || updates[2].Articles[0].ReuseKey != saved ||
		updates[1].State != "ready" || len(exactCalls) != 1 || resumed["message"] != "" {
		t.Fatalf("续查应复用旧查询并仅执行未完成的法条检索: %+v", resumed)
	}
	if article := <-exactCalls; article != "第969条" {
		t.Fatalf("resumed article = %s", article)
	}
}
