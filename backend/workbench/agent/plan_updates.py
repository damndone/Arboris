"""Apply one proposed plan revision inside the plan store and explain its outcome."""
from __future__ import annotations

from dataclasses import replace
from functools import cached_property

from . import plan_binding, plans
from ..contracts.workflow.contracts import WORKFLOW_OPERATION_ID
from .bounds import head, listed
from .completion_targets import bind_target_columns, contract_targets, plan_target_roles, without_targets
from .plan_followup import adopt_finished_steps, follow_up_requirements
from .plan_recorded_work import count_recorded_work
from .tools import tool_note


_ENDED_WITHOUT_RESULT = {"skipped", "failed"}


def _name_workflow_steps(steps, previous_steps):
    """A step still to run names the work inside a workflow: only that work is approved, permitted and given a receipt."""
    recorded = {step.step_id for step in previous_steps
                if step.completed_operation_ids or step.status in _ENDED_WITHOUT_RESULT}
    named = []
    for step in steps:
        inside = tuple(operation for operation in step.operation_ids if operation != WORKFLOW_OPERATION_ID)
        if step.status not in _ENDED_WITHOUT_RESULT and step.step_id not in recorded and inside != step.operation_ids:
            if not inside:
                raise plans.PlanError(
                    f"step {step.step_id}: {WORKFLOW_OPERATION_ID} wraps a workflow. Fill operation_ids with the "
                    "actual workflow step operation IDs from changes.steps. To bind exact parameters, "
                    "use the operation_ids returned by run_operation with prepare_only. "
                    "Project rules apply to each step."
                )
            step = replace(step, operation_ids=inside)
        named.append(step)
    return tuple(named)


def _registered_sources(root, run_id):
    """The datasets of the run that was named, or what that name is when it is not a run."""
    from ..data_operations.casts import dataset_node_artifact_id
    from ..graph_model import NodeKind
    from ..graph_store import GraphStore
    from .context_tools_support.node_tools import recorded_as_node_hash

    try:
        nodes = GraphStore(root / "runs").read(run_id).nodes.values()
    except (OSError, ValueError, KeyError):
        nodes = ()
    artifacts = list(dict.fromkeys(found for node in nodes if node.kind == NodeKind.DATASET_STAGE
                                   and (found := dataset_node_artifact_id(root, run_id, node.id))))
    if artifacts:
        return f". Run {run_id} registers: {listed(artifacts, 8)}."
    return "." + recorded_as_node_hash(root / "runs", str(run_id))


def _bind_source(root, review, completion):
    given = completion["source"]
    receipt = review.source_receipt(given)
    if receipt is None:
        from ..data_operations.casts import dataset_node_artifact_id
        resolved = dataset_node_artifact_id(root, given["run_id"], given["artifact_id"])
        receipt = review.source_receipt({"run_id": given["run_id"], "artifact_id": resolved}) if resolved else None
        if receipt is not None:
            tool_note(f"completion.source named the dataset node {given['artifact_id']}; it is bound "
                      f"to that node's registered dataset artifact_id {resolved}.")
    if receipt is None:
        raise plans.PlanError(
            f"completion source {given['run_id']}/{given['artifact_id']} is not a registered dataset; "
            "name the cleaned dataset (for example artifact_id cleaned_dataset) of a run in this chain"
            + _registered_sources(root, given["run_id"]))
    if given.get("sha256") not in (None, receipt["sha256"]):
        wrong = sum(a != b for a, b in zip(str(given["sha256"]), receipt["sha256"]))
        tool_note(f"completion.source.sha256 is bound from the registered dataset; the value given "
                  f"differed in {wrong} of 64 characters and was not used.")
    return _bind_target_columns(root, {**completion, "source": receipt})


