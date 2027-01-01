"""Sign-off for high-priority findings follows their anchored history, including recurrences."""
from __future__ import annotations

import ast
import hashlib
from datetime import UTC, date, datetime
import os
from pathlib import Path
import re
import stat


def _field(event, name):
    prefix = name + ":"
    values = [entry[len(prefix):].strip() for entry in event["links"] if entry.startswith(prefix)]
    return values[0] if len(values) == 1 else ""


def _bind(entry, tables):
    if isinstance(entry, (ast.Assign, ast.AnnAssign)) and entry.value is not None:
        for target in entry.targets if isinstance(entry, ast.Assign) else [entry.target]:
            if isinstance(target, ast.Name):
                tables[target.id] = tables.get(getattr(entry.value, "id", None), entry.value)


def _iteration_values(expression, tables):
    domain = tables.get(getattr(expression, "id", None), expression)
    if isinstance(domain, (ast.List, ast.Tuple, ast.Set)):
        items = domain.elts
    elif isinstance(domain, ast.Dict) and None not in domain.keys:
        items = domain.keys
    else:
        items = [domain]
    return tuple(_input_value(item, tables) for item in items)


def _checks_in(block, tables, loops=()):
    for node in block:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.If) and isinstance(node.test, ast.Constant):
            yield from _checks_in(node.body if node.test.value else node.orelse, tables, loops)
            continue
        if isinstance(node, (ast.For, ast.AsyncFor)):
            yield from _checks_in([node.iter], tables, loops)
            values = _iteration_values(node.iter, tables)
            if values:
                yield from _checks_in(node.body, tables.copy(), (*loops, values))
            yield from _checks_in(node.orelse, tables.copy(), loops)
            continue
        yield node, loops, tables
        yield from _checks_in(ast.iter_child_nodes(node), tables.copy() if isinstance(node, ast.stmt) else tables, loops)
        _bind(node, tables)
        if isinstance(node, (ast.Return, ast.Raise, ast.Break, ast.Continue)):
            break


def _asserts_result(test):
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.Is)):
        if isinstance(test.left, ast.Name) and isinstance(test.comparators[0], ast.Name):
            if test.left.id == test.comparators[0].id:
                return False
    return any(isinstance(part, ast.Name) for part in ast.walk(test))


def _input_value(case, tables):
    pending = [case]
    constants = {}
    while pending:
        for part in ast.walk(pending.pop()):
            if isinstance(part, ast.Name) and part.id in tables and part.id not in constants:
                value = tables[part.id]
                constants[part.id] = ast.unparse(value)
                pending.append(value)
    return ast.unparse(case), sorted(constants.items())


def _parameter_inputs(tables, test, markers):
    keys = set()
    for declaration in [*test.decorator_list, *(node for item in markers for node in ast.walk(item))]:
        if not isinstance(declaration, ast.Call) or getattr(declaration.func, "attr", None) != "parametrize":
            continue
        args = dict(zip(("argnames", "argvalues", "indirect"), declaration.args))
        args.update({arg.arg: arg.value for arg in declaration.keywords})
        if not {"argnames", "argvalues"} <= args.keys():
            return None
        names, rows = (tables.get(getattr(args[k], "id", None), args[k]) for k in ("argnames", "argvalues"))
        cases = rows.elts if isinstance(rows, (ast.List, ast.Tuple)) else [rows]
        if not cases or any(isinstance(x, ast.Attribute) and x.attr in {"skip", "skipif", "xfail"}
                            for x in ast.walk(rows)):
            return None
        columns = (ast.unparse(names), ast.unparse(args["indirect"]) if "indirect" in args else "False")
        for case in cases:
            identity = (*columns, _input_value(case, tables))
            keys.add("input:" + hashlib.sha256(repr(identity).encode()).hexdigest())
    return keys


def _loop_cases(loops, test):
    return (repr(("loop", level, test, item)) for level, values in enumerate(loops) for item in values)


