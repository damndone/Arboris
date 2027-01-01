"""Bind explicit statistical assertions to policy-filtered receipts in this request."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from decimal import Decimal

from ..services.manual_report_text import VALUE_MARKER, CITATION_MARKER, resolve, render_values
from ..services.statistic_evidence import ALIASES, COUNTS, RATES, PUBLIC_STATISTICS, claims_enabled, role_name, statistics
from .numeric_grounding import _REPLY_NUMBER, _reply_value, _rounds_to, published_artifacts
from .result_payloads import numeric_sources

V, C, U = "VERIFIED", "CONTRADICTED", "INSUFFICIENT_EVIDENCE"
_UNIT = re.compile(r"[^\S\r\n]*(%|％|percent(?:age points?)?|pp\b|个百分点|‰)", re.I)
_COVERAGE = re.compile(r"\s*[%％]\s*\**(?:CI\b|置信|confidence|credible)", re.I)
_OBJECT = re.compile(r"\b(?:report|give|show|calculate|what is|estimate|provide)\s+(?:the\s+)?"
                     r"(?P<role>[a-z][a-z -]{0,55})\s+(?:of|for)\s+(?P<field>[^\W\d][\w.-]{0,79})",re.I)
_LINK = re.compile(r"[\s*:：=≈|，,()]*(?:is|equals?|was|为|是|约为)?\s*(?:exactly|精确为)?[\s*:：=≈|]*$", re.I)
_INFERENCE = r"[\s.。；;，,]*(?:(?:this|that|it|which|therefore|thus|这|因此|这就)\s*)?"
_PROOF = r"(?:proves?|establish(?:es)?|demonstrates?|confirms?|证明|证实|足以说明)\s*(?:that\s+)?"
_EQ = r"(?:equality|equivalence|(?:the )?(?:means|groups|effects) are (?:equal|identical)|(?:the )?null is true|相等|等价|原假设成立)"
_EQUIVALENCE = re.compile(_INFERENCE + rf"(?P<assertion>{_PROOF}{_EQ})",re.I)
_CAUSAL = re.compile(_INFERENCE + rf"(?P<assertion>{_PROOF}(?:causality|causation|a causal effect|因果关系))",re.I)
_NAMES = {"estimate","mean","median","variance","sum","minimum","maximum","p value","standard error",
          "standard deviation","correlation","slope","intercept","t statistic","margin of error",
          "percentage points", "ratio", "difference", "mean difference", "confidence level", "bound", "quartile",
          "statistic","error","adjusted p value","range","degrees of freedom","p value","change","variation"} | COUNTS | RATES


@dataclass(frozen=True)
class Claim:
    start: int
    end: int
    field: str
    role: str
    observed: str
    expected: str | None
    status: str
    reason: str
    source: str = ""
    edit: tuple[int, int, str] | None = None
    ambiguous: bool = False

    @property
    def claim_id(self):
        return f"{self.start}:{self.end}:{self.role}"


@dataclass(frozen=True)
class Review:
    text: str
    claims: tuple
    missing: tuple = ()
    graphs: dict = field(default_factory=dict)


def receipts(sources):
    visible = {}
    for msg, packet in reversed(sources):
        if msg.get("role") == "user" and not msg.get("name"):
            break
        if msg.get("role")=="tool" and msg.get("name")=="inspect_operation_artifact":
            output = packet.get("output") if isinstance(packet,dict) and packet.get("ok") is True else None
            item = output.get("artifact_evidence") if isinstance(output,dict) and not output.get("selection") else None
            if isinstance(item,dict) and item.get("available") is True and item.get("status")=="complete":
                ref = item.get("evidence_ref")
                if (isinstance(ref,dict) and ref.get("operation_record_id") and ref.get("artifact_id")
                        and ref.get("artifact_type") in {s[1] for s in PUBLIC_STATISTICS} and ref.get("sha256")):
                    key = ref["operation_record_id"],ref["artifact_id"]
                    if visible.setdefault(key,(ref,item.get("result"))) != (ref,item.get("result")):
                        visible[key] = None
            continue
        for operation, kind in PUBLIC_STATISTICS:
            for ref, result in published_artifacts(msg, operation, kind, require_digest=True, with_ref=True):
                key = ref["operation_record_id"],ref["artifact_id"]
                if visible.setdefault(key,(ref,result)) != (ref,result):
                    visible[key] = None
    return list(visible.values())


def _word(text, name):
    return re.search(rf"(?<![a-zA-Z0-9_]){re.escape(name)}(?![a-zA-Z0-9_])",text,re.I)


def _requirements(question, roles):
    for match in _OBJECT.finditer(question):
        role = match["role"].lower()
        name = match["field"].rstrip(".")
        if name.lower() in {"the","a","an","each","this","that","these","those","all","our","my","your"}:
            continue
        if " and " not in role and (role in roles or any(_word(role,k) for k in roles)):
            yield name, role_name(role)


_MODIFIER = re.compile(r"(?:(?<!\w)(?:unweighted|weighted|adjusted|unadjusted|pooled|partial|conditional|"
                       r"marginal|geometric|population|standardized|group|trimmed|log)[ -]+|加权|调整后|几何|合并|分组)$",re.I)


def _column_labels(text, fields, roles):
    header, last = [], -1
    if "|" not in text:
        return
    for line in re.finditer(r"(?m)^[ \t]*\|[^\n]*",text):
        if line.start()!=last+1:
            header = []
        last = line.end()
        cells = list(re.finditer(r"(?<=\|)[^|]+",line[0]))
        words = [c[0].strip(" *\t\r") for c in cells]
        if not words or len(words)>32:
            header = []
            continue
        if all(re.fullmatch(r":?-+:?",s) for s in words):
            continue
        if not any(_REPLY_NUMBER.search(s) for s in words):
            header = words
            continue
        if len(header)!=len(words):
            continue
        name = header[0] if words[0].lower() in ("value","值") else words[0]
        if name not in fields:
            continue
        for label,cell in zip(header[1:],cells[1:]):
            if label.lower() in roles and (number:=_REPLY_NUMBER.search(cell[0])):
                yield line.start()+cell.start()+number.start(), (name,role_name(label))


def _labels(prefix, fields, roles):
    plain = prefix.strip(" *\t|").replace(chr(96),"").lower()
    names = [s for s in fields if _word(plain,s)]
    if len(names) != 1:
        return
    for role in roles:
        found = _word(plain,role)
        if found:
            tail = plain[found.end():].replace(names[0].lower(),"")
            if _LINK.fullmatch(re.sub(r"^\s*(?:of|for)\s+","",tail)):
                modifier = _MODIFIER.search(plain,0,found.start())
                return names[0], (modifier[0] if modifier else "")+role_name(role)
            return


def _direct(text, question, facts, disable):
    index = {}
    for stat in facts.values():
        index.setdefault((stat.field,stat.role), []).append(stat)
    roles = sorted(_NAMES | set(ALIASES) | {key[1] for key in index}, key=lambda s:(-len(s),s))
    required = set(_requirements(question, roles)) if facts or _REPLY_NUMBER.search(text) else set()
    roles = sorted(set(roles) | {key[1] for key in required}, key=lambda s:(-len(s),s))
    fields = {name for name, _ in set(index)|required}
    if not fields:
        return (), ()
    claims = []
    seen = set()
    columns = dict(_column_labels(text,fields,roles))
    for match in _REPLY_NUMBER.finditer(text):
        start, end = match.span()
        prefix = text[max(text.rfind("\n",0,start)+1,start-180):start]
        labels = columns.get(start) or _labels(prefix,fields,roles)
        if not labels:
            continue
        field, role = labels
        if role != "confidence level" and _COVERAGE.match(text,end):
            continue
        seen.add(labels)
        observed = match["number"]
        value = _reply_value(match)
        unit = _UNIT.match(text,end)
        candidates = index.get(labels,[])
        line = text[start-len(prefix):].partition("\n")[0]
        cites = CITATION_MARKER.findall(line) if disable!="references" else []
        if cites:
            cited = resolve(cites[0],facts) if len(cites)==1 else None
            if cited and candidates and all(s.id!=cited for s in candidates):
                claims.append(Claim(start,end,field,role,observed,None,C,"Citation refers to another statistic",cited))
                continue
            candidates = [s for s in candidates if s.id==cited]
        elsewhere = re.search(r"\b(?:different|other|previous|unrelated|hypothetical|prior|another)\s+(?:sample|group|population|year|model|dataset|period)|另一(?:个|份)?(?:样本|模型|总体)",prefix,re.I)
        if elsewhere:
            candidates = []
        if re.search(r"\b(?:whole|full|entire|original|unfiltered)[ -](?:sample|population|data(?:set)?)\b|全样本|全部数据",prefix,re.I):
            candidates = [s for s in candidates if not s.source["filters"]]
        if len(candidates)!=1 or value is None:
            claims.append(Claim(start,end,field,role,observed,None,U,f"Need one cited {role} for {field}",
                                ambiguous=not (cites or elsewhere)))
            continue
        stat = candidates[0]
        expected = Decimal(str(stat.value))
        reason = "Published statistic"
        if unit:
            token = unit[1].lower()
            if token in ("％","%","percent") and (role in RATES or role.endswith((" probability"," proportion"))):
                expected *= 100
            elif role!="percentage points" or token in ("％","%","percent","‰"):
                claims.append(Claim(start,end,field,role,observed,None,U,"Unit does not match the statistic",stat.id))
                continue
        quantum = Decimal(1).scaleb(value.as_tuple().exponent)
        exact = role in COUNTS or disable=="precision" or re.search(r"\bexact(?:ly)?\b|精确",prefix,re.I)
        valid = value==expected if exact else _rounds_to(expected,quantum,value)
        edit = None
        if not valid:
            reason = "Conflicts with the published statistic"
            if (not unit and not cites and not stat.source["filters"] and (not exact or role in COUNTS) and not line[end-start+len(prefix):].strip(" *|.。，") and
                    not re.search(r"\b(?:if|other|previous|hypothetical|not|without|example|assuming)\b|假设|未调整|此前|并非",prefix,re.I)
                    and len(list(_REPLY_NUMBER.finditer(line)))==1
                    and not re.search(r"[<>≤≥/%^]|(?:per|increase|decrease|change by|about)\b",line,re.I)):
                edit = (start,end,str(stat.value))
        claims.append(Claim(start,end,field,role,observed,str(expected),V if valid else C,reason,
                            f"{stat.id}/{stat.source['receipt']['sha256']}/{stat.path}",edit))
    return claims, tuple(sorted(required-seen))


def _analyze(text, sources, disable):
    from .numeric_grounding_contrasts import derived_claims

    if not claims_enabled():
        return Review(text,())
    if len(text)>65536 or len(_REPLY_NUMBER.findall(text))>512:
        return Review(text,(Claim(0,0,"","answer","…",None,U,"Answer exceeds the verification budget"),))
    tables = receipts(sources)
    if None in tables or len(tables)>32:
        return Review(text,(Claim(0,0,"","source","…",None,U,"Conflicting or excessive result receipts"),))
    question = next((str(m.get("content","")) for m,_ in reversed(sources)
                     if m.get("role")=="user" and not m.get("name")), "")
    facts = {}
    for ref,table in tables:
        for stat in statistics(ref,table):
            if len(facts)>=512:
                return Review(text,(Claim(0,0,"","source","…",None,U,"Narrow the result selection"),))
            facts[stat.id] = stat
    claims, missing = _direct(text,question,facts,disable) if disable!="binding" else ([],())
    claims = list(claims)
    if disable != "binding":
        from .numeric_grounding_bindings import binding_claims
        claims.extend(binding_claims(text,sources,claims))
    for claim in tuple(claims):
        if claim.status!=V or claim.role not in ("p value","adjusted p value","correlation"):
            continue
        pattern = _CAUSAL if claim.role=="correlation" else _EQUIVALENCE
        statement = pattern.match(text,claim.end)
        if statement:
            claims.append(Claim(*statement.span("assertion"),claim.field,"interpretation",statement["assertion"],
                                None,C,"This statistic alone cannot establish that conclusion",claim.source))
    for match in re.finditer(r"(?i)\bp(?:[- ]?value)?\s*(?:=|<|>|≤|≥|is|为)\s*\d*\.\d+",text):
        statement = _EQUIVALENCE.match(text,match.end())
        if statement and not any(c.start==statement.start("assertion") for c in claims):
            claims.append(Claim(*statement.span("assertion"),"test","interpretation",statement["assertion"],
                                None,C,"A p-value alone cannot establish equivalence"))
    graphs = {}
    if disable!="derivations":
        claims.extend(derived_claims(text,sources,tables,graphs))
    for marker in VALUE_MARKER.finditer(text):
        entry = facts.get(resolve(marker[1],facts))
        edit = None
        if entry and disable!="references":
            literal = render_values(marker[0], {entry.id:{"value":str(entry.value)}})
            edit = (*marker.span(),literal)
        claims.append(Claim(*marker.span(),"","reference",marker[0],None,U,"Unresolved value reference",
                            entry.id if entry else "",edit))
    return Review(text,tuple(claims),missing,graphs)


def review(text, messages, *, disable=None, sources=None):
    """One bounded correction pass. Recheck the new body and preserve verified claims."""
    sources = list(numeric_sources(messages)) if sources is None else sources
    before = _analyze(text,sources,disable)
    edits = sorted((c.edit for c in before.claims if c.edit), reverse=True)
    if not edits or disable=="repair" or os.getenv("WORKBENCH_STATISTIC_REPAIR","1")=="0":
        return before
    revised, end = text, len(text)
    for lo,hi,replacement in edits:
        if hi>end:
            return before
        revised, end = str(revised)[:lo]+replacement+revised[hi:], lo
    after = _analyze(revised,sources,disable)
    if after.missing or (before.missing and not VALUE_MARKER.search(text)) or any(c.status!=V for c in after.claims):
        return before
    if len(after.claims)!=len(before.claims):
        return before
    for c in before.claims:
        if c.role!="reference" and not any(a.field==c.field and a.role==c.role and a.source==c.source and
                (c.edit or a.observed==c.observed) for a in after.claims):
            return before
        if c.role=="reference" and not any(a.source.startswith(c.source+"/") and
                a.start==c.start+sum(len(s)-(hi-lo) for lo,hi,s in edits if hi<=c.start) for a in after.claims):
            return before
    return replace(before,text=revised)


def checked_draft(text, evidence, *, disable=None):
    from .numeric_grounding import check, image_in_this_turn

    sources = list(numeric_sources(evidence))
    audit = review(text,evidence,disable="repair" if image_in_this_turn(evidence) else disable,sources=sources)
    findings = check(text,evidence,_audit=audit,_sources=sources)
    if findings:
        claims = list(audit.claims)
        for finding in findings:
            if finding.kind!="number" or finding.status:
                continue
            positions = [m for m in _REPLY_NUMBER.finditer(text) if m["number"]==finding.text]
            if len(positions)==1 and all(c.start!=positions[0].start() for c in claims):
                claims.append(Claim(*positions[0].span(),"","number",finding.text,None,U,
                                    "No unique supported derivation for this value"))
        audit = replace(audit,claims=tuple(claims))
    if text==audit.text:
        return audit, findings, findings
    remaining = check(audit.text,evidence,_sources=sources)
    if remaining:
        return replace(audit,text=text), findings, findings
    return audit, findings, remaining


def checked_delivery(agent, text, evidence, command_id, *, revision_suffix=""):
    from dataclasses import asdict

    audit, _, findings = checked_draft(text,evidence)
    revised = text!=audit.text
    if audit.claims:
        agent.repository.append_once(agent.session_id,"custom_message",{
            "message_type":"statistic.v1","audience":"audit","command_id":command_id,
            "graphs":{key:dict(graph,nodes=list(map(list,graph["nodes"]))) for key,graph in audit.graphs.items()},
            "claims":[dict(asdict(c),claim_id=c.claim_id,edit=list(c.edit) if revised and c.edit else None)
                      for c in audit.claims],
            **({"content":text,"revision":audit.text + revision_suffix} if revised else {}),
        },key=command_id,stage=f"statistics:{agent._steps_used}")
    return audit.text,findings
