"""Check a named first-stage F claim against the selected IV fit's diagnostic."""
import json
import math
import re


_STAGE = r"(?:first[ -]stage|第?一阶段)"
_F = r"F(?:[ -]?(?:statistic|test)|\s*统计量|\s*值)?"
_BENCHMARK = (r"\b10\b|104\.7|弱工具|强工具|Stock|Yogo|Staiger|经验法则|rule of thumb|weak[- ]instruments?"
              r"|strong[- ]instruments?")
_STRENGTH = rf"(?:远?(?:高于|超过|大于)|exceeds?|(?:well )?above|greater than|>)[^。；;\n，,]{{0,14}}?(?:{_BENCHMARK})"
_WEAK = r"(?:弱工具(?:变量)?|weak[- ]instruments?)"
_CONCERN_ZH = r"(?:问题|担忧|风险|顾虑|疑虑)"
_CONCERN_EN = r"(?:problems?|concerns?|issues?|risks?|worr(?:y|ies)|bias)"
_STRONG_VERDICT = (
    rf"(?:排除|消除|打消)(?:了)?[^。；;\n，,]{{0,6}}?{_WEAK}{_CONCERN_ZH}?"
    rf"|(?:不存在|没有|无)(?:明显的?)?{_WEAK}{_CONCERN_ZH}"
    rf"|{_WEAK}{_CONCERN_ZH}[^。；;\n，,]{{0,4}}?(?:可(?:以)?忽略|不存在|不大|很小|极小|不必担心|无需担心)"
    r"|(?:不是|并非)弱工具|(?:是|为|属于|算是?)强工具|工具(?:变量)?(?:强度)?(?:极强|很强|较强|足够强)"
    rf"|(?:rules? out|ruled out|eliminates?|no)\s+(?:an?\s+|any\s+)?{_WEAK}(?:\s+{_CONCERN_EN})?"
    rf"|{_WEAK}\s+{_CONCERN_EN}\s+(?:is|are|was|were)\s+(?:ruled out|negligible|absent|unlikely|not a concern)"
    r"|instruments? (?:is|are) (?:strong|not weak)|(?:is|are) strong instruments?")
_CLAIM = re.compile(
    rf"{_STAGE}\s*(?:的\s*)?{_F}\s*(?:[=＝:：≈]|was|is|为|是)\s*\d+(?:\.\d+)?"
    rf"|(?:对应|等价于|equivalent to|corresponds to)[^。；;|\n]{{0,60}}?{_STAGE}\s*{_F}"
    rf"|{_STRENGTH}", re.I)
_STRENGTH_CLAIM = re.compile(rf"(?P<benchmark>{_STRENGTH})|{_STRONG_VERDICT}", re.I)
_NEGATED = re.compile(r"(?:并非|不|不能|并不|无法|not|cannot|does not)\s*$", re.I)
_NEGATION_IN_SENTENCE = re.compile(
    r"不能|无法|不足以|并非|是否|cannot|can't|could not|not (?:establish|certif|show|prove|imply)|no basis|whether", re.I)
_SENTENCE_END = re.compile(r"[。！？；;!?\n]|\.\s")
_HEDGE_AFTER = re.compile(r"不适用|未校准|未认证|不能据此|not (?:apply|calibrated|certified)|uncertified", re.I)
_MARKUP = re.compile(r"[*_`“”\"'「」]")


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


def _bound_diagnostic(model):
    """The IV diagnostic a model entry carries, only when its source names that same run and model."""
    if not isinstance(model, dict):
        return None
    diagnostic = model.get("iv_diagnostics") or {}
    source = diagnostic.get("source") or {}
    if (isinstance(diagnostic, dict) and diagnostic.get("status") == "available"
            and source.get("run_id") == model.get("run_id") and source.get("model_id") == model.get("model_id")):
        return diagnostic
    return None


def _outcome_models(message):
    from .result_payloads import payloads

    if (message.get("role"), message.get("name")) not in {("system", "workbench_operation_result"),
                                                           ("tool", "run_operation")}:
        return
    for packet in payloads([message]):
        steps = packet
        if isinstance(packet, dict):
            output = packet.get("output") if packet.get("ok") is True else None
            steps = output.get("results") if isinstance(output, dict) and output.get("executed") is True else None
        for step in steps if isinstance(steps, list) else ():
            if isinstance(step, dict) and step.get("status") == "completed":
                yield from ((step.get("model_estimates") or {}).get("models") or ())