def _checked_outputs(functions, name, module_values):
    pending = {name}
    observed = {}
    iterations = set()
    while pending:
        function = functions.pop(pending.pop(), None)
        if function is None:
            continue
        for node, loops, tables in _checks_in(function.body, module_values.copy()):
            if isinstance(node, ast.Assert) and _asserts_result(node.test):
                kind = "comparison" if isinstance(node.test, ast.Compare) else "predicate"
                expressions = [node.test]
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                    node.func.attr == "raises" or node.func.attr.startswith("assert_")):
                kind = "exception" if node.func.attr == "raises" else "comparison"
                expressions = [*node.args, *node.keywords]
            else:
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in functions:
                    pending.add(node.func.id)
                    iterations.update(_loop_cases(loops, ast.dump(node)))
                continue
            details = []
            constants = []
            for expression in expressions:
                for part in ast.walk(expression):
                    if isinstance(part, ast.Name) and isinstance(tables.get(part.id), ast.Constant):
                        constants.append(("bound", repr(tables[part.id].value)))
                    elif isinstance(part, ast.Constant):
                        details.append(("literal", repr(part.value)))
                    elif isinstance(part, ast.Attribute):
                        details.append(("attribute", part.attr))
                    elif isinstance(part, ast.keyword):
                        details.append(("keyword", part.arg))
                    elif isinstance(part, (ast.cmpop, ast.operator, ast.unaryop, ast.boolop)):
                        details.append(("operator", type(part).__name__))
            stmt = ast.dump(node.test if isinstance(node, ast.Assert) else node)
            observed.setdefault((kind,), set()).add(stmt)
            if details:
                observed.setdefault((kind, *details), set()).add(stmt)
            if constants:
                observed.setdefault((kind, *details, *constants), set()).add(stmt)
            if isinstance(node, ast.Call):
                observed.setdefault((kind, node.func.attr, *details), set()).add(stmt)
                if node.func.attr.endswith(("_allclose", "_equal")):
                    observed.setdefault((kind, ("operator", "Eq")), set()).add(stmt)
            iterations.update(_loop_cases(loops, stmt))
    if not observed:
        return set()
    iterations.update(repr((key, i)) for key, expressions in observed.items() for i in range(len(expressions)))
    return {"check:" + hashlib.sha256(entry.encode()).hexdigest() for entry in iterations}


def input_matrix(inputs):
    return "input-matrix:" + hashlib.sha256("".join(sorted(inputs)).encode()).hexdigest()


