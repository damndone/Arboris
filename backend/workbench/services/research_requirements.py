"""Server-owned delivery constraints, bound to real user messages, not plan prose.

Only binding/migration reads the session. Completion and reviewer packets consume
the bounded persisted record; ordinary follow-ups can add but cannot remove it.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import re

from ..canonical import sha256_canonical
from ..repository.sessions import EntryRef
from decimal import Decimal
import math


_INCREMENT = r'[0-9]+(?:\.[0-9]+)?'
_FINITE_ZH = re.compile(rf'每(?P<direction>增加|减少|提高|降低)\s*(?P<amount>{_INCREMENT})\s*(?P<unit>[^，,。！？；\s]{{1,16}})[，,\s]+[^。！？；\n]{{0,70}}?概率(?:会)?(?:变化|改变|增加|降低|提高|下降)(?:了)?多少')
_INTERVENTION_ZH = r'提高|降低|增加|减少|减去'
_CONDITIONAL_ZH = re.compile(
    rf'(?:如果|若)(?:将|把)?(?:每户|每人|所有人的)?\s*(?P<variable>\w{{1,100}}?)\s*(?:都)?'
    rf'(?P<direction>{_INTERVENTION_ZH})\s*(?P<amount>{_INCREMENT})\s*'
    r'(?P<unit>[^\W\d_]{1,16})\s*[，,]\s*(?:平均而言\s*[，,]\s*)?(?:平均(?:预测的?)?)?'
    r'(?P<outcome>\w{1,100}?)(?:的)?概率(?:会)?(?:变化|改变|增加|降低|提高|下降)多少(?:个百分点)?[？?。]?')
_FINITE_EN = re.compile(
    rf'\bhow much (?:does|would|will) (?:the )?probability\b[^.!?;\n]{{0,100}}?'
    rf'\bchange (?:for|with|after) (?:a |an )?(?P<amount>{_INCREMENT})[- ](?P<unit>\w{{1,24}}) (?P<direction>increase|decrease)\b', re.I)
_AVERAGE = re.compile(r'^(?:please\s+)?(?:report|estimate|compute|calculate)\s+(?:the\s+)?average marginal effect '
                      r'of `?([a-zA-Z_][a-zA-Z_0-9]{0,199})`? on the probability scale[.!]?$', re.I)


def requested_change(text, *, unquoted):
    question = text.strip()
    if match := _AVERAGE.fullmatch(question):
        return {'kind': 'average_derivative', 'variable': match[1]}
    conditional = _CONDITIONAL_ZH.fullmatch(unquoted.strip())
    if not conditional and not re.search(r'(?:不要|不用|无需|别|不必|不应)(?:再)?(?:计算|估计|回答)|只(?:需)?翻译', unquoted):
        clauses = re.findall(r'(?:回答|计算|估计|说明|分析)[：:]\s*((?:如果|若)[^。！？?；;\n]{1,350}[？?])', unquoted)
        if len(clauses) == 1 and len(re.findall(r'如果|若', unquoted)) == 1:
            conditional = _CONDITIONAL_ZH.fullmatch(clauses[0])
    if conditional and len(conditional['amount']) <= 24:
        fields = conditional.groupdict()
        fields['variable'] = re.sub(r'^每[份个笔条位家名项宗次][^的，。]{1,16}的', '', fields['variable'])
        subject = fields['variable']
        if (re.search(r'(?:不|勿|别|未|没|没有|无需|不用)(?:将|把|$)', subject)
                or re.search(rf'(?:{_INTERVENTION_ZH})\d', subject)):
            return None
        for role in ('variable', 'outcome'):
            if re.search(r'[和与或及]', fields[role]) or fields[role] in {'它', '该变量', '这个变量', '该指标'}:
                fields[role] = None
        if fields['direction'] == '减去':
            fields['direction'] = '减少'
        return {'kind': 'finite_change', **fields}
    match = _FINITE_ZH.search(unquoted) or _FINITE_EN.search(unquoted)
    if match and len(match['amount']) <= 24:
        before, after = str(unquoted)[:match.start()], unquoted[match.end():]
        if match.re is _FINITE_EN:
            outcome = re.search(r'probability of (.+?) change ', match[0], re.I)
            variable = re.fullmatch(r' in ([A-Za-z_][A-Za-z_0-9 ]{0,99})[?.!]?', after.strip('\r\n'), re.I)
        else:
            subject = re.split(r'说明|估计|计算|请问|[。！？；，,]', before)[-1].strip()
            variable = re.fullmatch(r'([\w]{1,100})', subject)
            outcome = re.search(r'[，,]\s*([\w ]{1,100}?)的概率', match[0])
        if _FINITE_ZH.search(after) or _FINITE_EN.search(after):
            variable = None
        return {'kind': 'finite_change', **match.groupdict(),
                'variable': variable[1].strip() if variable else None,
                'outcome': outcome[1].strip() if outcome else None}
    return None


def standalone_contrast(text, request):
    """Only pause when the contrast is the whole analytical request."""
    text = text.strip()
    if _CONDITIONAL_ZH.fullmatch(text):
        return not any(re.search(r'并且|然后|另[外行]|同时|再|先|计算|汇总|检验', request[k])
                       for k in ('variable', 'outcome'))
    if match := _FINITE_EN.match(text):
        return bool(request['variable'] and text[match.end():].strip().rstrip('?.!') == 'in ' + request['variable']
                    and not re.search(r'\b(and|then|also|or)\b', text, re.I))
    match = _FINITE_ZH.search(text)
    if not match or not request['variable'] or not request['outcome']:
        return False
    name = re.escape(request['variable'])
    if re.search(r'和|与|并|再|先|比较|计算|汇总|检验', request['variable']):
        return False
    format_item = r'(?:一?[份个张段句]?(?:表格?|文字|话|图表|摘要))'
    formats = rf'{format_item}(?:(?:和|及|、){format_item})*'
    prefix = rf'(?:请问|请|我要|我想要|给我|请给我|请用|用)?(?:{formats})?(?:说明|估计|计算|报告)?'
    return bool(re.fullmatch(prefix + name, str(text)[:match.start()].strip())
                and re.fullmatch(r'[？?。.!！\s]*(?:请完成[。.!！]?)?', text[match.end():].strip()))


def valid_changes(changes):
    if not isinstance(changes, list):
        return False
    for item in changes:
        if not isinstance(item, dict):
            return False
        if item.get('kind') == 'average_derivative':
            fields = {'variable'}
        elif item.get('kind') == 'finite_change':
            fields = {'amount', 'unit', 'direction'}
            if (not isinstance(item.get('amount'), str) or len(item['amount']) > 24
                    or not re.fullmatch(_INCREMENT, item['amount'])
                    or not isinstance(item.get('direction'), str)
                    or item['direction'].lower() not in ('increase', 'decrease', '增加', '减少', '提高', '降低')):
                return False
            if 'variable' in item or 'outcome' in item:
                if not all(name in item and (item[name] is None or isinstance(item[name], str)
                           and 0 < len(item[name]) <= 200) for name in ('variable', 'outcome')):
                    return False
                item = {key: value for key, value in item.items() if key not in {'variable', 'outcome'}}
        else:
            return False
        if item.keys() != fields | {'kind'} or any(
                not isinstance(item[key], str) or not 0 < len(item[key]) <= 200 for key in fields):
            return False
    return True


TARGET_SCHEMA = {'type': 'object', 'required': ['estimand', 'outcome', 'treatment'],
    'properties': {'estimand': {'enum': ['ATT', 'ATC', 'ATE']},
                   'outcome': {'type': 'string', 'minLength': 1, 'maxLength': 200},
                   'treatment': {'type': 'string', 'minLength': 1, 'maxLength': 200}},
    'additionalProperties': False}

TARGETS_SCHEMA = {'type': 'array', 'minItems': 2, 'maxItems': 6, 'uniqueItems': True, 'items': TARGET_SCHEMA,
                  'description': 'Every requested quantity, when the person asked for more than one.'}


def contract_targets(contract):
    """The targets a completion contract or result names: ``targets``, else ``[target]``."""
    contract = contract or {}
    return list(contract.get('targets') or ([contract['target']] if contract.get('target') else []))


def without_targets(contract, removed):
    """The contract naming its targets except ``removed``: ``targets`` for several, ``target`` for one."""
    kept = [target for target in contract_targets(contract) if target not in removed]
    rest = {key: value for key, value in contract.items() if key not in {'target', 'targets'}}
    return {**rest, **({'targets': kept} if len(kept) > 1 else {'target': kept[0]} if kept else {})}


def target_estimands(contract):
    return {target['estimand'] for target in contract_targets(contract)}


_ESTIMAND = r'(?<![A-Za-z0-9_])(?:ATT|ATC|ATE)(?![A-Za-z0-9_])'
REQUESTED_TARGET = re.compile(rf'{_ESTIMAND}|对已处理者的平均处理效应|对未处理者的平均处理效应', re.I)
_COLUMN = r'(?:`[^`\r\n]{1,200}`|[A-Za-z_][A-Za-z0-9_]{0,199})'
_COLUMN_LIST = rf'{_COLUMN}(?:\s*[,，、]\s*{_COLUMN})*?(?:,?\s+and\s+|\s*[和与及、]\s*){_COLUMN}'
_OUTCOME_LIST = re.compile(
    rf'(?P<estimand>{_ESTIMAND})\s+(?:for|on)\s+(?:both\s+)?(?:outcomes\s+)?(?P<columns>{_COLUMN_LIST})'
    rf'(?:\s+(?:using|with)\s+(?:the\s+)?treatment(?:\s+column)?\s+(?P<treatment>{_COLUMN}))?'
    r'(?=\s*(?:$|[!?;,]|\.(?:\s|$))|\s+and\s+(?:compare|report)\b)',
    re.I,
)
_OUTCOME_LIST_BEFORE = re.compile(
    rf'(?<![A-Za-z0-9_])(?P<columns>{_COLUMN_LIST})\s*的\s*(?P<estimand>{_ESTIMAND})', re.I)
_COLUMN_TOKEN = re.compile(_COLUMN)


_SENTENCE = re.compile(r'[^.?!。？！\r\n]+(?:\.(?=\S)[^.?!。？！\r\n]+)*[.?!。？！]*')
_WORK_UNDER_WAY = re.compile(
    r"\b(?:we|they|i|you|the\s+\w+)\s*(?:are|is|am|['’](?:re|m))\s+(?:currently\s+|now\s+)?"
    r'(?:estimating|measuring|evaluating|analy[sz]ing)\b|正在(?:估计|测量|评估|分析)', re.I)
_METHOD_QUESTION = re.compile(
    r'^\W*(?:(?:so|then|and|but|also)\b\W*)?(?:should\s+(?:we|i|one|you|they)\b|(?:do|would|will)\s+(?:we|i|you|they)\s+(?:need|have)\s+to\b'
    r'|is\s+it\s+(?:appropriate|necessary|valid|right|wrong|correct|safe|advisable|ok(?:ay)?)\b)'
    r'|是否(?:应该|应当|需要|必须)|应不应该|该不该|要不要|需不需要|有没有必要', re.I)
_QUANTITY_REQUEST = re.compile(
    r'\b(?:estimates?|comput\w+|calculat\w+|report|find|give|provide|show|obtain|what|which|how|quantify)\b'
    r'|估计|估算|计算|报告|给出|求出|多少|多大|几何', re.I)


def _asks_only_about_method(text):
    """Whether the estimand is only background to a yes/no question of method.

    Narrow on purpose: the estimate is described as work under way, every question asks whether to do
    something, and nothing else in the text asks for a quantity. Anything else still requests the estimate.
    """
    questions = 0
    for sentence in _SENTENCE.findall(text):
        if REQUESTED_TARGET.search(sentence):
            if not _WORK_UNDER_WAY.search(sentence) or sentence.rstrip()[-1:] in '?？':
                return False
        elif sentence.rstrip()[-1:] in '?？' and _METHOD_QUESTION.search(sentence):
            questions += 1
        elif sentence.rstrip()[-1:] in '?？' or _QUANTITY_REQUEST.search(sentence):
            return False
    return questions > 0


def requested_targets(text):
    if REQUESTED_TARGET.search(text or '') and _asks_only_about_method(text):
        return set()
    return {({'对已处理者的平均处理效应': 'ATT', '对未处理者的平均处理效应': 'ATC'}.get(m[0]) or m[0].upper())
            for m in REQUESTED_TARGET.finditer(text or '')}


def requested_outcomes(text):
    """Keep the order and spelling of each explicit list of requested outcome columns."""
    bindings = []
    for pattern in (_OUTCOME_LIST, _OUTCOME_LIST_BEFORE):
        for match in pattern.finditer(text or ''):
            columns = _COLUMN_TOKEN.findall(match['columns'])
            outcomes = list(dict.fromkeys(column.strip('`') for column in columns if column.casefold() != 'and'))
            if len(outcomes) < 2:
                continue
            treatment = match.groupdict().get('treatment')
            bindings.extend({'estimand': match['estimand'].upper(), 'outcome': outcome,
                             'treatment': treatment.strip('`') if treatment is not None else None}
                            for outcome in outcomes)
    return bindings


def plan_target_roles(estimands, bindings):
    """Publish field names, leaving the researcher's column choices unbound."""
    multiple = len(estimands) > 1 or len(bindings) > 1
    return {"requested_estimands": sorted(estimands), "required_per_target": list(TARGET_SCHEMA["required"]),
            "bind_in": "completion.targets" if multiple else "completion.target"}


