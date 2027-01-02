from __future__ import annotations

from pathlib import Path

import pytest

from scripts.check_bilingual_release_notes import compare, main

NOTE = """[English](#v1-en) · [中文](#v1-zh)

<a id="v1-en"></a>

# Release

- In December the suite passed 1.1 million rows at `a1b2c3d4` on 2 hosts.
- Read the [guide](https://example.test/README.md#quick-start).

| Rows | SE |
|---|---|
| 1,000 | −0.25 |

```sh
run --all
```

---

<a id="v1-zh"></a>

# 发布

- 12 月，整套测试在 2 台主机上以 `a1b2c3d4` 通过 110 万行。
- 阅读[指南](https://example.test/README.zh-CN.md#快速上手)。

| 行数 | 标准误 |
|---|---|
| 1,000 | −0.25 |

```sh
run --all
```
"""


def test_matching_halves_have_no_differences():
    assert compare(NOTE) == []


@pytest.mark.parametrize(
    ("before", "after", "reported"),
    [
        ("| 1,000 | −0.25 |\n\n```sh\nrun --all\n```\n\n---", "| 1,000 | 0.25 |\n\n```sh\nrun --all\n```\n\n---", "numbers"),
        ("1.1 million", "1.2 million", "numbers"),
        ("In December", "In November", "numbers"),
        ("at `a1b2c3d4`", "at `a1b2c3d5`", "inline code"),
        ("README.md#quick-start", "OTHER.md", "links"),
        ("# Release\n", "## Release\n", "headings"),
        ("- Read the", "Read the", "list items"),
        ("```sh\nrun --all\n```\n\n---", "```sh\nrun --some\n```\n\n---", "code blocks"),
        ("| 1,000 | −0.25 |\n\n```sh\nrun --all\n```\n\n---", "\n```sh\nrun --all\n```\n\n---", "table rows"),
        ("Read the", "阅读 the", "Chinese text in the English half"),
    ],
)
def test_each_kind_of_mismatch_is_reported(before: str, after: str, reported: str):
    assert NOTE.count(before) == 1
    assert any(reported in problem for problem in compare(NOTE.replace(before, after)))


def test_translated_command_placeholders_are_accepted():
    note = NOTE.replace("on 2 hosts", "on 2 hosts with `models [model]`")
    assert compare(note) != []
    assert compare(note.replace("2 台主机", "2 台主机用 `models [模型]` ")) == []


def test_note_without_language_switch_is_reported(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    path = tmp_path / "note.md"
    path.write_text("# Release\n", encoding="utf-8")
    assert main([str(path)]) == 1
    assert "start the note with" in capsys.readouterr().out


def test_matching_file_passes_from_the_command_line(tmp_path: Path):
    path = tmp_path / "note.md"
    path.write_text(NOTE, encoding="utf-8")
    assert main([str(path)]) == 0
