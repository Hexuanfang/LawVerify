package main

import (
	"regexp"
	"slices"
	"strconv"
	"strings"
	"unicode"
)

const statuteSpace = `[\s\p{Zs}]*`
const statuteNumber = `[一二三四五六七八九十百千零〇0-9０-９]{1,12}`

var statuteTitles = regexp.MustCompile(`《([^《》\r\n]{1,80}(?:法典|法|条例|规定|解释|规则|办法|细则))》|(?:^|[\s\p{Zs}，。；、：:（(]|根据|依据|依照|按照|适用|参照)((?:中华人民共和国)?(?:民法典|生态环境法典))`)
var statuteArticle = regexp.MustCompile(`^` + statuteSpace + `第` + statuteSpace + `(` + statuteNumber + `(?:` + statuteSpace + `[、,，]` + statuteSpace + `第?` + statuteNumber + `)*)` + statuteSpace + `条(?:之(` + statuteNumber + `))?((?:` + statuteSpace + `第[（(]?` + statuteNumber + `[）)]?(?:款|项|目))*)`)
var statuteListSeparator = regexp.MustCompile(`^` + statuteSpace + `(?:、|，|,|以及|及|和|与|或|至)`)
var statuteNumberToken = regexp.MustCompile(statuteNumber)
var statuteArticleLabel = regexp.MustCompile(`^第?(` + statuteNumber + `)条?(?:之(` + statuteNumber + `))?$`)
var statuteEditionSuffix = regexp.MustCompile(`[\s\p{Zs}]*[（(](?:19|20)[0-9]{2}年?[\s\p{Zs}]*(?:修订|修正|修改|版)[）)]$`)
var chineseDigits = strings.NewReplacer("零", "0", "〇", "0", "一", "1", "二", "2", "三", "3",
	"四", "4", "五", "5", "六", "6", "七", "7", "八", "8", "九", "9")

type statuteCitation struct {
	Key        string   `json:"key"`
	Regulation string   `json:"regulation"`
	Article    string   `json:"article"`
	References []string `json:"references"`
	ReuseKey   string   `json:"reuseKey,omitempty"`
}

func statuteCitations(text string) []statuteCitation {
	var citations []statuteCitation
	positions := make(map[string]int)
	for _, title := range statuteTitles.FindAllStringSubmatchIndex(text, -1) {
		nameStart, nameEnd := title[2], title[3]
		if nameStart < 0 {
			nameStart, nameEnd = title[4], title[5]
		}
		name := canonicalRegulation(text[nameStart:nameEnd])
		remaining := text[title[1]:]
		for {
			match := statuteArticle.FindStringSubmatch(remaining)
			if match == nil {
				break
			}
			for _, number := range statuteNumberToken.FindAllString(match[1], -1) {
				label := "第" + foldStatuteDigits(number) + "条"
				if match[2] != "" {
					label += "之" + foldStatuteDigits(match[2])
				}
				key := "《" + name + "》" + normalizedArticle(label)
				reference := strings.TrimSpace(match[0])
				if index, exists := positions[key]; exists {
					if !slices.Contains(citations[index].References, reference) {
						citations[index].References = append(citations[index].References, reference)
					}
					continue
				}
				positions[key] = len(citations)
				citations = append(citations, statuteCitation{
					Key: key, Regulation: name, Article: label, References: []string{reference},
				})
			}
			remaining = remaining[len(match[0]):]
			separator := statuteListSeparator.FindString(remaining)
			if separator == "" {
				break
			}
			remaining = remaining[len(separator):]
		}
	}
	return citations
}

func canonicalRegulation(name string) string {
	name = strings.TrimSpace(strings.Trim(name, "《》"))
	switch name {
	case "民法典", "生态环境法典":
		return "中华人民共和国" + name
	default:
		return name
	}
}

func foldStatuteDigits(text string) string {
	return strings.Map(func(r rune) rune {
		if r >= '０' && r <= '９' {
			return r - '０' + '0'
		}
		return r
	}, text)
}

func normalizedArticle(label string) string {
	label = strings.Map(func(r rune) rune {
		if unicode.IsSpace(r) {
			return -1
		}
		return r
	}, label)
	parts := statuteArticleLabel.FindStringSubmatch(label)
	if parts == nil {
		return ""
	}
	article := "第" + normalizedStatuteNumber(parts[1]) + "条"
	if parts[2] != "" {
		article += "之" + normalizedStatuteNumber(parts[2])
	}
	return article
}

func normalizedStatuteNumber(number string) string {
	number = foldStatuteDigits(number)
	digits := chineseDigits.Replace(number)
	if n, err := strconv.ParseUint(digits, 10, 64); err == nil {
		return strconv.FormatUint(n, 10)
	}
	units := map[rune]int{'十': 10, '百': 100, '千': 1000}
	value, digit, lastUnit := 0, 0, 10000
	for index, r := range digits {
		if r >= '0' && r <= '9' {
			if digit != 0 {
				return number
			}
			digit = int(r - '0')
			continue
		}
		unit := units[r]
		if index == 0 && unit == 10 {
			digit = 1
		}
		if digit == 0 || unit == 0 || unit >= lastUnit {
			return number
		}
		value += digit * unit
		digit, lastUnit = 0, unit
	}
	return strconv.Itoa(value + digit)
}

func (c statuteCitation) query() legalQuery {
	return toolQuery("yuandian_search_legal_articles", map[string]any{
		"regulation_name": c.Regulation, "keyword": c.Article, "top_k": 3,
	})
}

func matchesStatuteArticle(source legalSource, regulation, article string) bool {
	name := strings.TrimSpace(strings.Trim(strings.TrimSpace(source.Name), "《》"))
	name = strings.TrimPrefix(canonicalRegulation(statuteEditionSuffix.ReplaceAllString(name, "")), "中华人民共和国")
	number := normalizedArticle(article)
	return number != "" && name == strings.TrimPrefix(canonicalRegulation(regulation), "中华人民共和国") &&
		normalizedArticle(source.Location) == number
}