def requested_targets_unbound(contract, estimands, bindings):
    if estimands and estimands != target_estimands(contract):
        return True
    if not bindings:
        return False
    declared = contract_targets(contract)
    return any(not any(
        target['estimand'] == request['estimand'] and target['outcome'] == request['outcome']
        and (request['treatment'] is None or target['treatment'] == request['treatment'])
        for target in declared
    ) for request in bindings)


VERSION = 'agent.task-requirements/v1'
FULL_ANALYSIS = re.compile(r'完整分析|全部分析|全面分析|(?:full|complete|entire|end.to.end)\s+analysis', re.I)
FINISH_REQUEST = re.compile(
    r'请完成|做完|做出来|完成(?:这|此|该|全部|分析|任务)|完成(?:一|这|此|该)?(?:项|个|份|次)[^。！？；\n]{0,20}分析'
    r'|\b(?:finish|complete)\s+(?:this|the|it|all|everything)\b|\bget\s+(?:this|it)\s+done\b'
    r'|\b(?:finish|complete|do|carry out|perform)\s+(?:a|an)\s+[^.?!\n]{0,40}\banalysis\b', re.I)
_QUOTED_TEXT = re.compile(r'"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|「[^」\n]*」|『[^』\n]*』|`[^`\n]*`')
_NEGATED_FINISH = re.compile(r"(?:\b(?:do\s+not|don['’]t|never|not)|不要|不用|无需|不必|不需要|别)\s*$", re.I)
CONTINUATION = re.compile(r'^(?:continue|resume|go on|proceed|ok|okay|yes|继续|接着|好的|确认)[.!。！\s]*$', re.I)


