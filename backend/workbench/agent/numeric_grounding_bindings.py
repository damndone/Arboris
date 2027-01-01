"""Resolve named effects and tests in a bounded reply against the delivered result rows."""
from __future__ import annotations

import math
import operator
import re
import sys
from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from typing import NamedTuple

from ..contracts.model.result_versions import legacy_probabilities
from ..contracts.model.presentation import comparison_probability
from ..report_view_model import DEFAULT_SIGNIFICANCE_LEVELS
from .bounds import listed
from .numeric_grounding import (
    _REPLY_NUMBER, _reply_value, _rounds_to, CHECK_MESSAGE_NAME, UNVERIFIED_SUMMARY_NAME,
)
from .numeric_grounding_claims import C, U, V, Claim
from .numeric_grounding_comparisons import _BETWEEN, _COMPARISON, _STATISTIC, _TESTS, _terms_compared
from .numeric_grounding_inference import (
    ACCEPT, DECISION, DIRECTION, INTERVAL, RUN, explicit_subject, predicate, run_targets, unsupported_null,
)
from .numeric_grounding_prose import _NOT_THE_SUBJECT, _PRODUCT, heads_a_model, sentence_at
from .numeric_grounding_rows import _ADJUSTED, _NAMES, _heading_role, _held_as, _role_of, reported_together, Reported
from .numeric_grounding_terms import _as_written, _named_term, _table_rows, context_packet, named_terms, term_positions

_SCOPE = ("operation_record_id","run_id","operation_id","artifact_id","model_id","method","test_id")
_EFFECT = {"estimate","std_error","ci_lower","ci_upper","p_value","statistic"}
_UNIT = re.compile(r"[\s*]*(percentage[ -]points?\b|个百分点|pp\b|percent\b|[%％])",re.I)
_LEVEL = re.compile(r"[\s*]*(?:[%％]|percent\b)?\s*(?:的\s*)?(?:significance\s+)?(?:level\b|(?:显著性)?水平)",re.I)
_RULE = re.compile(
    r"\b(?:if|whenever|when|assuming|suppose|example|rule|threshold|criterion|cutoff)\b|如果|假如|若|例如|当|判定标准|阈值"
    r"|^\s*(?:significance|显著性)[：:]|^\s*\*{1,3}\s+p\s*[<≤]",re.I)
_SIGNIFICANT = re.compile(
    r"(?:(?P<no>\bnot\s+|\bnon[- ]?|\bin|并不|并未|不|未|没|无)\s*)?"
    r"(?:statistically\s+significant\b|\bsignificant(?:ly(?=\s+(?:positive|negative)))?\b|(?:具?有)?统计学(?:意义|显著性)|(?:统计上|统计学上)?显著(?!性|更|高于|低于))",re.I)
_LINK = re.compile(r"[\s`*]*(?:(?:的\s*)?(?:估计值?|系数|coefficient|estimate)\s*)?(?:[=:：≈]|为|是|is|was)[\s`*]*$",re.I)
_PLAIN_P = re.compile(r"(?<![a-z0-9_])p(?:\s*值|[- ]?value)?[\s*`]*(?:=|≈|:|：|is|was|为|是|约为|约)?[\s*`]*$",re.I)
_ADJUSTED_KEY = re.compile("adj|correct|holm|bonferroni|fdr|sidak|tukey",re.I)


class Result(NamedTuple):
    names: frozenset
    owner: frozenset
    source: str
    fields: dict
    unit: str
    rounded: bool
    predictors: frozenset = frozenset()
    truncated: bool | None = None
    run: str | None = None
    coverage: Decimal | None = None


