"""Per-run locations for Workbench state owned by an evaluation worker."""


def worker_state_dirs(root):
    return {
        "WORKBENCH_AGENT_RECOVERY_DIR": str(root / "recovery"),
        "WORKBENCH_EGRESS_AUDIT_DIR": str(root / "egress-audit"),
        "WORKBENCH_DOMAIN_MEMORY_ROOT": str(root / "domain-memory"),
    }