def asks_to_finish(text: str) -> bool:
    """Recognize an explicit completion request outside quotations."""
    request = _QUOTED_TEXT.sub(" ", text)
    return any(not _NEGATED_FINISH.search(str(request)[:match.start()]) for match in FINISH_REQUEST.finditer(request))


def probability_change(text):
    named = re.sub(r'`([A-Za-z_][A-Za-z_0-9]{0,199})`', r'\1', text)
    return requested_change(text, unquoted=_QUOTED_TEXT.sub(' ', named))


def _empty():
    return {'version': VERSION, 'status': 'unverified', 'scope': 'question',
            'estimands': [], 'target_bindings': [], 'target_revision_format': 1, 'probability_changes': [], 'sources': [], 'cursor': None,
            'request_chain_sha256': None, 'latest_request': None}


def _valid(value):
    return (isinstance(value, dict) and value.get('version') == VERSION
            and value.get('status') in {'verified', 'unverified'}
            and value.get('scope') in {'question', 'analysis'}
            and isinstance(value.get('estimands'), list)
            and set(value['estimands']) <= {'ATT', 'ATC', 'ATE'}
            and isinstance(value.get('target_bindings', []), list)
            and all(isinstance(target, dict) and target.keys() == {'estimand', 'outcome', 'treatment'}
                    and target['estimand'] in value['estimands']
                    and isinstance(target['outcome'], str) and 0 < len(target['outcome']) <= 200
                    and (target['treatment'] is None or isinstance(target['treatment'], str)
                         and 0 < len(target['treatment']) <= 200)
                    for target in value.get('target_bindings', []))
            and valid_changes(value.get('probability_changes', []))
            and isinstance(value.get('sources'), list) and len(value['sources']) <= 8
            and (value['status'] != 'verified' or (bool(value['sources'])
                 and isinstance(value.get('request_chain_sha256'), str)
                 and len(value['request_chain_sha256']) == 64
                 and isinstance(value.get('latest_request'), dict))))


