package main

import (
	"encoding/json"
	"errors"
	"strings"
)

const pkulawSourcePrefix = "pkulaw:"

func (q legalQuery) provider() string {
	switch q.tool {
	case "search_cases", "search_law_articles":
		return "pkulaw"
	default:
		return "yuandian"
	}
}

func pkulawQuery(query legalQuery, kind string) legalQuery {
	var input struct {
		Query      string `json:"query"`
		Regulation string `json:"regulation_name"`
		Keyword    string `json:"keyword"`
		CaseNumber string `json:"case_number"`
	}
	_ = json.Unmarshal(query.args, &input)
	if kind == "statute" {
		text := input.Query
		if input.Regulation != "" {
			text = "《" + input.Regulation + "》" + input.Keyword
		}
		return toolQuery("search_law_articles", map[string]any{"query_text": text, "size": 3})
	}
	text := input.Query
	if input.CaseNumber != "" {
		text = input.CaseNumber
	}
	return toolQuery("search_cases", map[string]any{"text": text, "size": 3})
}

func pkulawSources(body map[string]any, query legalQuery, kind string) ([]legalSource, error) {
	keys := []string{"result"}
	if kind == "case" {
		keys = []string{"authoritative_cases", "ordinary_cases"}
	}
	var rows []any
	for _, key := range keys {
		group, ok := body[key].([]any)
		if !ok {
			if _, present := body[key]; present {
				return nil, errors.New("北大法宝返回的法源列表格式无法识别。")
			}
			continue
		}
		if rows == nil {
			rows = []any{}
		}
		rows = append(rows, group...)
	}
	if rows == nil {
		return nil, errors.New("北大法宝未返回法源列表。")
	}
	var fields struct {
		Law  string `json:"query_text"`
		Case string `json:"text"`
	}
	_ = json.Unmarshal(query.args, &fields)
	articles := statuteCitations(fields.Law)
	number := caseRef.FindString(fields.Case)
	normalizeNumber := strings.NewReplacer("（", "(", "）", ")", " ", "", "\u3000", "")
	var sources []legalSource
	seen := make(map[string]bool)
	usable := false
	for _, row := range rows {
		item, _ := row.(map[string]any)
		gid := valueOf(item, "gid")
		if gid == "" {
			continue
		}
		source := legalSource{ID: pkulawSourcePrefix + gid, Kind: kind, Link: publicSourceURL(item), Level: "北大法宝"}
		if kind == "statute" {
			source.Name = valueOf(item, "law_title")
			source.Location = valueOf(item, "article_label", "article_number")
			source.ID += ":" + source.Location
			source.Version, source.Date = valueOf(item, "doc_no"), valueOf(item, "implementation_date", "issue_date")
			source.Text = cleanSourceText(valueOf(item, "article_content"))
		} else {
			source.Name, source.Location = valueOf(item, "title"), valueOf(item, "case_number")
			source.Court, source.Date = valueOf(item, "courthouse_name"), valueOf(item, "decision_date")
			source.Excerpt = cleanSourceText(valueOf(item, "content", "identified", "referee_result", "ascertain"))
			if text := []rune(source.Excerpt); len(text) > 1000 {
				source.Excerpt = string(text[:1000]) + "…"
			}
		}
		if source.Name == "" || len(source.ID) > 200 || source.Text == "" && source.Excerpt == "" && source.Link == "" {
			continue
		}
		usable = true
		if kind == "statute" && len(articles) > 0 && !matchesStatuteArticle(source, articles[0].Regulation, articles[0].Article) ||
			kind == "case" && number != "" && normalizeNumber.Replace(source.Location) != normalizeNumber.Replace(number) {
			continue
		}
		if !seen[source.ID] {
			sources = append(sources, source)
			seen[source.ID] = true
		}
		if len(sources) == 3 {
			break
		}
	}
	if len(rows) > 0 && !usable {
		return nil, errors.New("北大法宝未返回可关联的法源标识。")
	}
	return sources, nil
}