def _results(data, source, owner=frozenset(), key="", rounded=False, run=None, coverage=None):
    if isinstance(data,list):
        for i,child in enumerate(data):
            yield from _results(child,f"{source}/{i}",owner,rounded=rounded,run=run,coverage=coverage)
        return
    if not isinstance(data,Mapping) or data.get("status") in ("failed","blocked","unverified","cancelled","denied"):
        return
    receipt = data.get("evidence_ref")
    meta = receipt if isinstance(receipt,Mapping) else {}
    scope = [v for k in _SCOPE if isinstance(v:=data.get(k,meta.get(k)),str) and v]
    run = data.get("run_id", meta.get("run_id", run))
    if (run is not None and not isinstance(run, str)) or meta.get("run_id", run) != run:
        return
    ci = data.get("confidence_interval") if isinstance(data.get("confidence_interval"), Mapping) else {}
    level = ci.get("level", data.get("confidence_level", data.get("level") if key == "confidence_interval" else None))
    if type(level) in (float, int) and 0 < level < 1:
        coverage = Decimal(str(level))
    if scope:
        owner = owner.union(scope)
        source += "/" + "/".join(scope)
    rounded = rounded or legacy_probabilities(data) or data.get("rounded_probability") is True
    fields = {}
    for k,v in data.items():
        if v is not None and type(v) not in (int,float):
            continue
        role = _role_of(str(k))
        if role in _EFFECT:
            if role=="p_value" and _ADJUSTED_KEY.search(str(k)):
                role = "adjusted_p"
            values = fields.setdefault(role,[])
            if type(v) in (int,float) and math.isfinite(v):
                values.append(Decimal(str(v)))
    if "log_p_value" in data and isinstance(exact := comparison_probability(data), Decimal):
        fields["p_value"] = [exact]
    if fields:
        names = {v for k in (*_NAMES,"test","coefficient_term") if isinstance(v:=data.get(k),str) and v}
        if not names and "/coefficients/" in source and key:
            names.add(key)
        yield Result(frozenset(names),owner,source,fields,str(data.get("unit","")).lower(),rounded,run=run,coverage=coverage)
    for k,child in data.items():
        if isinstance(child,(list,Mapping)):
            children = _results(child,f"{source}/{k}",owner,str(k),rounded,run,coverage)
            if k!="coefficients":
                yield from children
                continue
            entries = list(children)
            xs = data.get("predictors",data.get("x_columns"))
            terms = frozenset(x for x in xs if isinstance(x,str)) if isinstance(xs,list) else frozenset()
            included = terms.union(*(e.names for e in entries))
            truncated = bool(data.get("predictors_omitted")) if isinstance(xs,list) else None
            for entry in entries:
                yield entry._replace(predictors=included,truncated=truncated)


def _visible(sources):
    for i,(message,packet) in enumerate(sources):
        if message.get("role") not in ("system","tool") or message.get("name") in (CHECK_MESSAGE_NAME,UNVERIFIED_SUMMARY_NAME):
            continue
        if packet is None and message.get("name")=="workbench_context":
            packet = context_packet(message.get("content"))
        if isinstance(packet,dict) and packet.get("ok") is True:
            packet = packet.get("output",packet)
        yield from _results(packet,str(i))


def _unit(text,end):
    match = _UNIT.match(text,end)
    if match:
        return "percent" if match[1].lower() in ("percent","%","％") else "points"


def _equal_probability(actual, scale, quantum, shown):
    if shown in (0,scale):
        return shown==scale and actual==1
    return _rounds_to(actual*scale,quantum,shown)


def _matches(row, token, text, inherited=None):
    unit = _unit(text,token.start+len(token.text))
    if token.role=="p_value":
        if unit=="points":
            return False
    else:
        unit = unit or inherited
        if unit=="points" and row.unit in ("percent","relative_change","growth_rate","probability"):
            return False
        if unit=="percent" and row.unit in ("probability_difference","percentage_points"):
            return False
    scale = 100 if unit and row.unit not in ("percent","percentage_points") else 1
    quantum = Decimal(1).scaleb(token.value.as_tuple().exponent)
    if token.role=="p_value":
        return any(_equal_probability(v,scale,quantum,token.value) for v in row.fields.get(token.role,()))
    return any(_rounds_to(value*scale,quantum,token.value)
               for field in _held_as(token.role) for value in row.fields.get(field,()))


def _assertion(start,word,name,role,status,reason,rows,expected=None):
    refs = sorted({r.source for r in rows})
    return Claim(start,start+len(word),name,role,word,expected,status,reason,listed(refs,4,separator=" | "))


def _candidates(rows, names, phrase, scopes):
    selected = named_terms(phrase,scopes)
    targets = [target for _, target in run_targets(phrase,scopes)]
    return [r for r in rows if (not names or not r.names.isdisjoint(names))
            and all(target and target == r.run for target in targets)
            and all(s in r.owner for s in selected)]


