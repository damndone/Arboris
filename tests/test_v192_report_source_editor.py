import io
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from workbench import report_source_editor as editor


def test_evidence_uses_only_unique_snapshot_markers_and_preserves_excerpt():
    facts = [{"id": "f_abc1", "value": 1.25, "field": "estimate", "source": {"result_ref": "model_results:m"}},
             {"id": "f_abc2", "value": 9}]
    text = "Uncited assertion.\nEffect [[v:f_abc1]] [[c:f_abc2]].\nAmbiguous [[v:f_ab]]."
    rows = editor.report_source_evidence(text, facts)
    assert [(row["line"], row["status"]) for row in rows] == [(1, "uncited"), (2, "cited"), (3, "unresolved")]
    assert rows[1]["excerpt"] == text.splitlines()[1]
    assert [(r["pointer"], r["fact"]) for r in rows[1]["references"]] == [("/facts/0/value", facts[0]), ("/facts/1/value", facts[1])]
    assert not rows[2]["references"]


def test_linked_immutable_versions_retry_and_stale_parent(tmp_path):
    def save(source, parent, key, fmt="tex"):
        return editor.save_source_revision(tmp_path, "manual", "mrpt_1", fmt, source, parent, key, "snap")
    first = save("one", None, "one")
    assert save("one", None, "one") == first
    with pytest.raises(editor.ReportSourceError, match="different"):
        save("altered", None, "one")
    def competing(key):
        try:
            return save(key, first["revision_id"], key)
        except editor.ReportSourceError as exc:
            return exc.code
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(competing, ["two", "three"]))
    assert results.count("REPORT_SOURCE_CONFLICT") == 1
    assert save("html", None, "one", "html")["revision_number"] == 1
    versions = editor.list_source_revisions(tmp_path, "manual", "mrpt_1")
    assert len(versions) == 3 and all(x["report_id"] == "mrpt_1" for x in versions)
    assert editor.list_source_revisions(tmp_path, "ai", "mrpt_1") == []


def test_source_from_prepared_tex_bundle():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("report.tex", "source")
    assert editor.initial_report_source(archive.getvalue()) == "source"


