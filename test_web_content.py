"""web profile content 경로 판별 테스트 (GRAPH-57).

inline content를 파일 경로로 오인해 ENAMETOOLONG으로 죽지 않는지 고정한다.
"""

from __future__ import annotations

from graphs.profiles import web


def test_long_inline_content_is_written_to_brief_md(tmp_path):
    content = "---\nname: inline\n---\n\n" + ("본문 문장입니다. " * 200)
    path = web._content_path(content, tmp_path)
    assert path == tmp_path / "brief.md"
    assert path.read_text(encoding="utf-8") == content


def test_existing_file_path_is_used_as_is(tmp_path):
    source = tmp_path / "content.md"
    source.write_text("## header\nbrand: TEST\n", encoding="utf-8")
    assert web._content_path(str(source), tmp_path) == source


def test_missing_path_falls_back_to_inline_content(tmp_path):
    content = "/no/such/file/that/does/not/exist.md"
    path = web._content_path(content, tmp_path)
    assert path == tmp_path / "brief.md"
    assert path.read_text(encoding="utf-8") == content