def _levels(text, left, right):
    return [m for m in _REPLY_NUMBER.finditer(text,left,right)
            if _LEVEL.match(text,m.end(),right) or re.search(r"(?:alpha|α)\s*=?\s*$",text[left:m.start()],re.I)
            or re.search(r"(?i)(?:\bat\b|在)\s*(?:the\s+)?$",text[left:m.start()]) and _unit(text,m.end())]


def _clause(text,at,terms):
    lo,hi = sentence_at(text,at)
    if re.search(r"\b(?:both|all|each)\b|均|都",text[lo:at],re.I):
        return lo,hi
    base = lo
    for join in re.finditer(r"\b(?:and|but|while|whereas)\b|而|但|同时|以及|[,，]",text[base:hi],re.I):
        start,end = base+join.start(),base+join.end()
        if not named_terms(text[lo:start],terms) and (_levels(text,lo,start) or RUN.search(text,lo,start)):
            continue
        value = _REPLY_NUMBER.search(text,end,hi)
        if named_terms(text[end:value.start() if value else hi],terms) and (
                _REPLY_NUMBER.search(text,lo,start) or any(p.search(text,lo,start) for p in (_SIGNIFICANT, DECISION, DIRECTION, INTERVAL))):
            if start>at:
                return lo,start
            if end<=at:
                lo = end
    return lo,hi


def _group_term(text, start, terms):
    lo, hi = _clause(text,start,terms)
    part = text[lo:hi]
    if "|" in part:
        return _named_term(part.strip().strip("|").partition("|")[0],terms)
    named = _terms_compared(part,start-lo,terms)
    if len(named)==1:
        return next(iter(named))


def _named_groups(text, terms):
    found = set()
    for group in reported_together(text):
        if not group or not all(t.role in _EFFECT or t.role=="bracketed" for t in group):
            continue
        first = group[0]
        term = _group_term(text,first.start,terms)
        if not term and len(group)>1 and first.role=="estimate":
            lo,_ = _clause(text,first.start,terms)
            heading = re.fullmatch(r"[\s`*]*([^\W\d]\w*)[\s`*]*[:：]\s*",text[lo:first.start])
            if heading and not _STATISTIC.fullmatch(heading[1]):
                term = heading[1]
        if term and (len(group)>1 or first.named or first.role.startswith("ci_")):
            found.update(t.start for t in group)
            yield term, group
    for match in _REPLY_NUMBER.finditer(text):
        if match.start() in found or "|" in text[text.rfind("\n",0,match.start())+1:match.start()]:
            continue
        low,_ = sentence_at(text,match.start())
        before = text[low:match.start()]
        places = term_positions(before,terms)
        if not places:
            continue
        start,term = places[-1]
        ending = before[start+len(term):]
        if _LINK.fullmatch(ending) and _group_term(text,match.start(),terms)==term:
            value = _reply_value(match)
            if value is not None:
                yield term,[Reported("estimate",match["number"],match.start(),value,True)]


def _listed_claims(text,rows,terms,scopes,occupied):
    role = target = None
    end = 0
    predictors = frozenset().union(*(r.predictors for r in rows))
    for line in re.finditer(r"(?m)^(.+?)[：:][ \t*`]*(.*)$",text):
        if text[end:line.start()].strip():
            role = None
        end = line.end()
        label = line[1]
        if not line[2]:
            role = _heading_role(label)
            target = _named_term(label,terms)
            candidates = _candidates(rows,{target},label,scopes)
            continue
        if role not in _EFFECT or not target:
            continue
        variable = named_terms(label,predictors)
        if not variable and (word:=re.search(r"([^\W\d]\w*)[\s*`]*$",label)):
            variable = [word[1]]
        number = _REPLY_NUMBER.match(text,line.start(2))
        if len(variable)!=1 or not heads_a_model(label,variable[0]) or not number or number.start() in occupied:
            continue
        control = variable[0]
        prefix = _NOT_THE_SUBJECT.search(label,0,label.find(control))
        include = not (prefix and prefix["excluded"])
        possible = [r for r in candidates if (control in r.predictors)==include]
        value = _reply_value(number)
        if value is None:
            continue
        token = Reported(role,number["number"],number.start(),value,True)
        if any(r.truncated and control not in r.predictors for r in candidates):
            yield _assertion(token.start,token.text,target,role,U,
                             f"Check the full predictor list for {control}.",candidates)
        elif not any(_matches(r,token,text) for r in possible):
            yield _assertion(token.start,token.text,target,role,C if possible else U,
                             f"Check the {role.replace('_',' ')} of {target} in the specified model.",possible)
        elif include or all(r.truncated is False for r in possible):
            yield _assertion(token.start,token.text,target,role,V,"Verified in the specified model",possible)