def signature(value):
    """Cursor-only advances do not create another persisted plan snapshot."""
    return sha256_canonical({k: v for k, v in (value or {}).items()
                             if k not in {'cursor', 'target_revision_format'} and (k not in {'target_bindings', 'probability_changes'} or v)})


def _leaf(repository, session_id):
    metadata = repository.get_metadata(session_id)
    leaf = metadata.get('leaf_entry_id')
    return ({'session_id': session_id, 'entry_id': leaf} if leaf
            else metadata.get('inherited_parent_ref'))


class RequirementBinder:
    def __init__(self, repository):
        self.repository = repository
        self.cache = {}

    def _restore_target_edit(self, session_id, value):
        from ..repository.plans import Plan, PlanStore

        history = PlanStore(self.repository.root).history(session_id)
        committed = {(plan.plan_id, plan.version): (previous, plan)
                     for previous, plan in zip(history, history[1:])
                     if plan.version != previous.version and plan.plan_id == history[-1].plan_id}
        for entry in reversed(self.repository.get_branch(session_id, payload_entry_types=frozenset({'plan_edit_intent'}))):
            if entry.entry_type != 'plan_edit_intent' or (entry.idempotency or {}).get('stage') != 'plan_edit_intent':
                continue
            snapshot = entry.payload['snapshot']
            changes = entry.payload['changes']
            versions = committed.get((snapshot['plan_id'], snapshot['version']))
            if versions is None or versions[1] != Plan.from_dict(snapshot):
                continue
            saved = snapshot.get('task_requirements')
            if not _valid(saved):
                continue
            origin = saved.get('latest_request') or {}
            new_question = (origin.get('kind') == 'human_plan_edit' and origin.get('plan_version') == snapshot['version']
                            and origin.get('sha256') == sha256_canonical(changes))
            if edits_targets(versions[0].completion, changes):
                migrated = _apply_target_edit(deepcopy(saved), completion=changes['completion'],
                                              plan_id=snapshot['plan_id'], version=snapshot['version'], changes=changes)
                migrated['cursor'] = {'session_id': entry.session_id, 'entry_id': entry.entry_id}
                return migrated
            if new_question:
                break
        return {**value, 'target_revision_format': 1}

    def _requests(self, head, stop):
        """Read only substantive user messages between two branch positions, newest first."""
        entries, connected = self.repository.user_messages_since(head, stop)
        pending = []
        for entry in entries:
            text = entry.payload.get('content')
            if not isinstance(text, str) or not text.strip() or CONTINUATION.fullmatch(text.strip()) or text.lstrip().startswith('/'):
                continue
            pending.append((text, {'kind': 'user_message', 'session_id': entry.session_id,
                                   'entry_id': entry.entry_id, 'sha256': sha256_canonical(text)}))
        return pending, connected

    def asked_after(self, session_id, moment):
        """Fresh requirements for the substantive requests made after a moment, or None when there are none."""
        first = None
        for _, provenance in self._requests(_leaf(self.repository, session_id), None)[0]:
            entry = self.repository.get_entry(EntryRef.from_dict(provenance))
            if datetime.fromisoformat(entry.created_at) <= datetime.fromisoformat(moment):
                break
            first = entry
        if first is None:
            return None
        return self.bind(session_id, {**_empty(), 'cursor': first.parent_ref.to_dict() if first.parent_ref else None})

    def purpose(self, session_id, plan, requirements, plans):
        """A target edit can change the requested estimand without changing the user's research purpose."""
        from ..repository.plans import PlanError, revision_digest

        origin = requirements.get("latest_request") or {}
        limit = plan.version if plan else 0
        while origin.get("kind") == "human_plan_edit":
            version = origin.get("plan_version")
            if not plan or origin.get("plan_id") != plan.plan_id or type(version) is not int or not 0 < version <= limit:
                raise PlanError("The research purpose belongs to another plan revision.")
            entries = self.repository.branch_stages(session_id, f"{plan.plan_id}:{version}", "plan_edit_intent", unique=True)
            if len(entries) != 1 or entries[0].entry_type != "plan_edit_intent":
                raise PlanError("The original question edit cannot be verified on this branch.")
            entry = entries[0]
            changes = entry.payload["changes"]
            snapshot = entry.payload["snapshot"]
            if (snapshot["plan_id"] != plan.plan_id or snapshot["version"] != version
                    or sha256_canonical(changes) != origin.get("sha256")):
                raise PlanError("The research purpose does not match the committed edit.")
            previous = plans.committed_edit(entry.session_id, snapshot)
            if "before_sha256" in entry.payload and revision_digest(previous.to_dict()) != entry.payload["before_sha256"]:
                raise PlanError("The research purpose refers to a different previous plan.")
            if previous.question != snapshot["question"]:
                if changes.get("question", "").strip() != snapshot["question"]:
                    raise PlanError("The committed question differs from the reviewed question.")
                return origin, snapshot["question"]
            if not edits_targets(previous.completion, changes):
                raise PlanError("Only a changed question or research target can replace an active request.")
            bound = snapshot.get("task_requirements") or {}
            if "purpose_request" in bound:
                purpose = bound["purpose_request"]
            else:
                prior = previous.task_requirements or {}
                pending, connected = self._requests(entry.parent_ref.to_dict() if entry.parent_ref else None, prior.get("cursor"))
                purpose = pending[0][1] if pending else prior.get("latest_request") if connected else None
            if not purpose:
                return origin, previous.question
            origin, limit = purpose, version - 1
        if origin.get("kind") == "user_message":
            entry = self.repository.get_entry(EntryRef.from_dict(origin), unique=True)
            text = entry.payload.get("content")
            if (entry.entry_type != "message" or entry.payload.get("role") != "user"
                    or not isinstance(text, str) or sha256_canonical(text) != origin.get("sha256")):
                raise PlanError("Research request provenance has changed.")
            return origin, text
        if origin:
            raise PlanError("The research request has no verifiable origin.")
        return None, ""

    def bind(self, session_id, previous):
        value = deepcopy(previous) if _valid(previous) else _empty()
        cached = self.cache.get(session_id)
        if cached and signature(cached) == signature(value):
            value = deepcopy(cached)
        if 'target_revision_format' not in value:
            value = self._restore_target_edit(session_id, value)
        if 'target_bindings' not in value:
            if value['estimands'] and all(isinstance(source, dict) and source.get('kind') == 'user_message'
                                          for source in value['sources']):
                value = _empty()
            else:
                value['target_bindings'] = []
        old_contrast = any(item.get('kind') == 'finite_change' and 'variable' not in item
                           for item in value.get('probability_changes', []))
        if 'probability_changes' not in value or old_contrast:
            if all(isinstance(source, dict) and source.get('kind') == 'user_message' for source in value['sources']):
                value = _empty()
            else:
                value.setdefault('probability_changes', [])
        head = _leaf(self.repository, session_id)
        pending, connected = self._requests(head, value.get('cursor'))
        if not connected:
            value = _empty()
        for text, provenance in reversed(pending):
            scope = 'analysis' if FULL_ANALYSIS.search(text) else value['scope']
            estimands = sorted(set(value['estimands']) | requested_targets(text))
            bindings = list(value['target_bindings'])
            for target in requested_outcomes(text):
                if target not in bindings:
                    bindings.append(target)
            changes = list(value['probability_changes'])
            change = probability_change(text)
            if change and change not in changes:
                changes.append(change)
            value.pop("purpose_request", None)
            value['request_chain_sha256'] = sha256_canonical([value['request_chain_sha256'], provenance])
            value['latest_request'] = provenance
            if (value['status'] == 'verified' and scope == value['scope']
                    and estimands == value['estimands'] and bindings == value['target_bindings']
                    and changes == value['probability_changes']):
                continue
            value.update(status='verified', scope=scope, estimands=estimands, target_bindings=bindings,
                         probability_changes=changes)
            if len(value['sources']) == 8:
                value['sources'][-1] = provenance
            else:
                value['sources'].append(provenance)
        value['cursor'] = head
        self.cache[session_id] = deepcopy(value)
        return value


