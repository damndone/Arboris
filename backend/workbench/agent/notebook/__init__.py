"""Compatibility surface for notebook clients and the optional planner."""
from ... import package_exports
from ...notebook import __all__ as notebook_exports


__all__, __getattr__, __dir__ = package_exports(globals(), {
    **{name: "workbench.notebook" for name in notebook_exports},
    "MAX_PLANNED_OPTIONS": ".producer",
    "NOTEBOOK_OPTION_BATCH_STATUS": ".producer",
    "generate_option_batch": ".producer",
    "plan_option_drafts": ".producer",
})
