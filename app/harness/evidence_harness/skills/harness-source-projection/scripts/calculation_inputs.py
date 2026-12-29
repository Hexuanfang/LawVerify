import re


DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
DECIMAL_TEXT = re.compile(r"\d{1,16}(?:\.\d{1,8})?\Z")


def field_anchor(text, label):
    from ....runtime.skill_runtime import invoke_skill
    return invoke_skill("F1", "field", text, label)


def _field_anchor(text, label):
    matches = list(re.finditer(rf"(?m)^[ \t]*{re.escape(label)}[ \t]*[：:][ \t]*([^\r\n]+)", text))
    if len(matches) != 1:
        return None
    match = matches[0]
    return {"value": match[1].strip(), "quote": match[0], "start": match.start(), "end": match.end()}


def field_value(text, label):
    match = field_anchor(text, label)
    return match["value"] if match else ""


def checked_line(text, line, start=None):
    from ....runtime.skill_runtime import invoke_skill
    return invoke_skill("F1", "line", text, line, start)


def _checked_line(text, line, start=None):
    if start is None:
        return text.splitlines().count(line) == 1
    end = start + len(line)
    return (0 <= start < end <= len(text) and text[start:end] == line
            and (start == 0 or text[start - 1] in "\r\n")
            and (end == len(text) or text[end] in "\r\n"))


def anchored_reference(item, anchor, relation, reason):
    from ....runtime.skill_runtime import invoke_skill
    invoke_skill("F9", "quote", item.text, {"spans": [anchor]})
    source = {key: value for key, value in item.public().items() if key != "text"}
    return {**source, **{key: anchor[key] for key in ("start", "end", "quote")},
            "relation": relation, "reason": reason}


def evidence_reference(item, label, relation, reason):
    return anchored_reference(item, field_anchor(item.text, label), relation, reason)
