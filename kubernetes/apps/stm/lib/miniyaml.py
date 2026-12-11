"""A reader for the small YAML subset roles.yaml and persona front matter use.

The Hermes image's python has no PyYAML, and the tools run there with the standard library only.
Supported: block maps (2-space indent), block lists of scalars (`- x`), inline lists `[a, b]`, `{}`/`[]`,
scalars (quoted strings, null/~, true/false, integers, plain text) and `#` comments.
Anything else raises ValueError rather than being guessed at.
"""
import re


def _strip_comment(text: str) -> str:
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or text[i - 1] in " \t"):
            return text[:i]
    return text


def scalar(text: str):
    text = text.strip()
    if text in ("", "null", "~"):
        return None
    if text in ("true", "false"):
        return text == "true"
    if text == "[]":
        return []
    if text == "{}":
        return {}
    if text[0] in "\"'":
        if len(text) < 2 or text[-1] != text[0]:
            raise ValueError(f"unterminated string: {text}")
        return text[1:-1]
    if text[0] == "[":
        if text[-1] != "]":
            raise ValueError(f"unterminated list: {text}")
        return [scalar(part) for part in text[1:-1].split(",") if part.strip()]
    if text[0] in "{&*!|>":
        raise ValueError(f"unsupported YAML: {text}")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def loads(text: str):
    lines = []
    for raw in text.splitlines():
        body = _strip_comment(raw).rstrip()
        if body.strip():
            if "\t" in body[: len(body) - len(body.lstrip())]:
                raise ValueError("tabs are not allowed for indentation")
            lines.append((len(body) - len(body.lstrip(" ")), body.strip()))
    if not lines:
        return {}
    value, pos = _block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise ValueError(f"unexpected indentation near: {lines[pos][1]}")
    return value


def _block(lines, pos, indent):
    if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
        out = []
        while pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("-"):
            out.append(scalar(lines[pos][1][1:]))
            pos += 1
        return out, pos
    out = {}
    while pos < len(lines) and lines[pos][0] == indent:
        text = lines[pos][1]
        key, sep, rest = text.partition(":")
        if not sep or (rest and not rest.startswith(" ")):
            raise ValueError(f"expected 'key: value', got: {text}")
        key = key.strip()
        if key in out:
            raise ValueError(f"duplicate key: {key}")
        pos += 1
        if rest.strip():
            out[key] = scalar(rest)
        elif pos < len(lines) and lines[pos][0] > indent:
            out[key], pos = _block(lines, pos, lines[pos][0])
        else:
            out[key] = None
    return out, pos


def front_matter(text: str) -> tuple[dict, str]:
    """Split a Markdown file into its `---` front matter (parsed) and the body."""
    if not text.startswith("---\n"):
        return {}, text
    head, sep, body = text[4:].partition("\n---\n")
    if not sep:
        raise ValueError("front matter is not closed with ---")
    return loads(head), body.lstrip("\n")