def _row_claims(text, rows, terms, scopes, anchors, occupied):
    if "\n" in text:
        yield from _listed_claims(text,rows,terms,scopes,occupied)
    for term,group in _named_groups(text,terms):
        first = group[0]
        if first.role=="p_value" and len(group)==1:
            continue
        lo,hi = _clause(text,first.start,terms)
        choices = _candidates(rows,{term},text[lo:hi],scopes)
        same = choices
        unit = _unit(text,first.start+len(first.text)) if first.role=="estimate" else None
        for token in group:
            if token.start in occupied:
                continue
            matches = [row for row in same if _matches(row,token,text,unit)]
            if matches:
                same = matches
                yield _assertion(token.start,token.text,term,token.role,V,"Same named result row",same)
            else:
                values = {v for r in same for role in _held_as(token.role) for v in r.fields.get(role,())}
                field = token.role.replace("_"," ")
                detail = f" Check {term} in the same fit and use its recorded units."
                if len(values)==1:
                    detail = f" The recorded {field} is {next(iter(values))}." + detail
                yield _assertion(token.start,token.text,term,token.role,C if values else U,
                                 f"Cannot match the {field} for {term}." + detail,same)
                break
        else:
            if any(t.role=="estimate" for t in group):
                anchors[lo,term] = same
                end = first.start+len(first.text)
                mark = re.match(r"\*{1,3}(?![\w*])",text[end:])
                if mark and not text[lo:first.start].count("*"):
                    limit = Decimal(str(DEFAULT_SIGNIFICANCE_LEVELS[mark[0]]))
                    yield _p_claim(text,end,mark[0],{term},same,"p_value",operator.lt,limit,None,level=True)


def _test(before, table):
    relation = _COMPARISON.search(before)
    if relation:
        hits = list(_STATISTIC.finditer(before,0,relation.start()))
        if not table:
            if not hits or hits[-1].lastgroup!="p_value":
                return
            link = _BETWEEN.fullmatch(before,hits[-1].end(),relation.start())
            if not link or link["change"]:
                return
        return _TESTS.get((relation.lastgroup,bool(relation["denied"])))
    if table or _PLAIN_P.search(before):
        return _rounds_to


def _p_rows(rows,names,phrase,scopes,anchors,lo):
    choices = _candidates(rows,names,phrase,scopes)
    if len(names)==1:
        selected = anchors.get((lo,next(iter(names))))
        if selected:
            choices = [r for r in choices if r in selected]
    return choices


def _p_claim(text,start,word,names,choices,role,relation,limit,unit,*,level=False):
    field = ", ".join(sorted(names)) or "test"
    values = {v for r in choices for v in r.fields.get(role,()) if 0 <= v <= 1}
    expected = str(next(iter(values))) if len(values)==1 else None
    title = "adjusted p" if role=="adjusted_p" else "p"
    scale = 100 if unit=="percent" else 1
    if not values or any(not r.fields.get(role) for r in choices) or not relation or unit=="points" or limit is None:
        status, reason = U, f"Name the test and significance level for {field}. Use a reported {title} value."
    elif not 0 <= limit <= scale:
        status, reason = C, "A probability must be between zero and one, or 0% and 100%."
    elif 0 in values and limit <= Decimal.from_float(sys.float_info.min)*scale:
        status,reason = U,f"A stored zero can reflect numerical underflow. Check the log probability for {field}."
    elif any(r.rounded and role=="p_value" and v==round(v,6) and (
            abs(v*scale-limit) <= Decimal("5e-7")*scale if relation!=_rounds_to else limit==0)
            for r in choices for v in r.fields.get(role,())):
        status,reason = U,f"The stored {title} for {field} is rounded. Report a supported bound or refit to compare this cutoff."
    else:
        if relation==_rounds_to:
            quantum = Decimal(1).scaleb(limit.as_tuple().exponent)
            outcomes = {_equal_probability(v,scale,quantum,limit) for v in values}
        else:
            outcomes = {relation(v*scale,limit) for v in values}
        if outcomes=={True}:
            status,reason = V,"Verified against the recorded test results"
        elif outcomes=={False}:
            status = C
            reason = f"Check {field} against its recorded {title}" + (f" = {expected}" if expected else " values")
        else:
            status,reason = U,f"Specify which result for {field}. The reported {title} values differ."
    return _assertion(start,word,field,"significance" if level else title,status,reason,choices,expected)