def _source_columns(root, source):
    """The registered dataset's column names, read without its rows; empty when they cannot be read that way."""
    from ..data_operations.frames import read_column_names
    from ..graph_model import NodeKind
    from ..graph_store import GraphStore
    from ..services.research_history import registered_workflow_source

    try:
        for node in GraphStore(root / "runs").read(source["run_id"]).nodes.values():
            if node.kind == NodeKind.DATASET_STAGE:
                found = registered_workflow_source(root, {"run_id": source["run_id"], "node_ref": node.id})
                if found.artifact_id == source["artifact_id"]:
                    return read_column_names(found.path) or []
    except (OSError, ValueError, KeyError):
        pass
    return []


def _bind_target_columns(root, completion):
    """A described outcome or treatment is bound to the one dataset column it names; results name columns."""
    if not contract_targets(completion):
        return completion
    bound, changed = bind_target_columns(completion, _source_columns(root, completion["source"]))
    for text, column in changed.items():
        tool_note(f"completion target named {text!r}; it is bound to the dataset column {column}.")
    return bound


def _as_run(completion, *, previous=None):
    """The contract with each definition in the form its step is run and recorded in, without an empty list of
    named results: it asks for nothing."""
    from ..research_contracts import same_request
    from .operations import requirement_operations
    from .plan_criteria import valid_requirements

    requirements = completion.get("requirements") or []
    if not requirements or not valid_requirements(requirements):
        return completion
    operations = requirement_operations([item["operation"] for item in requirements])
    frozen = {item["id"]: item["operation"] for item in (previous or {}).get("requirements") or ()}
    bound = []
    for item, operation in zip(requirements, operations, strict=True):
        saved = frozen.get(item["id"])
        if saved is not None and same_request(saved, item["operation"]):
            operation = saved
        bound.append({**{key: value for key, value in item.items() if key != "delivers" or value}, "operation": operation})
    return {**completion, "requirements": bound}


def _basis(previous, completion, requirements):
    basis = previous
    if (previous is not None and previous.completion is not None and completion is not None
            and previous.completion.get('scope') == 'question'
            and completion.get('scope', 'analysis') == 'analysis'
            and requirements['status'] == 'verified' and requirements['scope'] == 'analysis'
            and {k: v for k, v in previous.completion.items() if k not in {'scope', 'playbooks'}}
                == {k: v for k, v in completion.items() if k not in {'scope', 'playbooks'}}):
        basis = replace(previous, completion=completion, completion_evidence=None,
                        status='needs_approval' if previous.approved_version is not None else 'draft')
    return basis


