"""Check a named first-stage F claim against the selected IV fit's diagnostic."""
import json
import math
import re


_STAGE = r"(?:first[ -]stage|第?一阶段)"
_F = r"F(?:[ -]?(?:statistic|test)|\s*统计量|\s*值)?"
_CLAIM = re.compile(
    rf"{_STAGE}\s*(?:的\s*)?{_F}\s*(?:[=＝:：≈]|was|is|为|是)\s*\d+(?:\.\d+)?"
    rf"|(?:对应|等价于|equivalent to|corresponds to)[^。；;|\n]{{0,60}}?{_STAGE}\s*{_F}"
    r"|(?:高于|超过|大于|exceeds?|above|greater than|>)\s*(?:常用)?(?:阈值|门槛)?\s*(?:10|104\.7)\b"
    r"[^。；;\n]{0,65}?(?:强工具|工具(?:变量)?(?:较强|很强)|strong instrument|instrument is strong)", re.I)
_NEGATED = re.compile(r"(?:并非|不|不能|并不|无法|not|cannot|does not)\s*$", re.I)


def _object(value):
    if not isinstance(value, str):
        return {}
    try:
        parsed = json.loads(value)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _scope(messages):
    for message in reversed(messages):
        if message.get("role") == "system" and message.get("name") == "workbench_context":
            content = message.get("content")
            packet = _object(content.partition("\n")[2]) if isinstance(content, str) else {}
            target = packet.get("operation_target") or {}
            params = (packet.get("node_summary") or {}).get("params") or {}
            if params.get("model_type") == "iv_2sls":
                return target.get("owner_run_id"), target.get("op_node_id")
            break
    return None


def _first_stage(messages, target):
    for message in reversed(messages):
        name = message.get("name")
        if message.get("role") != "tool" or name not in {"inspect_result_summary", "inspect_project_model_coefficients"}:
            continue
        receipt = _object(message.get("content"))
        output = receipt.get("output")
        if not receipt.get("ok") or not isinstance(output, dict):
            continue
        if name == "inspect_project_model_coefficients":
            summary = next((m for m in output.get("models") or () if isinstance(m, dict)
                            and m.get("run_id") == target[0] and m.get("model_id") == target[1].removeprefix("model:")), {})
        elif (output.get("owner_run_id"), output.get("op_node_id")) == target:
            summary = output.get("result_summary") or {}
        else:
            continue
        diagnostic = summary.get("iv_diagnostics") or {}
        source = diagnostic.get("source") or {}
        if (diagnostic.get("status") == "available" and source.get("run_id") == target[0]
                and source.get("model_id") == target[1].removeprefix("model:")):
            return diagnostic
        for item in summary.get("checks") or ():
            if item.get("check_id") == "iv.first_stage_strength":
                return {"weak_instruments": item.get("evidence")}
    return None


