"""Ground simple asserted two-group mean contrasts in the active tool receipts."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from ..services.statistic_evidence import weighted_source_total
from .numeric_grounding import Finding, _REPLY_NUMBER, _decimal, _reply_value, _rounds_to, published_artifacts


@dataclass(frozen=True)
class Contrast:
    outcome: str
    group: str
    first: str
    second: str
    difference: Decimal
    source: str

    def equation(self):
        return f"{self.second} − {self.first} = {self.difference:.4g}"


def _rows(messages):
    for message in reversed(messages):
        if message.get("role") == "user" and not message.get("name"):
            break
        if message.get("role") != "tool" or message.get("name") != "run_operation":
            continue
        raw = message.get("content")
        if isinstance(raw, str):
            if '"difference"' not in raw:
                continue
            try:
                raw = json.loads(raw)
            except ValueError:
                continue
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            continue
        output = raw.get("output")
        for step in _records(output, "results"):
            for artifact in _records(step, "artifacts"):
                ref = artifact.get("evidence_ref")
                if (not isinstance(ref, dict) or not ref.get("sha256") or not artifact.get("artifact_id")
                        or ref.get("artifact_id") != artifact["artifact_id"]):
                    continue
                for row in _records(artifact.get("result"), "results"):
                    yield row, str(ref["sha256"])


def _records(parent, key):
    items = parent.get(key) if isinstance(parent, dict) else None
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else ()


def _contrasts(messages):
    contrasts = set()
    for row, source in _rows(messages):
        labels, effect = row.get("groups"), row.get("effect")
        outcome, group = row.get("outcome"), row.get("group")
        if not isinstance(labels, list) or len(labels) != 2 or not isinstance(effect, dict):
            continue
        if not all(isinstance(v, str) and 0 < len(v) <= 120 for v in (*labels, outcome, group)) or labels[0] == labels[1]:
            continue
        a, b, diff = (_decimal(str(effect.get(key))) for key in (f"mean_{labels[0]}", f"mean_{labels[1]}", "difference"))
        if None in (a, b, diff) or (b > a) - (b < a) != (diff > 0) - (diff < 0):
            continue
        contrasts.add(Contrast(outcome, group, *labels, diff, source))
    return contrasts


_CLAUSE = re.compile(r"[^，,。！？!?；;\n.]+(?:\.(?=\d)[^，,。！？!?；;\n.]*)*")
_SENTENCE = re.compile(r"(?:[^。！？!?;；.\n]|\.(?=\d))+[。！？!?;；.]?")
_CONDITIONAL = re.compile(r"(?:\bif\b|\bunless\b|如果|假设|假如|若|是否|能否)", re.I)
_NUMBER = r"(?P<number>[+−–-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+−-]?\d+)?)"


def _claim(text, contrast, requested_label):
    a, b = map(re.escape, (contrast.first, contrast.second))
    labels = f"(?:{a}|{b})"
    left, right = f"(?P<left>{labels})", f"(?P<right>{labels})"
    metric = re.escape(contrast.outcome)
    bound_labels = "|".join(re.escape(v) for v in (contrast.outcome, requested_label) if v)
    subject = rf"{left}\s*组?\s*(?:的?\s*(?:平均|均值)(?:{bound_labels})?)?\s*"
    patterns = (
        rf"(?:{metric}\s*(?:的均值差为|mean difference[:=]?)\s*)?{left}\s*[−–-]\s*{right}\s*=\s*{_NUMBER}",
        rf"{subject}比\s*{right}\s*组?\s*(?:更)?(?P<direction>高|低|多|少)(?:出|了)?\s*{_NUMBER}",
        rf"{subject}(?P<direction>高|低|多|少)于\s*{right}\s*组?\s*{_NUMBER}",
        rf"(?:group\s+)?{left}(?:'s\s+mean\s+{metric})?\s+(?:is|was)\s+"
        rf"(?P<direction>higher|lower|greater|less)\s+than\s+(?:group\s+)?{right}\s+by\s+{_NUMBER}",
    )
    for pattern in patterns:
        match = re.fullmatch(r"\s*" + pattern + r"\s*", text, re.I)
        if match and match["left"] != match["right"] and {match["left"], match["right"]} == {contrast.first, contrast.second}:
            return match
    return None


def _claims(reply, messages):
    contrasts = _contrasts(messages)
    if not contrasts:
        return
    question = next((m.get("content") for m in reversed(messages) if m.get("role") == "user" and not m.get("name")), "")
    requested_label = None
    if len({c.outcome for c in contrasts}) == 1 and isinstance(question, str) and question.count("均值差") == 1:
        label = re.search(r"(?:两组的|两组间的|比较|检验)([\u3400-\u9fff]{1,24}?)均值差", question)
        if label:
            term = label[1].rsplit("的", 1)[-1]
            if term and not re.search(r"[、和与及]", term):
                requested_label = term
    for sentence in _SENTENCE.finditer(reply):
        if sentence[0].endswith(("?", "？")) or _CONDITIONAL.search(sentence[0]):
            continue
        yield from _sentence_claims(reply, sentence, contrasts, requested_label)


def _sentence_claims(reply, sentence, contrasts, requested_label):
    for clause in _CLAUSE.finditer(reply, sentence.start(), sentence.end()):
        if not clause[0].strip():
            continue
        matched = [(c, m) for c in contrasts if (m := _claim(clause[0], c, requested_label))]
        if len(matched) != 1:
            continue
        c, match = matched[0]
        yield clause, match, c, _supported(match, c)


def _supported(match, contrast):
    expected = contrast.difference if match["left"] == contrast.second else -contrast.difference
    direction = match.groupdict().get("direction")
    value = _decimal(match["number"])
    if value is None:
        return False
    if direction and direction.lower() in {"低", "少", "lower", "less"}:
        expected = -expected
    return (direction is None or value >= 0 and expected > 0) and _rounds_to(
        expected, Decimal(1).scaleb(value.as_tuple().exponent), value)


def contrast_checks(reply, messages):
    checked, conflicts = set(), []
    for clause, match, contrast, supported in _claims(reply, messages):
        checked.add(clause.start() + match.start("number"))
        if not supported:
            conflicts.append(Finding(clause[0].strip(), (contrast.outcome + ": " + contrast.equation(),)))
    return checked, tuple(conflicts)


def reconcile_contrast_claims(content, messages, language):
    pieces, previous = [], 0
    for clause, _, contrast, supported in _claims(content, messages):
        if supported:
            continue
        prefix = " 的均值差为 " if language == "zh" else " mean difference: "
        pieces.extend([content[previous:clause.start()], clause[0][:len(clause[0]) - len(clause[0].lstrip())],
                       contrast.outcome + prefix + contrast.equation()])
        previous = clause.end()
    return "".join([*pieces, content[previous:]])


def _mentions_label(text, label, *, plural=False):
    name = re.escape(label)
    if label.isascii() and label[-1].isalpha() and plural:
        name += "s?"
    return re.search(r"(?<![a-z0-9_])" + name + r"(?![a-z0-9_])", text, re.I) is not None


def _duplicate(clause, row):
    groups, outcome, center = row.get("groups"), row.get("outcome"), row.get("center")
    if not isinstance(groups, list) or len(groups) != 2 or center not in {"mean", "median"}:
        return False
    if not all(isinstance(v, str) and v and _mentions_label(clause, v) for v in groups):
        return False
    if not isinstance(outcome, str) or not outcome or not _mentions_label(clause, outcome, plural=True):
        return False
    other_center = r"中位数|\bmedian\b" if center == "mean" else r"均值|平均|\bmean\b|\baverage\w*\b"
    if re.search(other_center, clause, re.I):
        return False
    difference = _decimal(str(row.get("difference")))
    if difference is None:
        return False
    matching_amount = any(value is not None and _rounds_to(abs(difference),
                          Decimal(1).scaleb(value.as_tuple().exponent), abs(value))
                          for value in (_reply_value(m) for m in _REPLY_NUMBER.finditer(clause)))
    if not matching_amount:
        return False
    contrast = Contrast(outcome, row.get("group"), *groups, difference, "")
    match = _claim(clause, contrast, None)
    return not (match and _supported(match, contrast))


def remove_unverified_restatements(content, rows):
    """Publish covered quantities from the typed answer. Leave other claims and questions intact."""
    if not rows:
        return content
    pieces, previous = [], 0
    for sentence in _SENTENCE.finditer(content):
        text = sentence[0]
        if text.endswith(("?", "？")) or _CONDITIONAL.search(text):
            continue
        clauses = list(re.finditer(r"[^，,]+(?:[，,]|$)", text))
        keep = [part for part in clauses if not any(_duplicate(part[0].strip(" ,，.。!！;；"), row)
                                                  for row in rows if isinstance(row, dict))]
        if len(keep) == len(clauses):
            continue
        remainder = "".join(part[0] for part in keep).strip(" ,，")
        if remainder and text[-1] in ".。!！;；" and not remainder.endswith(text[-1]):
            remainder += text[-1]
        pieces.extend((content[previous:sentence.start()], remainder))
        previous = sentence.end()
    return (''.join(pieces) + content[previous:]).strip() if pieces else content


def _one_result(messages, operation_id, artifact_type):
    results = {}
    for message in reversed(messages):
        if message.get("role") == "user" and not message.get("name"):
            break
        for key, result in published_artifacts(message, operation_id, artifact_type, require_digest=True):
            if (not isinstance(result, dict) or results.setdefault(key, result) != result or len(results) != 1):
                return None
    return next(iter(results.values()), None)


def _frequency_counts(table):
    """Complete mutually exclusive cells from one variable in one published table."""
    if not isinstance(table,dict) or table.get("operation") != "tabulate":
        return None
    total = table.get("filtered_row_count")
    groups = table.get("groups", [table])
    if type(total) is not int or total <= 0 or not isinstance(groups, list):
        return None
    counts, cells, variables = Counter(), set(), set()
    group_keys = set()
    for group in groups:
        if not isinstance(group, dict) or group.get("frequency_weight"):
            return None
        partition = str(group.get("value"))
        if partition in group_keys:
            return None
        group_keys.add(partition)
        if type(group.get("filtered_row_count")) is not int:
            return None
        summaries = group.get("variables", group)
        rows = _records(group, "frequencies")
        if not rows or not isinstance(summaries, dict):
            return None
        subtotal = 0
        has_key = False
        for row in rows:
            name, count = row.get("variable"), row.get("count")
            if type(count) is not int or count <= 0 or not isinstance(name, str) or "value" not in row:
                return None
            summary = summaries.get(name)
            if not isinstance(summary, dict) or summary.get("truncated") is not False or summary.get("missing") != 0:
                return None
            if name == table.get("group_by") and "groups" in table:
                if (has_key or row["value"] != group.get("value") or summary.get("distinct") != 1
                        or count != group["filtered_row_count"]):
                    return None
                has_key = True
                continue
            cell = (partition, str(row["value"]))
            if cell in cells:
                return None
            cells.add(cell)
            variables.add(name)
            subtotal += count
            counts[count] += 1
        if subtotal != group.get("filtered_row_count"):
            return None
    if len(variables) == 1 and sum(k * v for k, v in counts.items()) == total:
        return total, counts
    return None


_COUNT = r"(?:\d{1,3}(?:,\d{3})+|\d{1,15})"
_FRACTION = re.compile(
    rf"(?<![\d,.+*/-])(?P<num>{_COUNT}|\({_COUNT}(?:\s*\+\s*{_COUNT}){{1,31}}\))\s*/\s*"
    rf"(?P<den>{_COUNT})\s*=\s*(?:(?P<sum>{_COUNT})\s*/\s*(?P<base>{_COUNT})\s*=\s*)?"
    r"[* ]*(?P<value>0?\.\d{1,16}|1\.0+)(?![\d%])(?:\s*(?:≈|=)\s*[* ]*(?P<rounded>0?\.\d{1,16}|1\.0+)(?![\d%]))?"
)


def _matches_number(value, literal):
    written = _decimal(literal)
    return written is not None and _rounds_to(value, Decimal(1).scaleb(written.as_tuple().exponent), written)


_COMPONENT_SUM = re.compile(
    rf"(?:^|\n)[ \t]*(?P<parts>{_COUNT}(?:[ \t]*\+[ \t]*{_COUNT}){{1,31}})[ \t]*=[ \t]*(?P<sum>{_COUNT})"
    r"(?:[ \t]+[^\W\d_]+){0,3}\.?\s*\n\s*(?:(?:probability|proportion|share|ratio|概率|占比)\s*[:=：]\s*)?$",
    re.I,
)
_RATIO = r"0?\.\d{1,16}|1\.0+"
_PERCENT = re.compile(
    r"[* ]*(?:[(—–,，]\s*(?:i\.e\.,?|即)?|≈|=|[;；](?=\s*(?:exact|unrounded|约|精确|未舍入)))"
    r"\s*(?:≈|=|about|approximately|约|(?P<exact>exact(?:ly)?|unrounded|精确|未舍入))?\s*[* ]*"
    r"(?P<percent>\d{1,3}(?:\.\d{1,16})?)\s*[%％]", re.I)
_ROUNDED_LINE = re.compile(
    rf"[* ).\w]*\n\s*(?:rounded(?: to [^:\n\d]{{1,46}})?|四舍五入)\s*[:：=]\s*[* ]*(?P<number>{_RATIO})(?![\d%])", re.I)
_FINAL_LINE = re.compile(
    rf"(?:^|\n)\s*(?:(?:final )?(?:answer|result)|答案|结果)\s*[:：]\s*[* ]*(?P<number>{_RATIO})[* .]*\s*$", re.I)


def _numerator(reply, match, counts):
    parts = [int(item.replace(",", "")) for item in re.findall(_COUNT, match["num"])]
    if Counter(parts) <= counts:
        return sum(parts), set()
    if len(parts) != 1:
        return None
    addition = _COMPONENT_SUM.search(reply, max(0, match.start()-600), match.start())
    if not addition or int(addition["sum"].replace(",", "")) != parts[0]:
        return None
    terms = [int(item.replace(",", "")) for item in re.findall(_COUNT, addition["parts"])]
    if sum(terms) != parts[0] or not Counter(terms) <= counts:
        return None
    return parts[0], {addition.start("sum"), match.start("num")}


def _percentages(reply, end, ratio):
    expected = ratio * 100
    while match := _PERCENT.match(reply, end):
        if not _matches_number(expected, match["percent"]) or match["exact"] and Decimal(match["percent"]) != expected:
            break
        yield match.start("percent")
        end = match.end()
    return end


def _ratio_restatements(reply, match, ratio):
    displayed = {match["value"]}
    if match["rounded"] and _matches_number(ratio, match["rounded"]):
        displayed.add(match["rounded"])
        yield match.start("rounded")
    end = yield from _percentages(reply, match.end(), ratio)
    rounded = _ROUNDED_LINE.match(reply, end)
    if rounded and _matches_number(ratio, rounded["number"]):
        displayed.add(rounded["number"])
        yield rounded.start("number")
        yield from _percentages(reply, rounded.end(), ratio)
    repeated = re.match(rf"[* .]*\n\s*[* ]*(?P<number>{_RATIO})[* .]*\s*$", reply[end:])
    if repeated and repeated["number"] in displayed:
        yield end + repeated.start("number")
    last = _FINAL_LINE.search(reply, end)
    if last and last["number"] in displayed and not re.search(r"\d\s*/\s*\d", reply[end:last.start()]):
        yield last.start("number")


def _frequency_positions(reply, messages):
    table = _one_result(messages, "statistical.explore", "statistical_exploration")
    return set(_frequency_links(reply, [("", table)]))


def _frequency_links(reply, tables):
    positions = {}
    indexed = [(path, data, counts) for path,data in tables if (counts := _frequency_counts(data))]
    if not indexed:
        return positions
    for match in _FRACTION.finditer(reply):
        if reply[max(0, match.start()-48):match.start()].rstrip().endswith(("+", "-", "−", "/", "*", "×")):
            continue
        total = int(match["den"].replace(",", ""))
        candidates = []
        for path,data,(population,counts) in indexed:
            parts = _numerator(reply, match, counts)
            if not parts or population != total:
                continue
            if len(tables)>1:
                context = reply[max(0,match.start()-180):match.end()+128].casefold()
                cells = [(g.get("value"),r) for g in data.get("groups",[data]) for r in _records(g,"frequencies")
                         if r["count"] == parts[0] and r["variable"] != data.get("group_by")
                         and all(str(label).casefold() in context for label in (g.get("value"),r["value"])
                                 if label is not None)]
                if len(cells)!=1 or not data.get("dataset_source"):
                    continue
                group, cell = cells[0]
                path += f"/{group}/{cell['variable']}/{cell['value']}"
            candidates.append((path,parts))
        if len(candidates)!=1:
            continue
        path,(numerator, summands) = candidates[0]
        if match["sum"] and (int(match["sum"].replace(",", "")) != numerator
                             or int(match["base"].replace(",", "")) != total):
            continue
        ratio = Decimal(numerator) / total
        if not _matches_number(ratio, match["value"]):
            continue
        offsets = {match.start("value"), *summands, *_ratio_restatements(reply, match, ratio)}
        if match["sum"]:
            offsets.add(match.start("sum"))
        for offset in offsets:
            positions[offset] = (f"{path}/{numerator}/{total}", ratio)
    return positions


_SUBTRACT = r"\s*(?:−|-minus-|minus|-)\s*"
_CI = r"(?:CI|confidence interval|置信区间)\s*(?:of|:|=|为)?\s*"
_ENDPOINT = r"[+−–-]?(?:\d{1,12})?\.\d{1,16}"
_BOUNDS = rf"\[\s*(?P<lower>{_ENDPOINT})\s*[,，]\s*(?P<upper>{_ENDPOINT})\s*\]"


def _reversed_interval(reply, match, first, second, low, high, level):
    reverse = re.compile(rf"\s*{_CI}{_BOUNDS}", re.I).match(reply, match.end())
    if not reverse or not (_matches_number(-high, reverse["lower"]) and _matches_number(-low, reverse["upper"])):
        return ()
    original = re.compile(
        rf"(?<!\w){re.escape(first)}{_SUBTRACT}{re.escape(second)}(?!\w)[^\n]{{0,96}}?"
        rf"(?<![\d.])(?P<level>\d{{1,3}}(?:\.\d+)?)%\s*{_CI}{_BOUNDS}", re.I)
    previous = list(original.finditer(reply, max(0, match.start() - 520), match.start()))
    if len(previous) != 1:
        return ()
    before = previous[0]
    if (_decimal(before["level"]) != level * 100 or not _matches_number(low, before["lower"])
            or not _matches_number(high, before["upper"])):
        return ()
    return reverse.start("lower"), reverse.start("upper")


def _paired_summary(row):
    interval = row.get("confidence_interval")
    means = row.get("means")
    if not isinstance(interval,dict) or not isinstance(row.get("difference"),str) or not isinstance(means,dict):
        return
    first, separator, second = row["difference"].partition(" minus ")
    if (not separator or not first or not second or first.casefold()==second.casefold()
            or max(len(first), len(second))>128 or set(means)!={first,second}
            or interval.get("of") != "mean paired difference (first minus second)"
            or interval.get("alternative","two-sided")!="two-sided" or row.get("alternative","two-sided")!="two-sided"):
        return
    estimate, low, high, level = (_decimal(str(interval.get(key))) for key in ("estimate", "lower", "upper", "level"))
    if None in (estimate, low, high, level) or not low <= estimate <= high or not 0 < level < 1:
        return
    effect = row.get("effect_size")
    if effect is not None and (not isinstance(effect, dict) or effect.get("effect_size_name") != "mean_paired_difference"
                               or _decimal(str(effect.get("value"))) != estimate):
        return
    labels = [(first, second)]
    a, _, x = first.rpartition("_")
    b, _, y = second.rpartition("_")
    if a and a == b and x and y:
        labels.append((x,y))
    return labels, estimate, low, high, level


def _paired_positions(reply, messages, tokens):
    rows = [row for row in _records(_one_result(messages, "test.evidence", "workflow_capability_result"), "results")
            if isinstance(row.get("effect_size"), dict)
            and row["effect_size"].get("effect_size_name") == "mean_paired_difference"]
    if len(rows) != 1 or not (summary := _paired_summary(rows[0])):
        return set()
    labels, estimate, low, high, level = summary
    first, second = labels[0]
    positions = set()
    for right, left in labels:
        order = re.compile(rf"(?<!\w){re.escape(left)}{_SUBTRACT}{re.escape(right)}(?!\w)")
        for match in order.finditer(reply):
            positions.update(_reversed_interval(reply, match, first, second, low, high, level))
            if not re.search(r"paired (?:mean )?difference|配对差", reply[max(0, match.start()-50):match.start()], re.I):
                continue
            end = reply.find("\n", match.end())
            end = len(reply) if end == -1 else end
            values = [token for token in tokens if match.end() <= token.start() < end]
            if len(values) != 1 or not _matches_number(-estimate, values[0]["number"]):
                continue
            positions.add(values[0].start())
            line = reply[end:end+200].lstrip("\n").partition("\n")[0]
            if not re.search(r"\bCI\b|confidence interval|置信区间", line, re.I):
                continue
            start = reply.find(line, end)
            bounds = [token for token in tokens if start <= token.start() < start+len(line)]
            if (len(bounds) == 3 and _reply_value(bounds[0]) == level * 100 and reply[bounds[0].end():].startswith("%")
                    and _matches_number(-high, bounds[1]["number"]) and _matches_number(-low, bounds[2]["number"])):
                positions.update(token.start() for token in bounds[1:])
    return positions


_CALCULATED_FRACTION = re.compile(
    rf"(?<![\d.+*/−-])(?P<numerator>{_COUNT})\s*[/÷]\s*(?P<denominator>{_COUNT})\s*[=≈]\s*[* ]*"
    r"(?P<value>\d{0,3}\.\d{1,16})(?!\d)(?P<percent>[ *]*[%％])?"
)


def derived_positions(reply, messages, tokens, fractions=()):
    """Check explicit derivations locally, without certifying other uses of the same number."""
    positions = _frequency_positions(reply, messages) if "/" in reply and "=" in reply else set()
    if fractions:
        for match in _CALCULATED_FRACTION.finditer(reply):
            key = tuple(int(match[k].replace(",", "")) for k in ("numerator", "denominator"))
            if key in fractions and _matches_number(Decimal(key[0]) * (100 if match["percent"] else 1) / key[1],
                                                   match["value"]):
                positions.add(match.start("value"))
    if re.search(r"paired|配对", reply, re.I):
        positions.update(_paired_positions(reply, messages, tokens))
    return positions


_DISPLAY_DIFFERENCE = re.compile(
    rf"(?<![\d.])(?P<a>1|{_RATIO})\s*[-−]\s*(?P<b>{_RATIO})\s*[=≈]\s*[* ]*(?P<c>{_ENDPOINT})(?!\d)")
_SAMPLE_FORMULA = re.compile(
    rf"(?P<n>{_COUNT})\s*[*×]\s*\(\s*1\s*[-−]\s*(?P<rate>{_RATIO})\s*\)\s*[=≈]\s*(?P<valid>{_COUNT})(?![\d.])")
_EXACT_SAMPLE = re.compile(rf"(?P<n>{_COUNT})\s*[-−]\s*(?P<missing>{_COUNT})\s*=\s*(?P<valid>{_COUNT})(?![\d.])")
_INTERVAL = re.compile(rf"(?<![\d.])(?P<lo>{_ENDPOINT})\s*(?:to|至|到|[,，])\s*(?P<hi>{_ENDPOINT})(?!\d)",re.I)


_NAMED_SAMPLE = re.compile(
    rf"(?<![\w.,])(?P<n>{_COUNT}) (?:rows|observations)(?:,| with) (?:a )?"
    rf"(?P<label>missing rate (?:of )?)?(?:about |approximately )?(?P<rate>\d{{1,3}}(?:\.\d+)?)%"
    rf"(?(label)| missing), (?:giving |leaving )?(?:about |roughly )?(?P<valid>{_COUNT}) "
    r"(?:valid|non[- ]?missing) (?P<field>\w+) (?:values|observations)\b",re.I)
_SAMPLE_MATH = re.compile(
    rf"(?<![\w.,+-])(?:(?P<root>√|sqrt)\s*\(\s*)?(?P<a>{_COUNT})\s*(?(root)/|(?P<cmp>[<>]))\s*"
    rf"(?P<b>{_COUNT})(?!\d|[.,]\d)(?(root)\s*\)\s*[=≈]\s*(?P<value>{_ENDPOINT})(?!\w|\.\d))")


def _sample_math(text, sources, count):
    from .numeric_grounding import _USER_SAMPLE, _content_text
    from .numeric_grounding_claims import C, U, V, Claim, _UNIT

    question = next((_content_text(m.get("content")) for m,_ in reversed(sources)
                     if m.get("role")=="user" and not m.get("name")), "")
    field = count.field
    sizes = set()
    for token in _REPLY_NUMBER.finditer(question):
        sample = _USER_SAMPLE.search(question[max(0,token.start()-96):token.start()])
        if sample and re.search(rf"\b(?:valid|non[- ]?missing) {re.escape(field)}\b",sample[0]):
            sizes.add(_reply_value(token))
    if len(sizes)!=1:
        return
    known = {Decimal(count.expected),sizes.pop()}
    if len(known)!=2 or None in known or min(known)<=0:
        return
    for match in _SAMPLE_MATH.finditer(text,count.end):
        a,b = (_decimal(match[k]) for k in "ab")
        if {a,b}!=known or _UNIT.match(text,match.end("b")):
            continue
        for k,value in zip("ab",(a,b)):
            yield Claim(*match.span(k),field,"sample operand",match[k],str(value),V,
                        "Valid sample size",count.source if value==Decimal(count.expected) else "user")
        if match["root"]:
            expected = (a/b).sqrt()
            status = V if _matches_number(expected,match["value"]) else C
            yield Claim(*match.span("value"),field,"square root of ratio",match["value"],str(expected),
                        U if _UNIT.match(text,match.end()) else status,"Check the displayed arithmetic only",count.source)
        elif (match["cmp"]==">") != (a>b):
            yield Claim(*match.span("cmp"),field,"order",match["cmp"],">" if a>b else "<",C,
                        "Comparison contradicts the sample sizes",count.source)


def _profiles(text, sources):
    from ..services.statistic_evidence import profile_counts
    from .statistical_claims import MAX_CLAIMS
    from ..egress import INITIAL_PLAN_FACTS_SCHEMA
    from .numeric_grounding_claims import C, U, V, Claim

    samples = (*_SAMPLE_FORMULA.finditer(text), *_EXACT_SAMPLE.finditer(text), *_NAMED_SAMPLE.finditer(text))
    for match in samples:
        exact = match.re == _EXACT_SAMPLE
        named = match.re == _NAMED_SAMPLE
        if exact and not re.match(r"\s*(?:valid|non[- ]?missing|complete|有效|非缺失)", text[match.end():],re.I):
            continue
        n = int(match["n"].replace(",", ""))
        before = text[max(0,match.start()-180):match.start()]
        if named:
            before = before.split("\n")[-1]
        candidates = []
        for msg, packet in reversed(sources):
            if msg.get("role")=="user" and not msg.get("name"):
                break
            if msg.get("role")!="system" or msg.get("name")!="workbench_data_prefetch" or not isinstance(packet,dict):
                continue
            facts = packet.get("context",{}).get("observations",{})
            dataset, source = facts.get("dataset",{}),facts.get("source",{})
            if (n!=dataset.get("row_count") or not re.fullmatch("[0-9a-f]{64}",str(source.get("sha256")))
                    or facts.get("schema") != INITIAL_PLAN_FACTS_SCHEMA):
                continue
            columns = _records(dataset,"columns")
            if len(columns)>MAX_CLAIMS:
                continue
            for column in columns:
                name = column.get("name")
                if name and re.search(rf"(?<![a-zA-Z0-9_]){re.escape(name)}(?![a-zA-Z0-9_])",before):
                    candidates.append((source["sha256"],name,column.get("missing_rate")))
        status, expected, edit, path = U, None, None, ""
        reason = "Need the exact missing count for this population"
        if len(candidates)==1:
            digest, name, rate = candidates[0]
            counts = profile_counts(n,rate)
            path = f"{digest}/columns/{name}/missing_rate"
            if counts and (exact or _matches_number(Decimal(str(rate))*(100 if named else 1),match["rate"])
                           and (not named or match["field"]==name)):
                missing, valid = counts
                expected = str(valid)
                displayed = (Decimal(n)-int(match["missing"].replace(",","")) if exact
                             else Decimal(valid) if named else Decimal(n)*(1-Decimal(match["rate"])))
                if int(match["valid"].replace(",","")) != valid:
                    status, reason = C, "Conflicts with the exact number of valid observations"
                elif not _matches_number(displayed,expected):
                    status, reason = C, "Premature rounding changes the implied count"
                    if not exact:
                        edit = (match.start(),match.end(),f"{n:,} − {missing:,} = {valid:,}")
                else:
                    status, reason = V,"Unique count from registered profile"
        count = Claim(*match.span("valid"),match["field"] if named else "sample","valid",
                      match["valid"],expected,status,reason,path,edit)
        yield count
        if named and status==V and len(samples)==1:
            yield from _sample_math(text,sources,count)


def _paired_claims(text, ref, result):
    from ..services.statistic_evidence import reverse_interval
    from .numeric_grounding_claims import C,U,V,Claim,_UNIT

    rows = [(i,row) for i,row in enumerate(_records(result,"results")) if "confidence_interval" in row]
    if len(rows)!=1:
        return
    for i,row in rows:
        if not (summary := _paired_summary(row)):
            continue
        labels, estimate, low, high, level = summary
        path = f"{ref['sha256']}/results/{i}/confidence_interval"
        for a,b in labels:
            named = (a,b)==labels[0] or all(re.search(rf"(?<!\w){re.escape(name)}(?!\w)",text) for name in labels[0])
            for start,end,delta,keys in ((a,b,-estimate,labels[0]),(b,a,estimate,labels[0][::-1])):
                x,y = re.escape(start),re.escape(end)
                direction = (rf"(?<![\w.])(?P<x>{_ENDPOINT}) (?:in|for|at) {x} (?:vs\.?|versus) "
                             rf"(?P<y>{_ENDPOINT}) (?:in|for|at) {y}, (?:a |an )?(?:mean |average )?"
                             rf"(?P<change>increase|decrease|rise|fall) of ")
                if named:
                    direction += rf"|\b(?P<verb>increased|decreased|rose|fell) from {x} to {y} by "
                direction = rf"(?:{direction})(?:about |approximately )?"
                for match in re.finditer(direction,text,re.I):
                    sentences = _SENTENCE.findall(text[max(0,match.start()-120):match.start()])
                    before = sentences[-1] if sentences else ""
                    number = _REPLY_NUMBER.match(text,match.end())
                    if not number or not re.search(r"\b(?:mean|average)\b[^.\n;]*$",before,re.I):
                        continue
                    verb = match["change"] or match["verb"]
                    expected = delta if verb.lower() in ("rise","rose","increase","increased") else -delta
                    status = V if expected > 0 and _matches_number(expected,number["number"]) else C
                    if match["change"]:
                        means = [_decimal(str(row["means"][key])) for key in keys]
                        field = re.search(r"\b(?:mean|average) (?:of )?([\w.-]+) (?:was|were|is|are) $",before,re.I)
                        if (field and field[1].casefold()!=keys[0].rpartition("_")[0].casefold()
                                or None in means or any(not _matches_number(value,match[k]) for k,value in zip("xy",means))
                                or (means[1] > means[0]) - (means[1] < means[0]) != (delta>0) - (delta<0)):
                            status = U
                    if (_UNIT.match(text,number.end()) or _CONDITIONAL.search(before)
                            or re.search(r"\b(?:not|other|unrelated|median|relative|different)\b",before,re.I)):
                        status = U
                    yield Claim(*number.span(),row["difference"],"paired change",number["number"],str(expected),status,
                                "Use the signed paired estimate in the stated order and scale",path+"/estimate")
        for match in _INTERVAL.finditer(text):
            end = match.end()
            tail = text[end:end+112]
            before = text[max(0,match.start()-256):match.start()]
            levels = re.findall(r"(\d+(?:\.\d+)?)%\s*(?:confidence interval|CI\b|置信区间)",before,re.I)
            if not levels:
                continue
            for left,right in labels:
                reverse = re.match(rf"(?:\s*[\].。)]?\s*(?:for|表示|对应|This is for|This compares?)\s+)"
                                   rf"(?:the\s+)?{re.escape(right)}{_SUBTRACT}{re.escape(left)}(?!\w)",tail,re.I)
                preceding = re.search(rf"(?<!\w){re.escape(right)}{_SUBTRACT}{re.escape(left)}"
                                      rf"\s+(?:would be|is|为)\s*\[$",before,re.I)
                if not reverse and not preceding:
                    continue
                bounds = reverse_interval(low,high,scale="difference",sides=2)
                same_level = Decimal(levels[-1]) == level*100
                for key,value in zip(("lo","hi"),bounds):
                    valid = same_level and _matches_number(value, match[key])
                    yield Claim(*match.span(key),row["difference"],"reverse "+key,match[key],str(value),
                                V if valid else C,"Reverse the signed bounds at the same confidence level",
                                path)
                break


def _trusted_ratios(tables):
    sums = []
    for ref,result in tables:
        if not isinstance(result,dict) or result.get("operation")!="summarize_detail" or result.get("frequency_weight"):
            continue
        digest = (result.get("dataset_source") or {}).get("sha256")
        for variable,row in result.get("variables",{}).items():
            if (digest and isinstance(row,dict) and type(row.get("sum")) in (float,int)
                    and row.get("min") is not None and row["min"]>=0 and row.get("obs")==result.get("filtered_row_count")):
                sums.append(((digest,variable,result.get("source_row_count"),result.get("missing_policy")),
                             result.get("filters"),row["sum"],ref["artifact_id"]))
    return {(a,b):f"{left}/{right}" for name,filters,a,left in sums for other,all_rows,b,right in sums
            if name==other and filters and all_rows==[] and 0<a<b}


def _arithmetic(text, sources, tables, graphs):
    from .numeric_grounding import evaluate, CalculationError, _calculation_records, _content_text
    from .numeric_grounding_claims import Claim,V

    equations = list(_DISPLAY_DIFFERENCE.finditer(text))
    if not equations:
        return
    trusted = _trusted_ratios(tables)
    user = next((m for m,_ in reversed(sources) if m.get("role")=="user" and not m.get("name")), {})
    given = {_reply_value(t) for t in _REPLY_NUMBER.finditer(_content_text(user.get("content")))}
    seen = set()
    for msg,_ in reversed(sources):
        if msg is user:
            break
        if msg.get("role")!="tool" or msg.get("name")!="calculate":
            continue
        for j,record in enumerate(_calculation_records(_content_text(msg.get("content")))):
            expr = record.get("expression")
            if not isinstance(expr,str) or record.get("error"):
                continue
            trace = []
            try:
                value,_ = evaluate(expr,_trace=trace)
            except (ArithmeticError,CalculationError,ValueError):
                continue
            if _decimal(str(record.get("value"))) not in (Decimal(str(value)),Decimal(f"{value:.15g}")):
                continue
            known, parents = {}, {}
            key = f"calculate.v1/{msg.get('tool_call_id')}/{j}"
            for i,(op,args,v) in enumerate(trace):
                if op=="Div" and all(trace[k][0]=="literal" for k in args):
                    pair = tuple(trace[k][2] for k in args)
                    if 0<pair[0]<pair[1]<=2**53 and all(x.is_integer() for x in pair) and (
                            pair in trusted or set(pair)<=given):
                        known[i] = Decimal(pair[0])/Decimal(pair[1])
                        parents[str(i)] = trusted.get(pair,"user quantities")
                if (op=="Pow" and args[0] in known and trace[args[1]][0]=="literal"
                        and trace[args[1]][2].is_integer() and 1<trace[args[1]][2]<=100):
                    for power in re.finditer(rf"(?<![\d.])(?P<base>{_RATIO})\s*(?:\^|\*\*|(?=[²³⁴⁵⁶⁷⁸⁹]))"
                                             rf"(?P<exp>[0-9²³⁴⁵⁶⁷⁸⁹]{{1,3}})\s*=\s*[* ]*(?P<value>{_RATIO})(?!\d)",text):
                        base = known[args[0]]
                        if (int(power["exp"].translate(str.maketrans("²³⁴⁵⁶⁷⁸⁹","23456789")))==trace[args[1]][2] and _matches_number(base,power["base"])
                                and _matches_number(Decimal(str(v)),power["value"]) and power.start() not in seen):
                            seen.add(power.start())
                            graphs[key] = dict(nodes=trace,inputs=parents)
                            yield Claim(*power.span("base"),"calculation","power base",power["base"],str(base),V,
                                        "Reproduced arithmetic only",f"{key}/nodes/{args[0]}")
                if op!="Sub" or args[1] not in known:
                    continue
                l,r = args
                if l not in known and trace[l]!=("literal",[],1.0):
                    continue
                a,b = known.get(l,Decimal(1)),known[r]
                known[i] = a-b
                for eq in equations:
                    if not all(_matches_number(w,eq[k]) for k,w in zip("abc",(a,b,a-b))):
                        continue
                    for k,w,node in (("a",a,l),("b",b,r),("c",a-b,i)):
                        if eq.start(k) in seen:
                            continue
                        seen.add(eq.start(k))
                        graphs[key] = dict(nodes=trace,inputs=parents)
                        path = f"{key}/nodes/{node}"
                        yield Claim(*eq.span(k),"calculation","operand" if k!="c" else "difference",eq[k],
                                    str(w),V,"Ordered operands of a reproduced calculation",path)


def _model_changes(text, sources, graphs):
    """Changes between two identified models, reproduced from the unrounded values both published."""
    from .numeric_grounding import _source_evidence
    from .numeric_grounding_claims import C, V, Claim
    from .numeric_grounding_derived import model_derivations

    calculated = None
    for item in model_derivations(text, sources):
        name = " ".join(filter(None, item.statistic))
        operands = [model.values[item.statistic] for model in (item.before, item.after)]
        between = (f"{name}: {item.operation} from {item.before.run_id}/{item.before.model_id} ({operands[0]}) "
                   f"to {item.after.run_id}/{item.after.model_id} ({operands[1]})")
        if not item.holds:
            if calculated is None:
                calculated = _source_evidence(sources).calculated
            if any(_matches_number(value, item.written) for value in calculated):
                continue
        key = f"model_change.v1/{item.start}"
        graphs[key] = dict(nodes=[("literal", [], str(operands[0])), ("literal", [], str(operands[1])),
                                  (item.operation, [1, 0], None if item.raw is None else str(item.raw))],
                           inputs={"0": item.before.source(item.statistic), "1": item.after.source(item.statistic)})
        reason = (between if item.holds else f"{between} is undefined" if item.raw is None
                  else f"{between} is {format(item.raw.normalize(), 'f')}")
        yield Claim(item.start, item.end, name, item.operation, item.written,
                    None if item.raw is None else str(item.raw), V if item.holds else C, reason, key)


def derived_claims(text,sources,tables,graphs):
    from .numeric_grounding_claims import Claim,V,U

    yield from _model_changes(text, sources, graphs)
    if "=" in text:
        yield from _display_equations(text)
        yield from _repeated_events(text,tables)
    if any(k in text for k in "×*−-%"):
        yield from _profiles(text,sources)
    if "−" in text or "-" in text:
        yield from _arithmetic(text,sources,tables,graphs)
    cells = list(_denominators(text,tables)) if "/" in text else []
    yield from cells
    if len(tables)>1 and "/" in text and "=" in text:
        indexed = [(ref["sha256"],data) for ref,data in tables if isinstance(data,dict)]
        links = _frequency_links(text,indexed)
        for token in _REPLY_NUMBER.finditer(text):
            if token.start() in links and not any(c.start == token.start() for c in cells):
                path,ratio = links[token.start()]
                if text[token.end():].lstrip().startswith("%"):
                    ratio *= 100
                if _matches_number(ratio,token["number"]):
                    yield Claim(*token.span(),"frequency","share",token["number"],str(ratio),V,
                                "One complete cell and its own population",path)
    paired = [(ref,table) for ref,table in tables if any(
        "confidence_interval" in row for row in _records(table,"results"))]
    if len(paired)==1:
        yield from _paired_claims(text,*paired[0])
    if "/" not in text:
        return
    for ref,table in tables:
        if not isinstance(table,dict) or not table.get("filters") or not table.get("frequency_weight"):
            continue
        for match in re.finditer(rf"{_COUNT}\s*/\s*(?P<den>{_COUNT})\s*=",text):
            if (int(match["den"].replace(",",""))==table.get("weighted_count") and re.search(
                    r"(?:in the file|entire|whole|overall|全部|总体)",text[max(0,match.start()-200):match.start()],re.I)):
                yield Claim(*match.span("den"),"population","denominator",match["den"],None,U,
                            "Filtered weights do not establish the population total",ref["sha256"])


_CELL_SHARE = re.compile(rf"(?<![\d.,])(?P<num>{_COUNT})\s*/\s*(?P<den>{_COUNT})\s*=\s*[* ]*"
                         r"(?P<value>\d{0,3}\.\d{1,16})(?!\d)(?P<percent>\s*[%％])?")


def _denominators(text, tables):
    from .numeric_grounding_claims import Claim,C,V,U

    for match in _CELL_SHARE.finditer(text):
        before = text[max(text.rfind("\n",0,match.start())+1,match.start()-180):match.start()].casefold()
        joint = re.search(r"\bjoint (?:probability|share|proportion)\b|联合概率",before)
        conditional = re.search(r"\bconditional (?:probability|share|proportion)\b|条件概率",before)
        if bool(joint)==bool(conditional):
            continue
        cells = []
        for ref,table in tables:
            if not _frequency_counts(table) or not table.get("group_by"):
                continue
            for part in table["groups"]:
                for row in _records(part,"frequencies"):
                    if row["variable"] == table["group_by"]:
                        continue
                    if all(re.search(rf"(?<!\w){re.escape(str(label).casefold())}(?!\w)",before)
                           for label in (part["value"],row["value"])):
                        total = table["filtered_row_count"]
                        if conditional:
                            event, sep, given = before.rpartition(" given ")
                            if not sep:
                                event, sep, given = before.rpartition("|")
                            group, value = str(part["value"]).casefold(), str(row["value"]).casefold()
                            if not sep or group==value:
                                continue
                            if group in given and value in event and value not in given:
                                total = part["filtered_row_count"]
                            elif value in given and group in event and group not in given:
                                total = sum(r["count"] for g in table["groups"] for r in _records(g,"frequencies")
                                            if r["variable"]==row["variable"] and r["value"]==row["value"])
                            else:
                                continue
                        cells.append((row["count"], total, f"{ref['sha256']}/{part['value']}/{row['variable']}/{row['value']}"))
        if len(cells)!=1:
            yield Claim(*match.span("den"),"population","denominator",match["den"],None,U,
                        "Need one named cell and its own denominator")
            continue
        count,total,path = cells[0]
        for key,role,value in (("num","numerator",count),("den","denominator",total),
                               ("value","joint probability" if joint else "conditional probability",Decimal(count)*(100 if match["percent"] else 1)/total)):
            correct = (int(match[key].replace(",",""))==value if key!="value" else _matches_number(value,match[key]))
            yield Claim(*match.span(key),"frequency",role,match[key],str(value),V if correct else C,
                        "Match event and population in the same table",path)


_EQUATION = re.compile(
    r"(?m)^\s*(?P<expr>[0-9., −+*/×÷^()\-]{3,180})\s*=\s*(?P<value>[+−-]?\d+(?:\.\d+)?)\s*[。.]?\s*$")


def _display_equations(text):
    """Check arithmetic consistency only. The source and interpretation still require evidence."""
    from .numeric_grounding import evaluate, CalculationError
    from .numeric_grounding_claims import Claim,C

    for match in _EQUATION.finditer(text):
        expression = match["expr"].strip().translate(str.maketrans("×÷−","*/-"))
        if not re.search(r"\d\s*[+*/^-]",expression) or "," in expression:
            continue
        try:
            value,_ = evaluate(expression)
        except (CalculationError,ArithmeticError,ValueError):
            continue
        raw = Decimal(f"{value:.15g}")
        if not _matches_number(raw,match["value"]):
            yield Claim(*match.span("value"),"calculation","display",match["value"],str(raw),C,
                        "Displayed arithmetic does not reproduce the result","display.v1")


_REPEATS = {"two":2,"three":3,"four":4,"five":5}
_REPEATED_EVENT = re.compile(
    rf"\bP\(\s*(?P<n>{'|'.join(_REPEATS)}|[2-9]|[1-9]\d)\s+(?P<event>[\w-]+)\s*\)\s*=\s*"
    rf"(?P<value>{_RATIO})(?!\d|\s*[%％])",re.I)


def _repeated_events(text,tables):
    from .numeric_grounding_claims import Claim,C,U,V

    for match in _REPEATED_EVENT.finditer(text):
        event = match["event"].casefold()
        before = text[max(text.rfind("\n",0,match.start())+1,match.start()-180):match.start()]
        n = _REPEATS.get(match["n"].lower()) or int(match["n"])
        options = []
        weighted = bool(re.search(r"\b(?:frequency[ -])?weighted\b", before, re.I))
        for ref,table in tables:
            if weighted:
                if not isinstance(table,dict) or not (total := weighted_source_total(table)):
                    continue
            elif counts := _frequency_counts(table):
                total = counts[0]
            else:
                continue
            totals = Counter()
            for group in table.get("groups",[table]):
                for row in _records(group,"frequencies"):
                    if row["variable"]!=table.get("group_by") and str(row["value"]).casefold()==event:
                        totals[row["variable"]] += row["count"]
            for field,count in totals.items():
                options.append(((Decimal(count)/total)**n,f"{ref['sha256']}/{field}/{event}/{total}"))
        assumption = re.search(r"\b(?:with|assuming|under)\s+(?:independent|i\.?i\.?d\.?)\s+(?:draws|trials|sampling)\b",before,re.I)
        if len(options)!=1 or not assumption or re.search(r"\b(?:not|without|unequal|dependent)\b",before,re.I):
            yield Claim(*match.span("value"),event,"repeated event",match["value"],None,U,
                        "Need one event frequency and independent draws with a common probability")
        else:
            expected,source = options[0]
            yield Claim(*match.span("value"),event,"repeated event",match["value"],str(expected),
                        V if _matches_number(expected,match["value"]) else C,
                        "Repeated draws from the same distribution",source)
