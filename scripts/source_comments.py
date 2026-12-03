"""Find explanatory comments in Python, TypeScript/JavaScript, Rust, C/C++ and shell sources.

Docstrings and doc comments (``///``, ``//!``, ``/** */``) are documentation, not comments.
Tool directives (``# noqa``, ``// @ts-expect-error``, ``// eslint-disable``, a shebang, ...)
are instructions to a tool, not explanations, so neither kind is reported.
"""

from __future__ import annotations

import io
import subprocess
import tokenize
from collections.abc import Iterator
from pathlib import Path

SOURCE_FOLDERS = ("backend", "frontend/src", "native", "scripts", "tests")
SKIPPED_FOLDERS = frozenset({"node_modules", "target", "__pycache__", ".venv", "dist", "build", ".pytest_cache"})

_PYTHON_DIRECTIVES = ("noqa", "type:", "pragma", "pylint:", "fmt:", "isort:", "ruff:", "mypy:",
                      "-*- coding", "coding:", "coding=")
_C_FAMILY_DIRECTIVES = ("@ts-", "eslint-", "eslint ", "prettier-ignore", "istanbul ignore", "v8 ignore",
                        "c8 ignore", "@vite-ignore", "# sourcemappingurl", "#region", "#endregion",
                        "<reference", "SAFETY:", "NOLINT", "clang-format", "@vitest-environment",
                        "@jsx", "@refresh")
_SHELL_DIRECTIVES = ("shellcheck",)

_LANGUAGES = {".py": "python", ".ts": "script", ".tsx": "script", ".js": "script", ".mjs": "script",
              ".cjs": "script", ".jsx": "script", ".rs": "rust", ".c": "cpp", ".cc": "cpp", ".cpp": "cpp",
              ".h": "cpp", ".hpp": "cpp", ".sh": "shell"}

_REGEX_FOLLOWS = set("(,=:[!&|?{};+-*%<>~^") | {""}
_REGEX_KEYWORDS = frozenset({"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void",
                             "throw", "yield", "await", "instanceof"})


def language_of(path: Path) -> str | None:
    return _LANGUAGES.get(path.suffix)


def _git_visible_files(root: Path) -> set[str] | None:
    listed = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                             *SOURCE_FOLDERS], cwd=root, capture_output=True, check=False)
    if listed.returncode:
        return None
    return {name.decode("utf-8") for name in listed.stdout.split(b"\0") if name}


def source_files(root: Path) -> Iterator[Path]:
    """Source files a checkout owns: tracked or new, never ignored outputs such as test runs."""
    visible = _git_visible_files(root) if (root / ".git").exists() else None
    for folder in SOURCE_FOLDERS:
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            relative = path.relative_to(root)
            if (path.is_file() and language_of(path) and not SKIPPED_FOLDERS.intersection(relative.parts)
                    and (visible is None or relative.as_posix() in visible)):
                yield path


def _is_directive(body: str, directives: tuple[str, ...]) -> bool:
    text = body.strip()
    return any(text.lower().startswith(prefix.lower()) for prefix in directives)


def python_comments(text: str) -> Iterator[int]:
    lines = text.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, SyntaxError, IndentationError):
        return
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        line = token.start[0]
        body = token.string[1:]
        if line == 1 and token.string.startswith("#!"):
            continue
        if line <= 2 and _is_directive(body, ("-*- coding", "coding:", "coding=")):
            continue
        if not _is_directive(body, _PYTHON_DIRECTIVES) and line <= len(lines):
            yield line


def shell_comments(text: str) -> Iterator[int]:
    for number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped.startswith("#") or (number == 1 and stripped.startswith("#!")):
            continue
        if not _is_directive(stripped[1:], _SHELL_DIRECTIVES):
            yield number


