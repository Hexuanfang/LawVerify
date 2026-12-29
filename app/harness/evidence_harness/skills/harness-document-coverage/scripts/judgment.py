"""原审文书段落边界，供程序核验与案内引证共用。"""
import re

JUDGMENT_SECTIONS = re.compile(r"(?m)^\s*(?P<reasoning>本院认为|裁判理由)\s*[：:]|"
                               r"^\s*(?P<disposition>裁判主文|判决主文|判决如下|裁定如下)\s*[：:]|"
                               r"^\s*(?P<footer>如不服本|审判长|审判员|书记员)")
FINAL_DISPOSITION = re.compile(r"(?m)^[ \t]*本(判决|裁定)为终审\1[。．]?[ \t]*\r?$")
SECTION_HEADINGS = {"本院认为", "裁判理由", "裁判主文", "判决主文", "判决如下", "裁定如下", "决定如下"}


def sections(text):
    heads = list(JUDGMENT_SECTIONS.finditer(text))
    return [(head.lastgroup, head.start(), head.end(), heads[i + 1].start() if i + 1 < len(heads) else len(text))
            for i, head in enumerate(heads)]
