"""Check the two project policies before attributing a replay to its source."""
import argparse
import json
from pathlib import Path

from workbench.agent.permission_config import (
    MISSING_PERMISSIONS_REVISION,
    permission_rules_document,
    read_project_permission_settings,
)
from workbench.canonical import sha256_canonical
from workbench.egress import load_policy, policy_path


def project_policy(project: Path) -> dict:
    if not (project / "project.yaml").is_file():
        raise ValueError(f"missing replay project: {project}")
    rules, revision = read_project_permission_settings(project)
    path = policy_path(project)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("invalid egress policy file")
    egress = load_policy(project)
    return {
        "permissions": {
            "source": "default" if revision == MISSING_PERMISSIONS_REVISION else "project",
            "sha256": sha256_canonical(permission_rules_document(rules)),
        },
        "egress": {
            "source": "default" if egress.source == "default" else "project",
            "sha256": sha256_canonical(egress.to_dict()),
        },
    }


def check_replay_policy(source: Path, replay: Path, *, purpose: str = "same-policy") -> dict:
    original, actual = project_policy(source), project_policy(replay)
    differences = [field for field in original if original[field] != actual[field]]
    if purpose == "same-policy":
        if differences:
            raise ValueError("replay policy mismatch: " + ", ".join(differences))
    elif purpose == "default-demo":
        if any(policy["source"] != "default" for policy in actual.values()):
            raise ValueError("a default demo requires both product defaults")
    else:
        raise ValueError("unknown replay purpose")
    return {"purpose": purpose, "source": original, "replay": actual, "differences": differences,
            "counts_as_same_policy": purpose == "same-policy"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("replay", type=Path)
    parser.add_argument("--purpose", choices=("same-policy", "default-demo"), default="same-policy")
    args = parser.parse_args()
    try:
        result = check_replay_policy(args.source, args.replay, purpose=args.purpose)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, indent=2))