def _read_diagnostics(messages):
    """Every IV diagnostic given to the model, oldest first, as ((run_id, node_id), diagnostic)."""
    for message in messages:
        name = message.get("name")
        if message.get("role") == "tool" and name in {"inspect_result_summary", "inspect_project_model_coefficients"}:
            receipt = _object(message.get("content"))
            output = receipt.get("output")
            if not receipt.get("ok") or not isinstance(output, dict):
                continue
            if name == "inspect_project_model_coefficients":
                models = output.get("models") or ()
            else:
                summary = output.get("result_summary") or {}
                owner, node = output.get("owner_run_id"), output.get("op_node_id")
                if not isinstance(node, str):
                    continue
                diagnostic = summary.get("iv_diagnostics") or {}
                source = diagnostic.get("source") or {}
                if (diagnostic.get("status") == "available" and source.get("run_id") == owner
                        and source.get("model_id") == node.removeprefix("model:")):
                    yield (owner, node), diagnostic
                    continue
                for item in summary.get("checks") or ():
                    if item.get("check_id") == "iv.first_stage_strength":
                        yield (owner, node), {"weak_instruments": item.get("evidence")}
                continue
        else:
            models = _outcome_models(message)
        for model in models:
            if (diagnostic := _bound_diagnostic(model)) is not None:
                yield (model["run_id"], "model:" + str(model["model_id"])), diagnostic


def _first_stage(messages, target):
    found = None
    for key, diagnostic in _read_diagnostics(messages):
        if key == target:
            found = diagnostic
    return found


def _targets(reply, messages):
    """The IV models a reply is checked against: the selected node, else the read models it names, else all read."""
    selected = _scope(messages)
    if selected:
        return [selected]
    read = list(dict.fromkeys(key for key, _ in _read_diagnostics(messages)))
    named = [key for key in read if isinstance(key[0], str) and (key[0] in reply or key[0][-8:] in reply)]
    return named or read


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


def _negated_in_sentence(text, start):
    opening = max((m.end() for m in _SENTENCE_END.finditer(text, 0, start)), default=0)
    return bool(_NEGATION_IN_SENTENCE.search(text, opening, start))


def _asserted(text, match):
    """A strength match not negated before it; a benchmark comparison also not hedged later in its sentence."""
    if _NEGATED.search(text[max(0, match.start()-20):match.start()]) or _negated_in_sentence(text, match.start()):
        return False
    if match.lastgroup != "benchmark":
        return True
    closing = _SENTENCE_END.search(text, match.end())
    return not _HEDGE_AFTER.search(text, match.end(), closing.start() if closing else len(text))


def _attribution(reply):
    plain = _MARKUP.sub("", reply)
    strength = next((m for m in _STRENGTH_CLAIM.finditer(plain) if _asserted(plain, m)), None)
    claim = next((m for m in _CLAIM.finditer(reply)
                  if not _NEGATED.search(reply[max(0, m.start()-20):m.start()])
                  and not re.match(r"\s*(?:的?\s*(?:阈值|门槛|基准)|(?:benchmark|threshold))", reply[m.end():], re.I)), None)
    return claim[0] if claim else strength[0] if strength else _table_claim(reply)


def _unassessed_wald(diagnostic):
    return (diagnostic.get("test") == "wald_chi2" and diagnostic.get("first_stage_f") is None
            and diagnostic.get("strength_certified") is False and diagnostic.get("verdict") == "unassessed"
            and re.fullmatch(r"chi2\(\d+\)", str(diagnostic.get("reference_distribution")))
            and type(diagnostic.get("first_stage_statistic")) in (float, int)
            and math.isfinite(diagnostic["first_stage_statistic"]))


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def _strength_claim(reply):
    plain = _MARKUP.sub("", reply)
    return any(_asserted(plain, m) for m in _STRENGTH_CLAIM.finditer(plain))


