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