def test_tex_refuses_before_compiling_without_local_resource_bundle(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKBENCH_TEX_BUNDLE", str(tmp_path))
    with pytest.raises(editor.ReportSourceError) as failed:
        editor.compile_report_source("Hello", b"unused")
    assert failed.value.code == "REPORT_COMPILER_UNAVAILABLE"


def test_tex_citations_retain_the_same_fact_in_source_and_pdf_links():
    from workbench.report_export import render_report_tex

    fact = {"id": "f_1234567890", "field": "estimate", "value": 1.25, "source": {"result_ref": "model_results:m"}}
    annotated = editor.annotate_value_markers("Effect [[v:f_123456]]; literal [1].", {fact["id"]: fact})
    tex = render_report_tex(annotated, {}, references={fact["id"]: 1},
                            evidence_index={"facts": {"1": fact}, "run_id": "run1", "report_id": "r1"})
    assert r"1.25 \wbcite{f_1234567890}" in tex
    assert r"\hypertarget{wb-fact-1}" in tex and r"\hyperlink" in tex
    bound = [row for row in editor.report_source_evidence(tex, [fact]) if row["status"] == "cited"]
    assert len(bound) == 1 and bound[0]["references"][0]["fact"] == fact


def test_bundle_is_discovered_from_linked_worktree_common_directory(tmp_path):
    from workbench.report_tex_preview import _repository_bundle

    shared = tmp_path / "repo" / ".git"
    worktree = tmp_path / "lane"
    admin = shared / "worktrees" / "lane"
    admin.mkdir(parents=True)
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {admin}\n")
    (admin / "commondir").write_text("../..\n")
    assert _repository_bundle(worktree) == shared.parent / "local/toolchains/tectonic-v33/bundle"


def test_svg_preview_uses_verified_graphic_derivative_and_keeps_original(tmp_path, monkeypatch):
    from workbench import report_tex_preview as preview
    root = tmp_path / "bundle"
    root.mkdir()
    (root / "SHA256SUM").write_text("1" * 64)
    (root / "latex.fmt").write_bytes(b"format")
    monkeypatch.setenv("WORKBENCH_TEX_BUNDLE", str(root))
    monkeypatch.setattr(preview, "_binary", lambda *_: tmp_path / "tectonic")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="1"><path d="M0 0L2 1"/></svg>'
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("figures/plot.svg", svg)
        package.writestr("report.tex", "source")
    calls = []
    def convert(data):
        calls.append(data)
        return b"%PDF-figure"
    def inspect(compiler, args, job, roots, *, label):
        assert (job / "figures/plot.svg").read_bytes() == svg
        assert (job / "figures/plot.svg.pdf").read_bytes() == b"%PDF-figure"
        assert (job / "source.tex").read_bytes() == br"\includegraphics{figures/plot.svg}"
        assert b"DeclareGraphicsRule" in (job / "report.tex").read_bytes()
        (job / "report.pdf").write_bytes(b"%PDF-preview")
    monkeypatch.setattr(preview, "render_registered_svg", convert)
    monkeypatch.setattr(preview, "_run", inspect)
    assert preview.compile_tex(br"\includegraphics{figures/plot.svg}", archive.getvalue()) == b"%PDF-preview"
    assert calls == [svg]

    with zipfile.ZipFile(archive, "a") as package:
        package.writestr("figures/plot.SVG.pdf", b"another registered figure")
    with pytest.raises(editor.ReportSourceError, match="overlap"):
        preview.compile_tex(b"source", archive.getvalue())
    assert calls == [svg]


def test_transformed_svg_reuse_keeps_color_geometry_on_supported_host(tmp_path):
    """Run explicitly on a host that permits Seatbelt; a nested sandbox cannot certify this."""
    import os
    import shutil
    import subprocess
    from PIL import Image
    from pypdf import PdfReader
    from workbench.report_tex_preview import render_registered_svg

    if os.environ.get("WORKBENCH_TEST_APPKIT_RENDERING") != "1":
        pytest.skip("Requires host Seatbelt and a PDF renderer")
    renderer = shutil.which("pdftoppm")
    assert renderer
    # Compare a transformed reusable path with a reference drawn directly in PDF coordinates.
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="120pt" height="60pt" viewBox="0 0 120 60"><defs><path id="shape" transform="scale(0.1)" d="M0 0H200V100H0Z"/></defs><rect width="120" height="60" fill="white"/><g fill="#286d9a"><use xlink:href="#shape" x="10" y="20"/></g></svg>'
    pdf = tmp_path / "figure.pdf"
    pdf.write_bytes(render_registered_svg(svg))
    page = PdfReader(pdf).pages[0]
    assert list(page.mediabox) == [0, 0, 120, 60] and not list(page.images)
    subprocess.run([renderer, "-r", "72", "-singlefile", "-png", str(pdf), str(tmp_path / "drawn")], check=True)
    with Image.open(tmp_path / "drawn.png") as bitmap:
        pixels = bitmap.convert("RGB")
        assert pixels.size == (120, 60)
        blue = [(x, y) for y in range(60) for x in range(120) if pixels.getpixel((x, y)) == (40, 109, 154)]
        assert len(blue) >= 160
        assert min(x for x, _ in blue) in (10, 11) and max(x for x, _ in blue) in (28, 29)
        assert min(y for _, y in blue) in (20, 21) and max(y for _, y in blue) in (28, 29)


def _bound_archive(text):
    import json
    dest = io.BytesIO()
    with zipfile.ZipFile(dest, "w") as z:
        z.writestr("report.tex", "\\begin{document}\n" + text + "\n\\end{document}")
        z.writestr("evidence-index.json", json.dumps({"facts": {"1": {"id": "f_a", "value": 2.36545736}}}))
        z.writestr("figures/original.png", b"frozen image bytes")
    return dest.getvalue()


def test_edited_bound_value_check_and_zip_preserve_authorship():
    archive = _bound_archive(r"Intercept 2.365 \wbcite{f_a}.")
    initial = editor.initial_report_source(archive)
    source = initial.replace("2.365", "9.99")
    changes = editor.edited_tex_value_changes(source, archive)
    assert changes == [{"marker": r"\wbcite{f_a}", "fact_id": "f_a", "original_display": "2.365",
                        "current_display": "9.99", "source_value": 2.36545736, "line": 2}]
    with zipfile.ZipFile(io.BytesIO(editor.edited_tex_bundle(source, archive))) as out:
        assert out.read("report-author.tex") == source.encode()
        assert b"9.99" in out.read("report.tex") and b"2.36545736" in out.read("report.tex")
        assert out.read("figures/original.png") == b"frozen image bytes"
    for edit in ("2.365", "2.37", "2.4", "2", "2.36545736", "2.3655e0"):
        assert editor.edited_tex_value_changes(initial.replace("2.365", edit), archive) == []
    with zipfile.ZipFile(io.BytesIO(editor.edited_tex_bundle(initial, archive))) as out:
        assert out.read("report.tex") == initial.encode() and "report-author.tex" not in out.namelist()


def test_bound_comparison_follows_reordered_passages_without_claiming_other_numbers():
    body = "First estimate 2.365 \\wbcite{f_a}.\n\nAuthor considered 7 alternatives \\wbcite{f_a}.\n\nSummary 2.37 \\wbcite{f_a}."
    archive = _bound_archive(body)
    source = editor.initial_report_source(archive).replace(body,
        "Summary 2.37 \\wbcite{f_a}.\n\nAuthor considered 9 alternatives \\wbcite{f_a}.\n\nFirst estimate\n8.0 \\wbcite{f_a}.")
    changes = editor.edited_tex_value_changes(source, archive)
    assert [(c["original_display"], c["current_display"]) for c in changes] == [("2.365", "8.0")]
    uncertain = _bound_archive(r"Threshold < 2.4 \wbcite{f_a}; model2 \wbcite{f_a} and 30 \wbcite{f_a}.")
    assert editor.edited_tex_value_changes(editor.initial_report_source(uncertain).replace("2.4", "8.0").replace("30", "90"), uncertain) == []
