"""Small declaration index for Go, Java and TypeScript. No compiler or daemon required."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

LANGUAGES = {".go", ".java", ".ts", ".tsx", ".js", ".jsx"}

SOURCE_SUFFIXES = LANGUAGES | {".py", ".pyi", ".rs", ".cpp", ".h", ".c"}

# Keep strings as single tokens for imports. Delimiters in literals and comments
# must not participate in matching a declaration's body.
_TOKEN = re.compile(
    r'//[^\n]*|/\*[\s\S]*?(?:\*/|\Z)|"""[\s\S]*?(?:"""|\Z)|'
    r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\[\s\S]|[^`\\])*`|"""
    r"[\w$]+|=>|\S"
)
_REGEX = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\[\n])+/[a-z]*")
_IDENTIFIER = re.compile(r"[^\W\d][\w$]*|\$[\w$]*")
_TYPES = {"class", "record", "enum", "interface"}
_TS_DECL = {"function", "const", "let", "var", "type"}


@dataclass
class Entry:
    stamp: tuple[int, ...]
    symbols: dict[str, tuple[int, int]] = field(default_factory=dict)
    imports: set[str] = field(default_factory=set)
    ambiguous: set[str] = field(default_factory=set)
    package: str = ""
    # Only static names. The index never stores complete source files.
    exports: set[str] = field(default_factory=set)
    named_imports: dict[str, set[str]] = field(default_factory=dict)

    def add(self, name: str, start: int, end: int) -> None:
        if name in self.symbols:
            self.ambiguous.add(name)
        else:
            self.symbols[name] = (start, end)


def _lex(text: str, js: bool) -> tuple[list[str], list[int], dict[int, int]]:
    tokens: list[str] = []
    lines: list[int] = []
    pairs: dict[int, int] = {}
    stack: list[int] = []
    pos = 0
    line = 1
    closing = {"}": "{", ")": "(", "]": "["}
    while match := _TOKEN.search(text, pos):
        if js and match[0] == "/" and tokens and tokens[-1] in ("=", "return", "(", "=>", ","):
            match = _REGEX.match(text, match.start()) or match
        value = match[0]
        line += text.count("\n", pos, match.start())
        pos = match.end()
        if not value.startswith(("//", "/*")):
            if value in ("{", "(", "["):
                stack.append(len(tokens))
            elif value in closing and stack and tokens[stack[-1]] == closing[value]:
                pairs[stack.pop()] = len(tokens)
            tokens.append(value)
            lines.append(line)
        line += value.count("\n")
    return tokens, lines, pairs