class PlanUpdate:
    def __init__(self, owner, session_id, arguments):
        self.owner, self.session_id, self.arguments = owner, session_id, arguments
        self.preflight, self.denied_steps, self.missing_roles = None, [], None
        self.follow_up = None

    @cached_property
    def root(self):
        return getattr(self.owner.context_provider, "project_root", self.owner.repository.root.parent)

    @cached_property
    def review(self):
        from .completion import CompletionReview

        return CompletionReview(self.root)

    def save(self):
        arguments = self.arguments
        completion = arguments.get("completion")
        root = self.root
        if completion is not None or "completion_evidence" in arguments:
            from .completion import single_report

            if "completion_evidence" in arguments:
                arguments = {**arguments, "completion_evidence": single_report(arguments["completion_evidence"])}
            if completion is not None:
                arguments = {**arguments, "completion": _bind_source(root, self.review, completion)}
                self._require_selected_run(arguments["completion"]["source"])
            self.arguments = arguments
        self.known = self.owner.known_plan_operations()
        return self.owner.plan_store.update(self.session_id, self.revise)

    def _require_selected_run(self, source):
        """A plan reads the run selected now, one the person named, or the source it already has."""
        current = self.owner.plan_store.current(self.session_id)
        if current is None or (current.completion or {}).get("source") != source:
            self.owner._check_project_target(self.session_id, source["run_id"])

    def _steps(self, previous, effective_completion, *, bind=True):
        arguments, session_id = self.arguments, self.session_id
        if "steps" not in arguments:
            return previous.steps
        previous_steps = previous.steps if previous else ()
        steps = _name_workflow_steps(
            plans.parse_steps(arguments["steps"], self.known, previous_steps=previous_steps), previous_steps)
        existing_ids = {s.step_id for s in previous_steps}
        explicit = {s["step_id"].strip() for s in arguments["steps"] if "proposal_ref" in s}
        if explicit - existing_ids and (previous is None or previous.status == "draft"):
            steps = plan_binding.prepared_draft_steps(self.owner.repository, session_id, steps, existing_ids)
        if bind and any(s.step_id not in existing_ids and s.step_id not in explicit for s in steps):
            steps = plan_binding.bind_steps(steps, plan_binding.prepared_on_branch(self.owner.repository, session_id, previous),
                source=(effective_completion or {}).get("source"), excluded=explicit, existing_ids=existing_ids)
        return steps

    def _targets(self, completion, previous, requirements):
        from .task_requirements import enforce

        if completion is None or requirements['status'] != 'verified':
            return completion
        named = contract_targets(completion)
        previous_targets = contract_targets(previous.completion) if previous else []
        unrequested = [t for t in named if t['estimand'] not in requirements['estimands'] and t not in previous_targets]
        if unrequested:
            completion = without_targets(completion, unrequested)
            tool_note("completion target " + ", ".join(dict.fromkeys(t['estimand'] for t in unrequested))
                      + " was not requested by the person and is not part of this plan. State in your answer "
                      "which quantity the method identifies under which assumptions.")
            named = contract_targets(completion)
        requested = enforce({'scope': completion.get('scope', 'analysis'),
            **({'targets': named} if len(named) > 1 else {'target': named[0]} if named else {}),
            'status': 'requirements_met', 'missing': []}, requirements, source=completion['source'])
        if previous is None and requested['missing'] == ['target:requested_estimand_unbound']:
            self.missing_roles = plan_target_roles(requirements['estimands'], requirements.get('target_bindings', []))
            raise plans.PlanError("target:requested_estimand_unbound. Bind every requested target.")
        if requested['missing']:
            raise plans.PlanError('Completion contract conflicts with the user request: '
                + ', '.join(requested['missing']) + '. Keep the server-bound task requirements; only a human plan revision can narrow them.')
        return completion

    def revise(self, previous):
        arguments = self.arguments
        completion = arguments.get("completion")
        if completion is not None:
            completion = _as_run(completion, previous=previous.completion if previous else None)
            arguments = {**arguments, "completion": completion}
        finished = None
        asked = previous and follow_up_requirements(self.owner.repository, self.session_id, self.owner.plan_store, previous, arguments)
        if asked:
            finished, previous = previous, None
        if previous is None:
            missing = [key for key in ("question", "steps") if not arguments.get(key)]
            if missing:
                raise plans.PlanError(f"Missing {', '.join(missing)}. Resend the whole plan including all steps.")
        effective = completion if completion is not None else previous.completion if previous else None
        steps = self._steps(previous, effective, bind=finished is None)
        evidence = arguments.get("completion_evidence")
        if finished is not None and evidence is not None:
            tool_note("completion_evidence was not used: a follow-up plan takes over only the finished steps that the "
                      "Workbench verified itself.")
            evidence = None
        elif "completion_evidence" in arguments:
            self.review.validate_evidence(effective, evidence)
        if finished is None and (previous is None or previous.approved_version is None):
            steps = count_recorded_work(self.root, self.session_id, steps, evidence, (effective or {}).get("source"))
        requirements = asked or self.owner._bind_task_requirements(self.session_id, previous)
        completion = self._targets(completion, previous, requirements)
        question = (str(arguments["question"]).strip()[:1000] if "question" in arguments
                    else previous.question if previous is not None else "")
        if "criteria" in arguments:
            criteria, criteria_dropped = head((str(c)[:300] for c in arguments.get("criteria") or ()), 12)
            if criteria_dropped:
                tool_note(f"A plan keeps at most 12 criteria; the last {criteria_dropped} were not kept.")
        else:
            criteria = list(previous.criteria) if previous is not None else []
        basis = _basis(previous, completion, requirements)
        allowed_classes = arguments.get("allowed_classes")
        if self.owner.execution_mode == "auto" and (previous is None or previous.status == "draft"):
            allowed_classes = self.owner._auto_draft_classes(steps)
        plan = plans.merge(
            basis,
            question=question,
            criteria=criteria,
            steps=steps,
            budget={k: int(v) for k, v in (arguments.get("budget") or {}).items()
                    if k in {"steps", "wall_s", "inferential"} and str(v).isdigit()},
            allowed_classes=allowed_classes,
            completion=completion,
            completion_evidence=evidence,
        )
        plan = replace(plan, task_requirements=requirements)
        if finished is not None:
            plan, self.follow_up = adopt_finished_steps(self.root, self.session_id, finished, plan, self.review)
        if not plan.question:
            raise plans.PlanError("question is required. Resend the whole plan including all steps.")
        self._preflight(plan)
        return plans.track_question_change(getattr(self.owner.context_provider, "project_root", None),
                                           self.session_id, previous, plan)

    def _preflight(self, plan):
        from .plan_preflight import PROJECT_OPERATION_DENIED, check_plan

        session_id = self.session_id
        has_bound_steps = any(step.proposal_ref is not None for step in plan.steps)
        ask_rules = self.owner.permission_rules if self.owner.execution_mode == "ask" else None
        if self.owner.execution_mode == "auto" or has_bound_steps or (ask_rules and ask_rules.deny):
            report = check_plan(self.owner.data_operation_project_root or self.owner.repository.root.parent,
                                self.owner.repository, session_id, plan, registry=self.owner.operation_registry,
                                rules=ask_rules if not has_bound_steps else None)
            checks = [(step["step_id"], check) for step in report["steps"] for check in step["checks"]
                      if check["status"] == "blocked"]
            self.denied_steps = [{"step_id": step_id, "code": check["code"], "operation_id": check["operation_id"],
                             "message": check["message"]} for step_id, check in checks
                            if check["code"] == PROJECT_OPERATION_DENIED]
            if self.owner.execution_mode == "auto":
                if self.denied_steps:
                    operations = ", ".join(dict.fromkeys(item["operation_id"] for item in self.denied_steps))
                    raise plans.PlanError(
                        f"The current project rules deny the planned operations: {operations}. "
                        "Revise the plan around an allowed method only if it answers the question."
                    )
            if self.denied_steps or has_bound_steps:
                other_blockers = [{"step_id": step_id, "message": check["message"]}
                                  for step_id, check in checks if check["code"] != PROJECT_OPERATION_DENIED]
                shown_blockers, blockers_omitted = head(other_blockers, 5)
                self.preflight = {"status": report["status"], "blockers": self.denied_steps + shown_blockers,
                             **({"blockers_omitted": blockers_omitted} if blockers_omitted else {})}

    def rejection(self, exc, context):
        from .plan_criteria import RequirementSpecError

        denied_steps, missing_roles = self.denied_steps, self.missing_roles
        if isinstance(exc, plans.SavedStepsError):
            return {"saved": False, "error": str(exc), "keep_steps": exc.keep_steps,
                    "guidance": "Nothing was saved. keep_steps holds the saved steps the error names; send "
                                "them in steps exactly as given and add new work as new steps with new step_ids."}
        if denied_steps:
            return {"saved": False, "error": str(exc), "preflight": {"status": "blocked", "blockers": denied_steps},
                    "guidance": "Revise the denied steps. Approval cannot override project policy."}
        if missing_roles:
            return {"saved": False, "error": str(exc), "update_plan": missing_roles,
                    "guidance": "Resubmit the full plan with these bindings. Keep the requested scope, "
                                "sample and method unchanged. Ask the user if a role is ambiguous."}
        if isinstance(exc.__cause__, RequirementSpecError):
            from .contract_help import help_for

            allowed = context.metadata.get("allowed_operations", ("model.rerun",))
            rerun = ("v1" in self.owner.operation_registry.versions("model.rerun")
                     and "model.rerun" in (allowed or ())
                     and not self.owner._operation_policy_denial({"operation_id": "model.rerun", "changes": {}}))
            return {"saved": False, "error": str(exc), "error_code": "PLAN_REQUIREMENT_INVALID",
                    "path": exc.__cause__.path,
                    "guidance": "Correct the indicated specification. Preserve the requested method, "
                                "sample and inference. If unavailable, report the limitation."
                                + help_for(str(exc), allow_rerun=rerun)}
        return {"saved": False, "error": str(exc),
                "guidance": "The rejected change was not applied. Follow the error; if it requires a "
                            "human revision, pause for takeover rather than retrying the same change."}

    def result(self, plan, chain_id, context, agent):
        from .toolsets import plan_tool_view

        preflight, denied_steps = self.preflight, self.denied_steps
        needs_person = (self.owner.execution_mode == "auto" and plans.awaits_approval(plan)
                        and (preflight is None or preflight["status"] != "blocked"))
        reopened = plan.status == "needs_approval" and plan.approved_version is not None
        recovery = None
        if ({item["operation_id"] for item in denied_steps} == {"model.genesis"}
                and not plan.completion and not any(step.proposal_ref for step in plan.steps)):
            recovery = self.owner._ask_plan_refit_recovery(chain_id, context.metadata)
        method_guidance = None
        actions = {}
        if self.owner.execution_mode == "ask" and plan.status in {"draft", "needs_approval"}:
            from .completion_probability import draft_method_guidance
            from ..research_actions import plan_actions
            method_guidance = draft_method_guidance(plan, self.known)
            if context.metadata.get("discovery") and not preflight and not method_guidance:
                actions = plan_actions(plan, context, agent.tool_runtime)
        return {
            "saved": True,
            **actions,
            **({"method_guidance": method_guidance} if method_guidance else {}),
            **({"recovery": recovery} if recovery else {}),
            **({"preflight": preflight} if preflight is not None else {}),
            "plan": plan_tool_view(plan.to_dict()),
            **({"follow_up": self.follow_up} if self.follow_up else {}),
            "update_hint": ("Update plan.steps. plan.step_state is read-only. For new proposals omit plan_step_id. "
                            "Send it alone only for a step already bound to a prepared proposal."),
            **({"approval_reopened": (
                "The approved plan's question, criteria, budget or allowed kinds changed, so it needs the "
                "person's approval again, and the change is recorded. Question and criteria are fixed "
                "once approved: to record progress, send update_plan without them.")} if reopened else {}),
            **({"requires_confirmation": True, "awaiting": "plan_approval"} if needs_person else {}),
            "guidance": (
                "Revise the listed steps before proposing them. Project policy denies these operations; "
                "person approval cannot override the denial. Choose an allowed method only if it answers the question."
                if denied_steps else
                "The plan contains a blocked parameter or source check. Correct the exact proposal and "
                "update its binding before requesting plan approval."
                if preflight and preflight["status"] == "blocked" else
                "The plan is shown to the person, who approves it before anything in it runs. End your turn "
                "with a short summary of the plan; you will be resumed after the approval."
                if needs_person else
                "The plan is shown to the person. Carry it out step by step; update it (statuses, new steps) "
                "as results come in."
            ),
        }


async def update_analysis_plan(owner, session_id, chain_id, agent, arguments, context):
    from .completion import CompletionEvidenceError

    if context.session_id != session_id:
        raise ValueError("tool session is outside the registered chain scope")
    update = PlanUpdate(owner, session_id, arguments)
    try:
        plan = update.save()
    except CompletionEvidenceError as exc:
        return {'saved': False, 'error': str(exc), 'error_code': exc.code,
                'evidence_corrections': exc.corrections,
                'guidance': 'The rejected bindings were not saved. Copy each replacement_ref, or a completion_refs '
                            'pair from inspect_completed_operations; keep existing results and recheck completion '
                            'after correcting the plan.'}
    except plans.PlanError as exc:
        return update.rejection(exc, context)
    return update.result(plan, chain_id, context, agent)