class _Scanner:
    """A lexer for C-family sources that knows strings, templates, regexes and raw strings."""

    def __init__(self, text: str, language: str):
        self.text = text
        self.language = language
        self.index = 0
        self.line = 1
        self.previous = ""
        self.found: list[int] = []

    def peek(self, offset: int = 0) -> str:
        position = self.index + offset
        return self.text[position] if position < len(self.text) else ""

    def advance(self, count: int = 1) -> None:
        for _ in range(count):
            if self.index < len(self.text):
                if self.text[self.index] == "\n":
                    self.line += 1
                self.index += 1

    def scan(self) -> list[int]:
        self.code(until_brace=False)
        return self.found

    def code(self, until_brace: bool) -> None:
        depth = 0
        while self.index < len(self.text):
            char = self.peek()
            if char == "/" and self.peek(1) == "/":
                self.line_comment()
            elif char == "/" and self.peek(1) == "*":
                self.block_comment()
            elif char == "{":
                depth += 1
                self.symbol(char)
            elif char == "}":
                if until_brace and depth == 0:
                    self.advance()
                    return
                depth -= 1
                self.symbol(char)
            elif self.raw_string_start():
                pass
            elif char == '"':
                self.quoted('"')
            elif char == "'":
                self.single_quote()
            elif char == "`" and self.language == "script":
                self.template()
            elif char == "/" and self.language == "script" and self.regex_allowed():
                self.regex()
            elif char.isalnum() or char in "_$":
                self.word()
            elif char.isspace():
                self.advance()
            else:
                self.symbol(char)

    def symbol(self, char: str) -> None:
        self.previous = char
        self.advance()

    def word(self) -> None:
        start = self.index
        while self.peek() and (self.peek().isalnum() or self.peek() in "_$"):
            self.advance()
        self.previous = self.text[start:self.index]

    def regex_allowed(self) -> bool:
        if self.index > 0 and self.text[self.index - 1] == "<":
            return False
        return self.previous in _REGEX_FOLLOWS or self.previous in _REGEX_KEYWORDS

    def line_comment(self) -> None:
        start, line = self.index, self.line
        while self.peek() and self.peek() != "\n":
            self.advance()
        body = self.text[start + 2:self.index]
        if not self.documentation(body, block=False) and not _is_directive(body, _C_FAMILY_DIRECTIVES):
            self.found.append(line)

    def block_comment(self) -> None:
        start, line = self.index, self.line
        self.advance(2)
        nesting = 1
        while self.peek() and nesting:
            if self.peek() == "*" and self.peek(1) == "/":
                nesting -= 1
                self.advance(2)
            elif self.language == "rust" and self.peek() == "/" and self.peek(1) == "*":
                nesting += 1
                self.advance(2)
            else:
                self.advance()
        body = self.text[start + 2:self.index - 2]
        if not self.documentation(body, block=True) and not _is_directive(body.lstrip("*"), _C_FAMILY_DIRECTIVES):
            self.found.append(line)

    @staticmethod
    def documentation(body: str, block: bool) -> bool:
        if block:
            return body.startswith("*") and not body.startswith("**") or body.startswith("!")
        return (body.startswith("/") and not body.startswith("//")) or body.startswith("!")

    def raw_string_start(self) -> bool:
        if self.language == "rust":
            offset = 1 if self.peek() == "b" else 0
            if self.peek(offset) != "r" or (self.index > 0 and (self.text[self.index - 1].isalnum()
                                                                  or self.text[self.index - 1] == "_")):
                return False
            hashes = 0
            while self.peek(offset + 1 + hashes) == "#":
                hashes += 1
            if self.peek(offset + 1 + hashes) != '"':
                return False
            self.advance(offset + 2 + hashes)
            closing = '"' + "#" * hashes
            while self.peek() and self.text[self.index:self.index + len(closing)] != closing:
                self.advance()
            self.advance(len(closing))
            self.previous = "string"
            return True
        if self.language == "cpp" and self.peek() == "R" and self.peek(1) == '"':
            opening = self.text.find("(", self.index + 2)
            if opening < 0:
                return False
            delimiter = self.text[self.index + 2:opening]
            closing = ")" + delimiter + '"'
            end = self.text.find(closing, opening)
            self.advance((end + len(closing) if end >= 0 else len(self.text)) - self.index)
            self.previous = "string"
            return True
        return False

    def quoted(self, quote: str) -> None:
        self.advance()
        while self.peek() and self.peek() != quote:
            if self.peek() == "\\":
                self.advance(2)
            elif self.peek() == "\n" and self.language == "script":
                break
            else:
                self.advance()
        self.advance()
        self.previous = "string"

    def single_quote(self) -> None:
        if self.language == "script":
            self.quoted("'")
            return
        before = self.text[self.index - 1] if self.index else ""
        if self.language == "cpp" and before.isalnum():
            self.advance()
            return
        if self.language == "rust" and self.peek(1) != "\\" and self.peek(2) != "'":
            self.advance()
            self.word()
            return
        self.quoted("'")

    def template(self) -> None:
        self.advance()
        while self.peek() and self.peek() != "`":
            if self.peek() == "\\":
                self.advance(2)
            elif self.peek() == "$" and self.peek(1) == "{":
                self.advance(2)
                self.code(until_brace=True)
            else:
                self.advance()
        self.advance()
        self.previous = "string"

    def regex(self) -> None:
        self.advance()
        in_class = False
        while self.peek() and self.peek() != "\n":
            char = self.peek()
            if char == "\\":
                self.advance(2)
                continue
            if char == "[":
                in_class = True
            elif char == "]":
                in_class = False
            elif char == "/" and not in_class:
                break
            self.advance()
        self.advance()
        while self.peek().isalpha():
            self.advance()
        self.previous = "regex"


def comment_lines(path: Path) -> list[int]:
    language = language_of(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    if language == "python":
        return list(python_comments(text))
    if language == "shell":
        return list(shell_comments(text))
    if language is None:
        return []
    return _Scanner(text, language).scan()
