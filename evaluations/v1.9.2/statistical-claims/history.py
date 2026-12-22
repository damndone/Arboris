"""Freeze native bytes by digest. Rebuild only the pre-answer context, never modify a tape."""
import gzip
import hashlib
import json
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
PLAN = json.loads((HERE / "protocol.json").read_bytes())
OUT = Path("local/test-evidence/statistical-claims/claims-v1")
ROOT = Path("local/agent-eval")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    if path.exists():
        return json.loads(path.read_bytes())
    with gzip.open(str(path) + ".gz") as stream:
        return json.load(stream)


def save(path, data):
    raw = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1, allow_nan=False).encode() + b"\n"
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError(f"Evidence changed: {path}. Use a new run name.")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(raw)


def tasks(folder):
    return sorted((p.parent for p in folder.glob("tasks/*/grade.json")),
                  key=lambda d: load(d / "setup.json")["index"])[:16]


def freeze():
    from workbench.services.operation_catalog import operation_guide
    from workbench.statistical_exploration_spec import ExplorationSpec

    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if head != PLAN["base"] or subprocess.call(["git", "diff", "--quiet", "HEAD", "--", "backend", "native"]):
        raise ValueError("Freeze the clean baseline first")
    manifest = {"head": head, "plan": digest(HERE / "protocol.json"), "files": {}, "arms": {},
                "operations": sorted(x["id"] for x in operation_guide()), "explore": sorted(ExplorationSpec.OPERATIONS)}
    for arm in PLAN["rounds"]:
        folder = ROOT / arm
        meta = load(folder / "meta.json")
        files = [folder / "meta.json", folder / "budget.json"]
        rows = []
        for d in tasks(folder):
            record = load(d / "record.json")
            h = record["conversation"]
            warnings = [p["payload"]["numeric_check"] for p in h["entries"] if "numeric_check" in p["payload"]]
            values = [list(dict.fromkeys(v["text"] for v in w.get("unverified", []))) for w in warnings]
            rows.append(dict(task=record["task_id"], correct=load(d / "grade.json")["correct"], values=values,
                             visible=sum("⚠" in t["reply"] for t in h["turns"] if t.get("reply")),
                             withdrawn=sum("withdrawn" in str(e["payload"].get("message_type")) for e in h["entries"])))
            files.extend(p for p in d.iterdir() if p.is_file())
            files.extend((d / "project" / "workbench").rglob("*.jsonl"))
        manifest["files"].update({str(p): digest(p) for p in files if p.is_file()})
        manifest["arms"][arm] = dict(rows=rows, model=meta["registration"]["model"], pins=meta["pins"],
                                      sha=meta["registration"]["git_head"], seed=meta.get("seed"),
                                      reasoning=meta["reasoning"])
        print(arm, len(rows), sum(r["correct"] for r in rows), sum(bool(r["visible"]) for r in rows),
              sum(len(v) for r in rows for v in r["values"]))
    save(OUT / "freeze.json", manifest)
    print(len(manifest["files"]), digest(OUT / "freeze.json"))


def verify():
    data = load(OUT / "freeze.json")
    if digest(HERE / "protocol.json") != data["plan"] or any(
            digest(Path(p)) != value for p, value in data["files"].items()):
        raise ValueError("Changed protocol or historical bytes")


def context_before(d):
    from workbench.agent.context import ContextBuilder
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.prefetch_design import correction_evidence
    from workbench.llm.config import LLMConfig

    record = load(d / "record.json")
    h = record["conversation"]
    entries = h["entries"]
    k = max(i for i, item in enumerate(entries) if item["payload"].get("role") == "assistant")
    project = d / "project"
    messages = ContextBuilder(JsonlSessionRepository(project / "workbench")).build(
        h["session_id"], leaf_entry_id=entries[k-1]["entry_id"]).messages
    model = load(d.parents[1] / "meta.json")["registration"]["model"]
    config = LLMConfig("https://integrate.api.nvidia.com/v1", "offline", model, provider_id="nvidia")
    return h["turns"][-1]["reply"].partition("⚠")[0].rstrip(), correction_evidence(
        messages, project=project, config=config, can_read=True)


if __name__ == "__main__":
    freeze()