def _target_conflict(attributed, reply, messages, target):
    if not target or not all(isinstance(field, str) and field for field in target):
        return None
    diagnostic = (_first_stage(messages, target) or {}).get("weak_instruments") or {}
    effective = diagnostic.get("effective_f")
    reported = diagnostic.get("first_stage_f")
    if _finite(reported):
        return None
    if _finite(effective):
        if not _strength_claim(reply):
            return None
        return attributed, (f"Effective F = {effective:.6g} (squared first-stage t under the model covariance); the "
                            "10 and 104.7 benchmarks are not calibrated for it and instrument strength is not certified.")
    if _unassessed_wald(diagnostic):
        return attributed, (f"Wald {diagnostic['reference_distribution']} = {diagnostic['first_stage_statistic']:.6g}; "
                            "no first-stage F was reported and instrument strength is not certified.")
    if diagnostic.get("test") == "partial_f" and re.fullmatch(r"F\(.*\)", str(diagnostic.get("reference_distribution")), re.I):
        return None
    return attributed, "Read inspect_result_summary for the selected IV model before attributing an F statistic or strength threshold."


def first_stage_conflict(reply, messages):
    """A first-stage F or strength claim the IV models it is about do not support; None when every one supports it."""
    attributed = _attribution(reply)
    if not attributed:
        return None
    conflicts = [_target_conflict(attributed, reply, messages, target) for target in _targets(reply, messages)]
    return conflicts[0] if conflicts and all(conflicts) else None


def _single_target(reply, messages):
    targets = _targets(reply, messages)
    return targets[0] if len(targets) == 1 else None


def corrected_first_stage(reply, messages, language):
    """Substitute the selected model's diagnostic after the model's correction was exhausted."""
    if not first_stage_conflict(reply, messages):
        return None
    diagnostic = _first_stage(messages, _single_target(reply, messages)) or {}
    weak = diagnostic.get("weak_instruments") or {}
    zh = language == "zh"
    verified = bool(_unassessed_wald(weak))
    if verified:
        df = re.fullmatch(r"chi2\((\d+)\)", weak["reference_distribution"])[1]
        statistic = f"Wald χ²({df}) = {weak['first_stage_statistic']:.6f}"
        effective = weak.get("effective_f")
        if _finite(effective):
            stated = (f"有效 F（模型协方差下第一阶段 t 的平方）= {effective:.6f}。" if zh else
                      f"The effective F = {effective:.6f}, the squared first-stage t under the model covariance. ")
        else:
            stated = "模型未报告第一阶段 F。" if zh else "No first-stage F was reported. "
        facts = ([f"第一阶段联合检验为 {statistic}。", stated]
                 if zh else [f"The first-stage joint test gives {statistic}. ", stated])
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

    output = _replace_claim_sentences(reply, notice) if verified else _replace_stage_sections(reply, notice)
    return (output if output is not None else notice), not verified


def _replace_stage_sections(reply, notice):
    """Without a verified receipt nothing about the first stage is publishable: drop every section naming it."""
    retained, inserted = [], False
    for section in re.split(r"(?m)(?=^#{1,6}\s)", reply):
        if not section.strip():
            continue
        if _attribution(section) or re.search(_STAGE, section, re.I):
            if not inserted:
                retained.append(notice)
                inserted = True
        else:
            retained.append(section.strip())
    return "\n\n".join(retained) if inserted else None


_LINE_PREFIX = re.compile(r"^(\s*(?:[-*+]\s+|\d+[.)]\s+|>\s*)?)")
_CLAUSE = re.compile(r"[^。！？；;!?]*?(?:[。！？；;!?]+|\.(?=\s)|$)")
_ONLY_MARKUP = re.compile(r"^[\s*_`]*$")


def _sentences(text):
    return [unit for unit in _CLAUSE.findall(text) if unit]


def _replace_claim_sentences(reply, notice):
    """The reply with each sentence that states a first-stage claim removed and the notice put at the first one.

    None when no single sentence carries the claim, so the caller publishes the notice alone.
    """
    lines, inserted = [], False
    for line in reply.splitlines():
        prefix = _LINE_PREFIX.match(line)[1]
        body = line[len(prefix):]
        kept, dropped = [], False
        for sentence in _sentences(body):
            if _attribution(sentence):
                dropped = True
                if not inserted:
                    kept.append(notice)
                    inserted = True
            else:
                kept.append(sentence)
        if not dropped:
            lines.append(line)
            continue
        rest = "".join(kept).strip()
        rest = re.sub(r"^\*\*(?=[^*]*$)|(?<=[^*])\*\*$", "", rest) if rest.count("**") % 2 else rest
        if rest and not _ONLY_MARKUP.match(rest):
            lines.append(prefix + rest.lstrip())
    if not inserted:
        return None
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