def _regression_inputs(root: Path, node: str) -> set[str] | None:
    match = re.fullmatch(r"tests/(test_\w+\.py)::(test_\w+)", node)
    if not match:
        return None
    filename, name = match.groups()
    try:
        directory = os.open(root / "tests", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None
            tree = ast.parse(stream.read())
    except (OSError, SyntaxError, ValueError, RecursionError):
        return None
    functions = [item for item in tree.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and item.name == name]
    if len(functions) != 1:
        return None
    test = functions[0]
    markers = [item for item in tree.body if isinstance(item, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in item.targets)]
    if any(isinstance(x, ast.Attribute) and x.attr in {"skip", "skipif", "xfail"}
           for item in [test, *markers] for x in ast.walk(item)):
        return None
    local = {f.name: f for f in tree.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
    tables = {}
    for entry in tree.body:
        if entry is test:
            break
        _bind(entry, tables)
    checks = _checked_outputs(local, name, tables)
    cases = _parameter_inputs(tables, test, markers)
    return cases | checks if checks and cases is not None else None


def _regression_exists(root: Path, node: str) -> bool:
    return _regression_inputs(root, node) is not None


def reviewed_inputs(root, review):
    if review["type"] != "REVIEW" or review["resolution"] != "resolved" or not _field(review, "source"):
        return set()
    cases = _regression_inputs(root, _field(review, "regression"))
    return {"regression-unavailable"} if cases is None else cases


def _review_gap(root, failure, review, statistical, earlier, inputs):
    if (not review or review["resolution"] != "resolved" or review["cause_status"] != "known"
            or review["evidence"]["kind"] != "test"
            or "0"*64 in (review["evidence"]["sha256"], failure["evidence"]["sha256"])
            or _field(review, "source") != failure["event_id"]
            or review["timestamp"] < failure["timestamp"]
            or not failure["timestamp"] <= review["evidence"]["observed_at"] <= review["timestamp"]
            or review["evidence"]["sha256"] in earlier | {failure["evidence"]["sha256"]}):
        return "link a resolved REVIEW of this occurrence to its cause and new passing evidence"
    current = _regression_inputs(root, _field(review, "regression"))
    if current is None or "regression-unavailable" in review["links"]:
        return "restore the runnable regression test and link its current pytest node in the REVIEW"
    if any(key.startswith("check:") and key not in current for key in inputs):
        return "restore the reviewed regression fields and comparisons, including the checks in local helpers"
    if not inputs <= current | {input_matrix(current)}:
        return "restore the reviewed regression inputs, including each parameter combination"
    if statistical:
        references = {_field(review, name) for name in ("r", "stata")}
        used = {event["evidence"]["sha256"] for event in (failure, review)}
        if (len(references) != 2 or "0"*64 in references or used.intersection(references)
                or not all(re.fullmatch("[0-9a-f]{64}", digest) for digest in references)):
            return "record distinct R and Stata verification digests in the REVIEW"
    return ""


def _assignment(event, field, since):
    value = _field(event, field)
    if field == "owner":
        return "" if value.lower() in {"unassigned", "unknown", "tbd", "none"} else value
    if field == "backlog":
        return value if re.fullmatch(r"[A-Z][A-Z0-9-]+", value) else ""
    try:
        return value if value >= since and date.fromisoformat(value).isoformat() == value else ""
    except ValueError:
        return ""


def incident_gaps(root: Path, events) -> list[str]:
    findings, reviews, triage, history = {}, {}, {}, {}
    statistical = set()
    inputs = {}
    for event in events:
        key = event["incident_id"]
        if event["type"] in {"FAILURE", "ERROR", "GAP"}:
            tags = set(event.get("tags", ()))
            if key in history or tags.intersection({"p0", "p1", "statistical-integrity", "priority-review"}):
                if "statistical-integrity" in tags:
                    statistical.add(key)
                findings[key, event["event_id"]] = event
                history.setdefault(key, set()).add(event["evidence"]["sha256"])
        elif event["type"] == "REVIEW" and key in history:
            target = (key, _field(event, "triage"))
            if target in findings and event["resolution"] == "open":
                original = findings[target]
                if original["timestamp"] <= event["evidence"]["observed_at"] <= event["timestamp"]:
                    triage.setdefault(target, []).append(event)
                    history[key].add(event["evidence"]["sha256"])
                continue
            source = (key, _field(event, "source"))
            if source in findings:
                if source in reviews:
                    prior = reviews[source]
                    identifiers = {"event_id", "event_sha256", "prev_event_sha256"}
                    if all(prior.get(k) == event.get(k) for k in (prior.keys() | event.keys()) - identifiers):
                        continue
                    history[key].add(prior["evidence"]["sha256"])
                reviews[source] = event
                if event["resolution"] == "resolved":
                    inputs.setdefault(source, set()).update(
                        x for x in event["links"] if x.startswith(("input:", "input-matrix:", "check:"))
                    )

    gaps = []
    for target, failure in findings.items():
        key, source = target
        review = reviews.get(target)
        since = failure["timestamp"][:10]
        records = [failure, *triage.get(target, [])]
        owner, due, backlog = (next((value for record in records if (value := _assignment(record, field, since))), "")
                               for field in ("owner", "due", "backlog"))
        deadline = date.fromisoformat(due) if due else None
        if failure["evidence"]["sha256"] == "0"*64:
            for extra in records[1:]:
                if extra["evidence"]["kind"] == "test" and extra["evidence"]["sha256"] != "0"*64:
                    failure = dict(failure, evidence=extra["evidence"], timestamp=extra["timestamp"])
                    break
        if not (owner and backlog and deadline):
            reason = "record a named owner, backlog ID and valid due date on the finding"
        else:
            reason = _review_gap(root, failure, review, key in statistical, history[key], inputs.get(target, set()))
            if review:
                history[key].add(review["evidence"]["sha256"])
        if reason:
            urgency = "overdue, escalate" if deadline and deadline < datetime.now(UTC).date() else "open"
            gaps.append(f"incident {key} source {source} ({backlog}, {owner}, due {due}, {urgency}): {reason}")
    return gaps