def human_revision(repository, session_id, question, *, plan_id, version, changes):
    """Called exclusively by the human plan-control route, never update_plan."""
    source = {'kind': 'human_plan_edit', 'plan_id': plan_id, 'plan_version': version,
              'sha256': sha256_canonical(changes)}
    change = probability_change(question)
    return {'version': VERSION, 'status': 'verified',
            'scope': 'analysis' if FULL_ANALYSIS.search(question) else 'question',
            'estimands': sorted(requested_targets(question)),
            'target_bindings': requested_outcomes(question), 'target_revision_format': 1,
            'probability_changes': [change] if change else [],
            'sources': [source], 'latest_request': source, 'request_chain_sha256': sha256_canonical(source),
            'cursor': _leaf(repository, session_id)}


def edits_targets(previous, changes):
    completion = changes.get('completion')
    if completion is None:
        return False
    before, after = contract_targets(previous), contract_targets(completion)
    return bool((before or after) and (before != after or set(changes) == {'completion'}
                or (previous or {}).get('source') != completion['source']))


def human_target_revision(repository, session_id, previous, *, completion, plan_id, version, changes):
    """A human changes the causal target while unrelated requirements keep their provenance."""
    value = RequirementBinder(repository).bind(session_id, previous)
    return _apply_target_edit(value, completion=completion, plan_id=plan_id, version=version, changes=changes)


