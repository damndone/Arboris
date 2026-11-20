import importlib.util
import json
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_native_dependencies.py"
spec = importlib.util.spec_from_file_location("check_native_dependencies", SCRIPT)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def _repo(tmp_path: Path, approved: list[str], cargo: str) -> Path:
    (tmp_path / check.APPROVED).parent.mkdir(parents=True)
    (tmp_path / check.APPROVED).write_text(json.dumps({"approved": {name: {} for name in approved}}))
    (tmp_path / "native" / "engine").mkdir(parents=True)
    (tmp_path / "native" / "engine" / "Cargo.toml").write_text(cargo)
    return tmp_path


def test_crate_free_manifest_passes(tmp_path):
    root = _repo(tmp_path, [], '[package]\nname = "engine"\n\n[dependencies]\n')
    assert check.problems(root) == []


def test_unapproved_crate_in_any_section_fails(tmp_path):
    cargo = ('[package]\nname = "engine"\n[dependencies]\nrayon = "1"\n[dev-dependencies]\nproptest = "1"\n'
             '[target.\'cfg(unix)\'.build-dependencies]\ncc = "1"\n')
    found = check.problems(_repo(tmp_path, ["rayon"], cargo))
    assert [line.split("'")[1] for line in found] == ["cc", "proptest"]


def test_repository_has_no_unapproved_crate():
    assert check.problems() == []