def _test_claims(text,rows,terms,scopes,anchors,occupied):
    headers = {start:(item.cells[0],col) for item in _table_rows(text)
               for start,col in zip(item.starts,item.columns) if col=="p_value"}
    labels = set(terms)
    for match in _REPLY_NUMBER.finditer(text):
        if match.start() in occupied:
            continue
        lo,hi = _clause(text,match.start(),labels)
        phrase = text[lo:hi]
        before = text[lo:match.start()]
        header = headers.get(match.start()-len(before.rsplit("|",1)[-1].lstrip())) if "|" in before else None
        relation = _test(before,header)
        if not relation or _RULE.search(before) or re.match(r"\s*(?:means\b|implies\b|is (?:the )?(?:significance )?(?:criterion|threshold|cutoff)\b|表示|意味着)",text[match.end():],re.I):
            continue
        if not rows and re.search(r"水平检验|significance\s+level",before,re.I):
            continue
        if header:
            names = set(named_terms(header[0],labels))
        else:
            names = _terms_compared(phrase,match.start()-lo,labels)
        adjusted = _ADJUSTED.search(before[-56:])
        role = "adjusted_p" if adjusted else "p_value"
        applicable = [r for r in rows if role in r.fields or names and not r.names.isdisjoint(names)]
        choices = _p_rows(applicable,names,phrase,scopes,anchors,lo)
        if relation==_rounds_to and not names and len(choices)!=1:
            continue
        if relation==_rounds_to and adjusted and not any(role in r.fields for r in rows) and not names:
            continue
        yield _p_claim(text,match.start(),match["number"],names,choices,role,relation,
                       _reply_value(match),_unit(text,match.end()))
    for pattern in (_SIGNIFICANT, DECISION, ACCEPT):
        for match in pattern.finditer(text):
            claim = _decision(match,text,rows,labels,scopes,anchors)
            if claim is not None:
                yield claim


def _is_rule(phrase, position):
    intro = re.sub(r"\bwhen\s+tested\b|[%％]\s+threshold\b", "", str(phrase)[:position], flags=re.I)
    return _RULE.search(intro) or re.match(r"\s*(?:if\b|若|如果)",phrase[position:],re.I)


def _decision(match,text,rows,labels,scopes,anchors):
    lo,hi = _clause(text,match.start(),labels)
    phrase = text[lo:hi]
    if _is_rule(phrase,match.start()-lo) or re.match(r"\s*(?:if\b|若|如果)", text[match.end():hi], re.I):
        return
    split = r"[,，]|\bbut\b|但"
    left = max((lo+m.end() for m in re.finditer(split,text[lo:match.start()])),default=lo)
    right = re.search(split,text[match.end():hi])
    right = match.end()+right.start() if right else hi
    levels = _levels(text,left,right)
    if not levels and left > lo and not any(p.search(text,lo,left) for p in (_SIGNIFICANT,DECISION)):
        levels = _levels(text,lo,left)
    names = _terms_compared(phrase,match.start()-lo,labels)
    if left>lo and (local := named_terms(text[left:right],labels)):
        names = set(local)
    choices = _p_rows([r for r in rows if "p_value" in r.fields],names,phrase,scopes,anchors,lo)
    if not names and explicit_subject(phrase):
        choices = []
    if match.re is ACCEPT:
        if re.search(r"(?:\bnot\s+|不|未)$", text[lo:match.start()], re.I):
            return
        return _assertion(match.start(),match[0],", ".join(sorted(names)),"decision",C,
                          "A failure to reject is not evidence that the null is true. Report the test and level.",choices)
    if match.re is not DECISION and not levels and not names and not re.search(r"(?i)\b(?:is|was|are|were)\b|统计|显著\s*$",phrase):
        return
    role = "decision" if match.re is DECISION else "significance"
    if role == "decision" and unsupported_null(phrase):
        return _assertion(match.start(),match[0],", ".join(sorted(names)),role,U,
                          "Show a matching test for the stated null. A test against zero cannot replace it.",choices)
    compare = operator.ge if match["no"] else operator.lt
    if not levels:
        cutoffs = [(Decimal(str(v)),None) for v in DEFAULT_SIGNIFICANCE_LEVELS.values()]
    else:
        cutoffs = [(_reply_value(m),_unit(text,m.end())) for m in levels]
    tests = [_p_claim(text,match.start(),match[0],names,choices,"p_value",compare,limit,unit,level=True)
             for limit,unit in cutoffs]
    if not levels and len({t.status for t in tests})>1:
        return _assertion(match.start(),match[0],tests[0].field,role,U,
                         "Specify the significance level. The conclusion depends on the cutoff.",choices)
    claim = next((t for t in tests if t.status!=V),tests[0])
    return replace(claim,role=role)