def _apply_target_edit(value, *, completion, plan_id, version, changes):
    targets = contract_targets(completion)
    source = {'kind': 'human_plan_edit', 'plan_id': plan_id, 'plan_version': version,
              'sha256': sha256_canonical(changes)}
    if source != value['latest_request']:
        value.setdefault('purpose_request', value['latest_request'])
        value['request_chain_sha256'] = sha256_canonical([value['request_chain_sha256'], source])
        sources = list(value['sources'])
        if len(sources) == 8:
            sources[-1] = source
        else:
            sources.append(source)
        value['sources'] = sources
    value.update(status='verified', estimands=sorted({item['estimand'] for item in targets}),
                 target_bindings=targets, latest_request=source, target_revision_format=1)
    if targets:
        value['target_source'] = dict(completion['source'])
    else:
        value.pop('target_source', None)
    return value


def enforce(result, requirements, *, source=None):
    missing = list(result['missing'])
    if not _valid(requirements) or requirements['status'] != 'verified':
        missing.append('task_requirements:unverified')
    else:
        if requirements['scope'] == 'analysis' and result.get('scope') == 'question':
            missing.append('task_scope:full_analysis_required')
        if requirements.get('target_source') is not None and source != requirements['target_source']:
            missing.append('target:requested_source_unbound')
        if requested_targets_unbound(result, set(requirements['estimands']), requirements.get('target_bindings', [])):
            missing.append('target:requested_estimand_unbound')
    return {**result, 'status': 'partial' if missing else result['status'],
            'missing': list(dict.fromkeys(missing)),
            'task_requirements_sha256': signature(requirements)}