_STAGE_F_CELL = re.compile(rf"{_STAGE}\s*(?:的\s*)?(?:partial\s+)?{_F}", re.I)
_BARE_F_CELL = re.compile(rf"(?:partial\s+)?{_F}", re.I)
_STAGE_TITLE = re.compile(rf"{_STAGE}\s*(?:diagnostics?|results?|regression|statistics?|诊断|结果|回归|统计量)?", re.I)
_TABLE_NUMBER = re.compile(r"[+−-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_BENCHMARK = re.compile(r"threshold|benchmark|cut[ -]?off|critical value|阈值|门槛|基准|临界值", re.I)
_SEPARATOR = re.compile(r":?-{3,}:?")


def _table_claim(reply):
    if "|" not in reply or "f" not in reply.lower():
        return None
    previous = headers = ()
    stage_title = False
    for line in reply.splitlines():
        if "|" not in line:
            previous = headers = ()
            if line.strip():
                stage_title = bool(_STAGE_TITLE.fullmatch(line.strip(" #*:\t：")))
            continue
        cells = [cell.strip().strip("*`_").strip() for cell in line.strip().strip("|").split("|")]
        if all(_SEPARATOR.fullmatch(cell) for cell in cells):
            headers = previous if len(previous) == len(cells) else ()
            continue
        stage_row = stage_title or any(_STAGE_TITLE.fullmatch(cell) for cell in cells)
        for index, value in enumerate(cells):
            if not _TABLE_NUMBER.fullmatch(value):
                continue
            labels = []
            column = headers[index] if len(headers) == len(cells) else ""
            if index and not _BENCHMARK.search(column):
                labels.append(cells[index - 1])
            if column:
                labels.append(column)
            for label in labels:
                if _STAGE_F_CELL.fullmatch(label) or (stage_row and _BARE_F_CELL.fullmatch(label)):
                    return f"{label} = {value}"
        previous = cells
    return None


def _attribution(reply):
    claim = next((m for m in _CLAIM.finditer(reply)
                  if not _NEGATED.search(reply[max(0, m.start()-20):m.start()])
                  and not re.match(r"\s*(?:的?\s*(?:阈值|门槛|基准)|(?:benchmark|threshold))", reply[m.end():], re.I)), None)
    return claim[0] if claim else _table_claim(reply)


def _unassessed_wald(diagnostic):
    return (diagnostic.get("test") == "wald_chi2" and diagnostic.get("first_stage_f") is None
            and diagnostic.get("strength_certified") is False and diagnostic.get("verdict") == "unassessed"
            and re.fullmatch(r"chi2\(\d+\)", str(diagnostic.get("reference_distribution")))
            and type(diagnostic.get("first_stage_statistic")) in (float, int)
            and math.isfinite(diagnostic["first_stage_statistic"]))


def first_stage_conflict(reply, messages):
    attributed = _attribution(reply)
    if not attributed:
        return None
    target = _scope(messages)
    if not target or not all(isinstance(field, str) and field for field in target):
        return None
    diagnostic = (_first_stage(messages, target) or {}).get("weak_instruments") or {}
    if _unassessed_wald(diagnostic):
        return attributed, (f"Wald {diagnostic['reference_distribution']} = {diagnostic['first_stage_statistic']:.6g}; "
                            "no first-stage F was reported and instrument strength is not certified.")
    reported = diagnostic.get("first_stage_f")
    if type(reported) in (float, int) and math.isfinite(reported):
        return None
    if diagnostic.get("test") == "partial_f" and re.fullmatch(r"F\(.*\)", str(diagnostic.get("reference_distribution")), re.I):
        return None
    return attributed, "Read inspect_result_summary for the selected IV model before attributing an F statistic or strength threshold."


def corrected_first_stage(reply, messages, language):
    """Substitute the selected model's diagnostic after the model's correction was exhausted."""
    if not first_stage_conflict(reply, messages):
        return None
    diagnostic = _first_stage(messages, _scope(messages)) or {}
    weak = diagnostic.get("weak_instruments") or {}
    zh = language == "zh"
    verified = bool(_unassessed_wald(weak))
    if verified:
        df = re.fullmatch(r"chi2\((\d+)\)", weak["reference_distribution"])[1]
        statistic = f"Wald χ²({df}) = {weak['first_stage_statistic']:.6f}"
        facts = ([f"第一阶段联合检验为 {statistic}。", "模型未报告第一阶段 F。"]
                 if zh else [f"The first-stage joint test gives {statistic}. ", "No first-stage F was reported. "])
        if "threshold" in weak and weak["threshold"] is None and "caution_threshold" in weak and weak["caution_threshold"] is None:
            facts.append("未登记适用的强度阈值。" if zh else "No applicable strength threshold was registered. ")
        facts.append("工具强度未认证。" if zh else "Instrument strength is uncertified. ")
        if diagnostic.get("identification") == "just":
            facts.append("模型恰好识别。" if zh else "The model is exactly identified.")
            if (diagnostic.get("overidentification") or {}).get("applicable") is False:
                facts.append("超识别检验不适用。" if zh else " The overidentification test is inapplicable.")
        notice = "".join(facts).strip()
    else:
        notice = "第一阶段诊断缺少可核实的所选模型回执。" if zh else "The first-stage diagnostic could not be verified for the selected model."

    # A column heading can label values several lines later, and a conclusion
    # can depend on a rejected value in the preceding paragraph.
    retained = []
    inserted = False
    for section in re.split(r"(?m)(?=^#{1,6}\s)", reply):
        if not section.strip():
            continue
        if _attribution(section):
            for block in re.split(r"\n\s*\n", section):
                if (re.search(r"\bOLS\b", block, re.I) and re.search(r"\b(?:IV|2SLS)\b", block, re.I)
                        and not re.search(_STAGE, block, re.I) and not _attribution(block)):
                    retained.append(block.strip())
            if not inserted:
                retained.append(notice)
                inserted = True
        elif verified or not re.search(_STAGE, section, re.I):
            retained.append(section.strip())
    return ("\n\n".join(retained) if inserted else notice), not verified
