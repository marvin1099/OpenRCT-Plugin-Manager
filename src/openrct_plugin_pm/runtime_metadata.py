from __future__ import annotations

import json
import re
from dataclasses import dataclass

_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
MAX_RUNTIME_METADATA_BYTES = 2 * 1024 * 1024
_REGEX_PREFIX_KEYWORDS = {
    "await",
    "case",
    "delete",
    "do",
    "else",
    "in",
    "instanceof",
    "of",
    "return",
    "throw",
    "typeof",
    "void",
    "yield",
}


@dataclass(frozen=True, slots=True)
class RuntimeMetadata:
    """Best-effort statically resolved names registered by one JavaScript file."""

    names: tuple[str, ...]
    resolved: bool


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    value: str


def scan_runtime_metadata(source: bytes) -> RuntimeMetadata:
    """Read literal registerPlugin names without evaluating untrusted JavaScript."""
    if len(source) > MAX_RUNTIME_METADATA_BYTES:
        return RuntimeMetadata((), False)
    try:
        text = source.decode("utf-8-sig")
    except UnicodeDecodeError:
        return RuntimeMetadata((), False)

    tokens = _tokenize(text)
    constants = _string_constants(tokens)
    names: list[str] = []
    resolved = True
    for index, token in enumerate(tokens[:-1]):
        if token.kind != "identifier" or token.value != "registerPlugin":
            continue
        if tokens[index + 1].value != "(":
            continue
        opening = index + 2
        if opening >= len(tokens) or tokens[opening].value != "{":
            resolved = False
            continue
        closing = _matching_token(tokens, opening, "{", "}")
        if closing is None:
            resolved = False
            continue
        expression = _top_level_property(tokens, opening + 1, closing, "name")
        name = _resolve_string(expression, constants) if expression else None
        if name is None:
            resolved = False
            continue
        if name not in names:
            names.append(name)
    return RuntimeMetadata(tuple(names), resolved)


def _tokenize(source: str) -> list[_Token]:
    tokens: list[_Token] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char.isspace():
            index += 1
            continue
        if source.startswith("//", index):
            newline = source.find("\n", index + 2)
            index = len(source) if newline < 0 else newline + 1
            continue
        if source.startswith("/*", index):
            end = source.find("*/", index + 2)
            index = len(source) if end < 0 else end + 2
            continue
        if char == "/" and _regex_can_start(tokens):
            regex_end = _skip_regex_literal(source, index)
            if regex_end is not None:
                tokens.append(_Token("regex", ""))
                index = regex_end
                continue
        if char in ("'", '"', "`"):
            token, index = _read_string(source, index, char)
            tokens.append(token)
            continue
        match = _IDENTIFIER.match(source, index)
        if match:
            tokens.append(_Token("identifier", match.group()))
            index = match.end()
            continue
        tokens.append(_Token("punctuation", char))
        index += 1
    return tokens


def _regex_can_start(tokens: list[_Token]) -> bool:
    if not tokens:
        return True
    previous = tokens[-1]
    return previous.value in {"=", "(", "[", "{", ":", ",", ";", "!", "?", "&", "|"} or (
        previous.kind == "identifier" and previous.value in _REGEX_PREFIX_KEYWORDS
    )


def _skip_regex_literal(source: str, start: int) -> int | None:
    index = start + 1
    in_character_class = False
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "\n" or char == "\r":
            return None
        if char == "[":
            in_character_class = True
        elif char == "]":
            in_character_class = False
        elif char == "/" and not in_character_class:
            index += 1
            while index < len(source) and (source[index].isalpha() or source[index].isdigit()):
                index += 1
            return index
        index += 1
    return None


def _read_string(source: str, start: int, quote: str) -> tuple[_Token, int]:
    index = start + 1
    content: list[str] = []
    dynamic_template = False
    while index < len(source):
        char = source[index]
        if char == quote:
            raw = "".join(content)
            if quote == "`" and dynamic_template:
                return _Token("dynamic-string", ""), index + 1
            try:
                value = json.loads(f'"{raw}"') if quote == '"' else _decode_js_string(raw)
            except (ValueError, json.JSONDecodeError):
                return _Token("dynamic-string", ""), index + 1
            return _Token("string", value), index + 1
        if char == "\\":
            if index + 1 >= len(source):
                return _Token("dynamic-string", ""), len(source)
            content.append(char)
            content.append(source[index + 1])
            index += 2
            continue
        if quote == "`" and source.startswith("${", index):
            dynamic_template = True
        content.append(char)
        index += 1
    return _Token("dynamic-string", ""), len(source)


def _decode_js_string(raw: str) -> str:
    # JSON handles the shared escape subset; single-quoted JS strings need their
    # quote escaped before passing through the same safe decoder.
    encoded = raw.replace('"', '\\"')
    value = json.loads(f'"{encoded}"')
    if not isinstance(value, str):
        raise ValueError("invalid string literal")
    return value


def _string_constants(tokens: list[_Token]) -> dict[str, str]:
    candidates: dict[str, set[str]] = {}
    index = 0
    while index + 3 < len(tokens):
        token = tokens[index]
        if (
            token.kind == "identifier"
            and token.value in {"const", "let", "var"}
            and tokens[index + 1].kind == "identifier"
            and tokens[index + 2].value == "="
            and tokens[index + 3].kind == "string"
        ):
            candidates.setdefault(tokens[index + 1].value, set()).add(tokens[index + 3].value)
        index += 1
    return {name: next(iter(values)) for name, values in candidates.items() if len(values) == 1}


def _matching_token(
    tokens: list[_Token], opening: int, open_value: str, close_value: str
) -> int | None:
    depth = 0
    for index in range(opening, len(tokens)):
        if tokens[index].value == open_value:
            depth += 1
        elif tokens[index].value == close_value:
            depth -= 1
            if depth == 0:
                return index
    return None


def _top_level_property(
    tokens: list[_Token], start: int, end: int, property_name: str
) -> list[_Token] | None:
    depth = {"{": 0, "[": 0, "(": 0}
    segment_start = start
    for index in range(start, end + 1):
        if index == end or (
            tokens[index].value == "," and all(value == 0 for value in depth.values())
        ):
            segment = tokens[segment_start:index]
            if (
                len(segment) >= 3
                and (
                    (segment[0].kind == "identifier" and segment[0].value == property_name)
                    or (segment[0].kind == "string" and segment[0].value == property_name)
                )
                and segment[1].value == ":"
            ):
                return segment[2:]
            segment_start = index + 1
            continue
        value = tokens[index].value
        if value in depth:
            depth[value] += 1
        elif value == "}":
            depth["{"] -= 1
        elif value == "]":
            depth["["] -= 1
        elif value == ")":
            depth["("] -= 1
    return None


def _resolve_string(expression: list[_Token], constants: dict[str, str]) -> str | None:
    if len(expression) == 1 and expression[0].kind == "string":
        return expression[0].value
    if len(expression) == 1 and expression[0].kind == "identifier":
        return constants.get(expression[0].value)
    return None