def scan(text: str, suffix: str, stamp: tuple[int, ...]) -> Entry:
    """Index declarations and imports, skipping nested executable statements."""
    go, java = suffix == ".go", suffix == ".java"
    js = not go and not java
    t, lines, pairs = _lex(text, js)
    entry = Entry(stamp)
    size = len(t)
    t.extend([""] * 3)

    def named(i: int, *, exporting: bool = False) -> set[str]:
        names = set()
        for j in range(i + 1, pairs.get(i, i)):
            if t[j - 1] not in ("{", ","):
                continue
            k = j + int(t[j] == "type" and _IDENTIFIER.fullmatch(t[j + 1]) is not None)
            if exporting and t[k + 1] == "as":
                k += 2
            if _IDENTIFIER.fullmatch(t[k]):
                names.add(t[k])
        return names

    def imports(i: int) -> int:
        if go:
            i += 1
            end = pairs.get(i, i + int(t[i][0:1] not in ('"', "`")))
            for tok in t[i : end + 1]:
                if tok.startswith(('"', "`")):
                    entry.imports.add(tok[1:-1].split("/")[-1])
            return end + 1
        i += 1
        bindings: set[str] = set()
        while i < size and t[i] != ";":
            if js and t[i] == "{" and i in pairs:
                bindings = named(i)
                i = pairs[i] + 1
                continue
            if java and _IDENTIFIER.fullmatch(t[i]) and t[i] != "static":
                if t[i + 1] == ";" or t[i][0].isupper():
                    entry.imports.add(t[i])
            if js and t[i].startswith(("'", '"')):
                path = PurePosixPath(t[i][1:-1])
                module = t[i][1:-1]
                if path.suffix in LANGUAGES:
                    module = module[: -len(path.suffix)]
                entry.imports.add(module)
                if bindings:
                    entry.named_imports.setdefault(module, set()).update(bindings)
                return i + 1
            i += 1
        return i + 1

    def end_of_decl(i: int, stop: int) -> int:
        while i < stop:
            if t[i] == ";":
                return i
            if t[i] == "{":
                # A TS object return type may be followed by the actual body.
                end = pairs.get(i, i)
                if js and t[i - 1] == ":" and t[end + 1] in ("{", "=>"):
                    i = end + 1
                    continue
                return end
            end = pairs.get(i, i)
            if end + 1 < stop and lines[end + 1] > lines[end]:
                if go and t[end] not in ("struct", "interface", ","):
                    return end
                if (
                    js
                    and t[end + 1] not in ("{", "(", "=>", ":", "=", ".", "|", "&")
                    and (t[end] not in ("=", "=>", ":", ",", "|", "&", "extends", "implements"))
                ):
                    return end
            i = end + 1
        return stop - 1

    def scope(i: int, stop: int, prefix: str = "", depth: int = 0) -> None:
        start = i
        while i < stop:
            word = t[i]
            if not prefix and word == "import" and (not js or t[i + 1] != "("):
                i = start = imports(i)
                continue
            if js and not prefix and word == "export":
                if t[i + 1] == "{":
                    entry.exports.update(named(i + 1, exporting=True))
                elif t[i + 1] == "*":
                    entry.exports.add("*")
            if go and word == "package":
                entry.package = t[i + 1]
                i = start = i + 2
                continue
            if word == ";" or word == "{":
                i = start = pairs.get(i, i) + 1
                continue
            if java and prefix and word == "=":
                # Skip method calls in field initializers.
                i = start = end_of_decl(i, stop) + 1
                continue
            if word == "@":
                i += 2
                while i < stop and t[i] == ".":
                    i += 2
                if i < stop and t[i] == "(":
                    i = pairs.get(i, i) + 1
                continue

            owner = prefix
            container = False
            name = i + 1
            if go and not prefix and word in ("func", "type"):
                start = i
                if word == "func" and t[name] == "(" and name in pairs:
                    end = pairs[name]
                    receiver = t[name + 1 : end]
                    if "[" in receiver:
                        receiver = receiver[: receiver.index("[")]
                    if receiver:
                        owner = receiver[-1] + "."
                    name = end + 1
                container = word == "type"
            elif not go and word in _TYPES:
                container = True
            elif js and not prefix and word in _TS_DECL:
                if t[name] == "*":
                    name += 1
            elif (
                prefix
                and _IDENTIFIER.fullmatch(word)
                and (t[i + 1] == "(" or (js and t[i + 1] in ("<", "?", "=", ":")))
            ):
                name = i
            else:
                i = pairs.get(i, i) + 1
                continue
            if name >= stop or not _IDENTIFIER.fullmatch(t[name]):
                i += 1
                continue
            end = end_of_decl(name, stop)
            symbol = owner + t[name]
            entry.add(symbol, lines[start], lines[end])
            if js and not owner and "export" in t[start:i] and "default" not in t[start:i]:
                entry.exports.add(symbol)
            if container and depth < 8 and t[end] == "}":
                opening = next((k for k in range(name, end) if pairs.get(k) == end), None)
                if opening is not None:
                    scope(opening + 1, end, symbol + ".", depth + 1)
            i = start = end + 1

    scope(0, size)
    return entry