def _interpretations(text,rows,terms,scopes,anchors):
    for pattern in (DIRECTION, INTERVAL):
        for match in pattern.finditer(text):
            lo, hi = _clause(text,match.start(),terms)
            phrase = text[lo:hi]
            if _is_rule(phrase,match.start()-lo):
                continue
            names = _terms_compared(phrase,match.start()-lo,terms)
            check = predicate(match, phrase, names)
            if not check:
                continue
            role, applies, reason = check
            choices = _p_rows(rows,names,phrase,scopes,anchors,lo)
            if not names:
                key = "estimate" if role == "direction" else "ci_lower"
                choices = [] if explicit_subject(phrase) else [r for r in choices if key in r.fields]
            if role == "direction":
                value = _REPLY_NUMBER.search(text,match.end(),hi)
                if value and re.fullmatch(r"\s*[(（]\s*",text[match.end():value.start()]) and not _unit(text,value.end()):
                    number = _reply_value(value)
                    if number is not None:
                        token = Reported("estimate",value["number"],value.start(),number,True)
                        choices = [r for r in choices if _matches(r,token,text)]
            outcomes = {applies(row) for row in choices}
            status = V if outcomes == {True} else C if outcomes == {False} else U
            yield _assertion(match.start(),match[0],", ".join(sorted(names)) or "effect",role,status,
                             "Verified against the same result" if status == V else reason,choices)


def binding_claims(text,sources,claims):
    occupied = {c.start for c in claims}
    signals = (_SIGNIFICANT, DECISION, ACCEPT, DIRECTION, INTERVAL, RUN)
    if not _REPLY_NUMBER.search(text) and not any(p.search(text) for p in signals):
        return
    if sum(1 for pattern in signals for _ in pattern.finditer(text)) > 512:
        yield Claim(0,0,"","answer","",None,U,"Too many interpretations to verify. Split the report.")
        return
    rows = list(_visible(sources))
    terms = {term for r in rows for term in r.names}
    aliases = {name.capitalize():name for name in terms if len(name)>1 and name.islower()
               and name.capitalize() not in terms and name.capitalize() in text}
    if aliases:
        rows = [r._replace(names=r.names.union(k for k,v in aliases.items() if v in r.names)) for r in rows]
        terms.update(aliases)
    join = rf"[ \t`]*{_PRODUCT}[ \t`]*"
    for term in sorted((t for t in terms if ":" in t),key=len,reverse=True):
        parts = term.split(":")
        if all(parts) and all(part in text for part in parts):
            pattern = join.join(_as_written(part) for part in parts)
            text = re.sub(pattern,lambda m: term.ljust(len(m[0])),text)
    scopes = {owner for r in rows for owner in r.owner}
    ids = {r.run for r in rows if r.run}
    for match, target in run_targets(text, ids):
        linked = [r for r in rows if target and r.run == target]
        yield _assertion(match.start("id"), match["id"], "run", "run", V if linked else U,
                         "Verified run" if linked else "Name one visible run with its full identifier.", linked)
    anchors = {}
    if terms:
        for claim in _row_claims(text,rows,terms,scopes,anchors,occupied):
            occupied.add(claim.start)
            yield claim
    yield from _test_claims(text,rows,terms,scopes,anchors,occupied)
    yield from _interpretations(text,rows,terms,scopes,anchors)
