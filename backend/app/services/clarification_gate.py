"""Request-local adjudication of proposed questions. No writes or model calls here."""
from __future__ import annotations

import json
import re

from app.services import component_contract


PROTOCOL = (
    '普通目标选择用 reason=target_selection，业务缺信息用 missing_information。'
    '目标选择须提交真实组件 ID 组成的选项。试做有未修复错误或能力尚未核实时，'
    '普通业务缺项须在 question.basis 给 {kind:"missing_input",sourceQuote,field}，'
    'field 应是用户能补充的业务字段，sourceQuote 须对应相关原要求。'
    '限制用 capability_limit，claims 每项含稳定 claimId、source.quote（原话或已确认回答，'
    '保留限定语）、target（componentType、field、必要时 columnFormat）、requestedValue、unit、'
    'matchMode（reference/approximate/exact）。只有用户明确指定精确时才用 exact，并提供 '
    'source.strengthQuote 引用表达强度的原话。核对不代表用户同意近似、删项或其他表示。'
)
RECONSIDER = (
    '逐条复核来源、原文上下文及已确认条件。仅某个表示不适用不等于用户目标不可行。'
    '已支持或用户已接受的部分保留并继续，不再提问；仍有实质差异才重写问题与全部选项，'
    '只涉及未解决条目。保留其他要求，不代选，不承诺未经验证的视觉效果。'
    '无法确认强度时中性询问偏好，不升级为硬要求。不要在 conditionsPatch 中预先提交取舍。'
)


def _context(quote, sources):
    """Recover the enclosing sentence, not just a literal substring such as a hex code."""
    for text in sources:
        if not quote or quote not in text:
            continue
        start = text.index(quote)
        left = re.split(r'[。！？!?;；]', text[:start])[-1]
        right = re.split(r'[。！？!?;；]', text[start + len(quote):], maxsplit=1)[0]
        return (left + quote + right).strip()
    return ''


def _options(question):
    opts = question.get('options')
    return opts if isinstance(opts, list) and all(isinstance(x, dict) for x in opts) else []


def _legacy_choice(q, target):
    """Recognize existing selection protocols by their domain, not words in the question."""
    values = [str(x.get('value')) for x in _options(q)]
    if not values or len(values) != len(set(values)):
        return False
    field = q.get('field')
    if field == 'blockIndex':
        blocks = (target.get('text') or {}).get('blocks') or []
        return (values == [str(i) for i in range(len(blocks))] and
                all(o.get('label') == f"第 {i + 1} 段：{b.get('content', '')[:20]}"
                    for i, (o, b) in enumerate(zip(_options(q), blocks))))
    if field == 'choice':
        return [(str(o['value']), o.get('label')) for o in _options(q)] == [('0', '当前'), ('1', '其他')]
    return field == 'chartChoice' and set(values) <= set(component_contract.CHART_TYPES)


class ClarificationGate:
    RULE_VERSION = 'clarification-v1'

    def __init__(self, original, conditions, target, answers=(), entity_ids=(), selection_ids=None):
        self.sources = (original, *answers)
        self.conditions = conditions
        self.target = target
        # B（20261226）：已知业务实体 ID（组件/数据集/槽位）——普通问题的
        # 实体锚定判定用（选项值/正文引用真实存在的目标才可问用户）。
        self.entity_ids = {str(i) for i in entity_ids if i}
        self.selection_ids = (self.entity_ids if selection_ids is None else
                              {str(i) for i in selection_ids if i})
        self.pending_trial_issues = []
        self.capability_facts = {}
        # B：静态样例完整性（observe_trial 记录）——样例齐全时不凭空问周期。
        self.static_examples_complete = False
        # B：终答检查的 reply 指纹计数（同义 reply 反复出现 → 终止）。
        self.reply_seen: dict = {}
        self.seen = {}
        self.soft_sources = set()
        self.excluded = set()
        self.rejected_options = set()
        self.rejected_fingerprints = set()
        self.trial_facts = {}
        self.unmet = set()
        self.last_results = []
        # B（20261226）：候选内部可修复事实（布局冲突等）——有限结构化状态，
        # observe_trial 登记、成功/换目标清理；check 普通问题放行前核验。
        self.repairable: dict = {}
        # B：最近一次 check 的决策元数据（白名单落 trace 用）。
        self.last_detail: dict = {}
        # D-3（20261225）：exact 升级必须锚定已确认条件之外的新依据；已接受默认
        # 的字段不得重新升级（除非引用新的用户确认）。
        self.confirmed_defaults = {}

    #: B（20261226）：候选内部可修复问题的稳定子类型——与「需要用户决定的
    #: 业务信息」区分。这些是模型自己能修复的实现事实，不是能力边界。
    REPAIRABLE_LAYOUT_CODES = {'LAYOUT_OVERLAP', 'LAYOUT_OUT_OF_BOUNDS',
                               'LAYOUT_INVALID_SIZE', 'LAYOUT_NON_INTEGER'}

    def observe_trial(self, submission, issues, *, observation=None):
        """A retained requirement alone is not a capability fact. Require the original
        field rejection AND a later explicit omission of that same grounded requirement.

        B（20261226）：同时登记候选内部可修复问题（布局相交/越界等）的结构化
        事实——容器路径、网格、冲突双方身份与矩形、候选代次。这些事实用于
        拦截「把实现错误转嫁给用户的澄清」；成功试做或更换目标后清理。
        """
        # B：布局类事实可能包装在 TrialIssue.details 内（issues_as_dicts 投影），
        # 也可能以裸 issue dict（顶层带 code）直接传入——双重提取。
        details = []
        for i in issues:
            if not isinstance(i, dict):
                details.append({})
                continue
            d = i.get('details')
            if not isinstance(d, dict) or not d.get('code'):
                d = i if i.get('code') else (d or {})
            details.append(d if isinstance(d, dict) else {})
        self.pending_trial_issues = [
            {"path": d.get("path") or i.get("path"), "code": d.get("code"),
             "requirementId": d.get("requirementId")}
            for i, d in zip(issues, details) if isinstance(i, dict)
        ][:12]
        self.unmet = {d['requirementId'] for d in details
                      if d.get('code') == 'REQUIREMENTS_UNMET' and isinstance(d.get('requirementId'), str)}
        plan = (submission.get('componentAfter') or {}).get('displayDataPlan') \
            if isinstance(submission.get('componentAfter'), dict) else None
        datasets = plan.get('datasets') if isinstance(plan, dict) else None
        supply = submission.get('supply')
        examples = supply.get('examples') if isinstance(supply, dict) else None
        self.static_examples_complete = bool(
            (observation or {}).get('exampleSourcesVerified') is True
            and isinstance(datasets, list) and datasets and isinstance(examples, dict)
            and all(isinstance(d, dict) and d.get('source') == 'userExample'
                    and isinstance(examples.get(d.get('id')), list) and examples[d['id']]
                    for d in datasets)
        )
        # ---- B：候选内部可修复事实（有限、结构化、随成功清理）----
        layout_issues = [d for d in details
                         if d.get('code') in self.REPAIRABLE_LAYOUT_CODES]
        if layout_issues:
            self.repairable = {
                'codes': sorted({d['code'] for d in layout_issues}),
                'containerPath': layout_issues[0].get('containerPath'),
                'grid': layout_issues[0].get('grid'),
                'items': [d.get('item') for d in layout_issues if isinstance(d.get('item'), dict)],
                'conflicts': [c for d in layout_issues
                              for c in (d.get('conflicts') or []) if isinstance(c, dict)],
                'hints': [d.get('hint') for d in layout_issues
                          if isinstance(d.get('hint'), dict)],
                'paths': [d.get('path') for d in layout_issues if isinstance(d.get('path'), str)],
                'attempt': self.repairable.get('attempt', 0) + 1 if self.repairable else 1,
            }
        elif self.repairable:
            # 本次试做无布局类失败（成功或转向其他问题）→ 清理过期布局事实，
            # 不把问题带进后续提问核验。
            self.repairable = {}
        requirements = submission.get('requirements')
        for req in requirements if isinstance(requirements, list) else ():
            if not isinstance(req, dict) or req.get('mandatory') is not True:
                continue
            if not all(isinstance(req.get(k), dict) for k in ('target', 'expect', 'source')):
                continue
            path = req['target'].get('path')
            value = req['expect'].get('value')
            quote = req['source'].get('quote')
            rid = req.get('id')
            if not isinstance(rid, str) or not isinstance(path, str) or not isinstance(quote, str):
                continue
            if not quote or not any(quote in s for s in self.sources) or str(value) not in quote:
                continue
            if not any(d.get('path') == path and d.get('actual') == value for d in details):
                continue
            parts = path.split('.')
            unit = req['expect'].get('unit')
            if unit is None and isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value):
                unit = 'color'
            for i, kind in reversed(list(enumerate(parts[:-1]))):
                target = {'componentType': kind, 'field': '.'.join(parts[i + 1:])}
                fact = component_contract.query_field_capability(target, value, unit)
                if fact.get('status') == 'limited' and not fact.get('alternative'):
                    self.trial_facts[rid] = (quote, value, fact)
                    break

    def _repairable_assoc(self, q):
        """B：问题与候选内部可修复事实的结构化关联判定（不用中文关键词）。

        关联依据是问题 field/target 与冲突字段的结构化路径。
        同一容器内无关的字段不属于同一问题。
        """
        if not self.repairable:
            return None
        q = q if isinstance(q, dict) else {}
        probes: list[str] = []
        field = q.get('field')
        if isinstance(field, str) and field:
            probes.append(field)
        target = q.get('target')
        if isinstance(target, dict):
            for key in ('field', 'path'):
                value = target.get(key)
                if isinstance(value, str) and value:
                    probes.append(value)
        paths = [str(p) for p in self.repairable.get('paths') or []]
        for probe in probes:
            path_parts = self._field_parts(probe)
            if any(path_parts[:len(parts)] == parts for path in paths
                   if (parts := self._field_parts(path))):
                return f'field-path:{probe}'
        return None

    #: B：时间窗口类字段尾段（结构化参数名，非话术）——静态样例齐全时
    #: 针对这些字段的「缺信息」提问属凭空追问。
    _TIME_WINDOW_FIELDS = {'period', 'timewindow', 'window', 'timerange',
                           'daterange', 'time_range', 'date_range'}

    def _asks_time_window(self, q) -> bool:
        for src in (q.get('field'),
                    (q.get('target') or {}).get('field') if isinstance(q.get('target'), dict) else None):
            tail = str(src or '').rsplit('.', 1)[-1].casefold()
            if tail in self._TIME_WINDOW_FIELDS:
                return True
        return False

    @staticmethod
    def _field_parts(field):
        # Normalize array positions without treating a whole container as an exact path.
        if not isinstance(field, str):
            return ()
        return tuple(re.sub(r'\[\d*\]', '[]', part) for part in field.split('.') if part)

    def _proven_target_selection(self, question, reason):
        opts = _options(question)
        ids = [o.get("value") for o in opts]
        return (reason == "target_selection" and question.get("field") == "choice"
                and len(ids) >= 2 and all(isinstance(i, str) and i in self.selection_ids for i in ids)
                and len(set(ids)) == len(ids))

    def _grounded_missing_input(self, question):
        basis = question.get('basis')
        if not isinstance(basis, dict) or basis.get('kind') != 'missing_input':
            return False
        quote, field = basis.get('sourceQuote'), basis.get('field')
        if not isinstance(quote, str) or not quote.strip() or not any(quote in s for s in self.sources):
            return False
        if not isinstance(field, str) or not field.strip() or question.get('field') != field:
            return False
        if field in self.conditions or self._asks_time_window(question) and self.static_examples_complete:
            return False
        parts = self._field_parts(field)
        if len(parts) != 1 or not parts[0].isidentifier():
            return False
        # A typed missing input cannot be the same source and field of a prior capability claim.
        if any(quote in f['sourceContext'] or f['sourceContext'] in quote
               for f in self.capability_facts.values() if f['sourceContext']):
            return False
        return True

    def _repairable_feedback(self, assoc: str) -> dict:
        """B：把候选内部布局事实私有反馈给模型——自行修复或给结构化 claims，
        不作为用户问题送出，也不替用户接受降级。"""
        rep = self.repairable or {}
        facts = [{
            'kind': 'repairable-candidate-internal',
            'codes': rep.get('codes') or [],
            'containerPath': rep.get('containerPath'),
            'grid': rep.get('grid'),
            'currentItems': rep.get('items') or [],
            'conflicts': rep.get('conflicts') or [],
            'suggestions': rep.get('hints') or [],
            'attempt': rep.get('attempt'),
            'assoc': assoc,
        }]
        return {'kind': 'clarification_feedback', 'facts': facts,
                'issues': ['该问题描述的是你当前候选内部的布局实现冲突（上方为结构化事实：'
                           '冲突双方、网格与经校验的可行调整方向），属于可以自行修复的实现问题，'
                           '不是需要用户决定的信息或能力限制；不得转嫁给用户、不得暗示产品不支持、'
                           '不得借此提出降级方案。请按事实修正候选的 layout（例如分行）后重新试做；'
                           '如确需用户决定业务取舍，须提交结构化 claims 与真实依据。'],
                'instruction': RECONSIDER + PROTOCOL}

    def _legacy_blocker(self, q):
        if self.seen or q.get('options') or len(self.unmet) != 1:
            return False
        prior = self.trial_facts.get(next(iter(self.unmet)))
        if not prior:
            return False
        quote, value, fact = prior
        text = q.get('text')
        if not isinstance(text, str) or str(value) not in text:
            return False
        # The old question has no claim-to-prose binding. Reconstruct, don't bless its free text.
        field = fact['field']
        name, representation = ('边框色', '边框') if field.split('.')[-1] == 'borderColor' else (field, '表示')
        q['text'] = (f'原要求是「{quote}」。若需精确配置该字段：指定{name} {value} 未满足，'
                     f'默认{representation}不能替代。是否先预览可用表示，或调整这项要求？')
        q['options'] = [{'value': 'preview', 'label': '先预览可用表示'},
                        {'value': 'revise', 'label': '调整这项要求'}]
        return True

    @staticmethod
    def _fingerprint(question):
        """问题文本 + 全部选项的规范化指纹：同一问题改标签/改 reason 重复提交
        时仍可被识别（D-1/D-2）。"""
        q = question if isinstance(question, dict) else {}
        text = ''.join(str(q.get('text') or '').split()).casefold()
        opts = sorted(''.join(str(o.get('label') or '').split()).casefold()
                      for o in (q.get('options') or []) if isinstance(o, dict))
        return json.dumps([text, opts], ensure_ascii=False)

    def matches_rejected(self, text):
        """reply 绕过检测：文本指纹命中任一被拒问题（去空白、小写、含选项）。"""
        probe = ''.join(str(text or '').split()).casefold()
        for fp in self.rejected_fingerprints:
            try:
                text_part, _ = json.loads(fp)
            except (json.JSONDecodeError, TypeError):
                continue
            if text_part and text_part in probe:
                return True
        return False

    def _collect_confirmed_defaults(self):
        """从已确认条件采集「用户已接受默认」的字段（后缀匹配主张字段）。"""
        for key, value in (self.conditions or {}).items():
            if isinstance(key, str) and isinstance(value, str) and \
                    ('default' in value.casefold() or '默认' in value):
                self.confirmed_defaults[key.casefold()] = value

    def check(self, outcome):
        """None authorizes this question; a dict is a private observation for the next call.

        B（20261226）：包装层统一回填 verifiedCount=核验结果数（last_results
        长度语义保持不变），供决策元数据落 trace。
        """
        result = self._check_impl(outcome)
        self.last_detail['verifiedCount'] = len(self.last_results)
        return result

    def _check_impl(self, outcome):
        """None authorizes this question; a dict is a private observation for the next call."""
        q = outcome.get('question')
        self.last_results = []
        self._collect_confirmed_defaults()
        q = q if isinstance(q, dict) else {}
        reason = outcome.get('reason')
        claims = outcome.get('claims')
        # B（20261226）：决策元数据（原始主张数/核验结果数/字段/关联）——
        # 白名单落 trace；claimCount（last_results 长度）语义保持不变。
        self.last_detail = {
            'rawReason': reason if isinstance(reason, str) else None,
            'questionField': q.get('field') if isinstance(q.get('field'), str) else None,
            'claimCountRaw': len(claims) if isinstance(claims, list) else 0,
            'verifiedCount': 0,
            'gateAssoc': None,
            'gateDecision': None,
        }
        # D-1/D-2（20261225）：同一被拒问题指纹——先拒绝先登记，改 reason/
        # 改标签重复提交（含重复两次）都不能借道放行。
        fingerprint = self._fingerprint(q)
        replay = bool(q.get('text') and fingerprint in self.rejected_fingerprints)

        if not claims and q.get('text') and (
            reason in ('target_selection', 'missing_information') or
            (not reason and _legacy_choice(q, self.target))
        ):
            # D-1：被拒问题的指纹改 reason/改标签重复提交（无结构化 claims）
            # 不得借道普通澄清放行；带 conditionsPatch 的提前合并同样拒绝。
            # 20261227 修正：既定选择协议（blockIndex/choice/chartChoice，
            # 02B 契约，选项结构与目标逐项绑定）不受 patch 禁令约束——
            # 协议问题携带 pendingColor 等上下文是既定承接机制，不是
            # 未经回答预提交能力取舍；能力类问题的 patch 禁令保持不变。
            if fingerprint in self.rejected_fingerprints or (
                    outcome.get('conditionsPatch') and not _legacy_choice(q, self.target)):
                self.last_results.append('rejected-replay')
                self.last_detail['gateDecision'] = 'rejected-replay'
                return {'kind': 'clarification_feedback', 'facts': [],
                        'issues': ['同一问题已在先前被驳回，不得改标签、重复提交或'
                                   '未经回答合并条件；请按先前反馈重写或给出结构化 claims。'],
                        'instruction': RECONSIDER + PROTOCOL}
            assoc = self._repairable_assoc(q)
            self.last_detail['gateAssoc'] = assoc
            if assoc:
                # 强关联（字段路径相交/冲突项稳定 ID）：问题在讨论当前候选
                # 的实现内部冲突 → 内部纠正，不送用户。
                self.last_results.append('rejected-repairable-internal')
                self.last_detail['gateDecision'] = 'rejected-repairable-internal'
                # 登记指纹：被拦实现限制问题不得借 reply 或改标签绕过。
                self.rejected_fingerprints.add(fingerprint)
                return self._repairable_feedback(assoc)
            # B：静态样例已完整给出全部数值时，时间窗口类「缺信息」提问属
            # 凭空追问——退回模型提交候选（真实时序语义在无样例时不触发）。
            if self.static_examples_complete and self._asks_time_window(q):
                self.last_results.append('rejected-static-period-question')
                self.last_detail['gateDecision'] = 'rejected-static-period-question'
                self.rejected_fingerprints.add(fingerprint)
                return {'kind': 'clarification_feedback', 'facts': [{
                            'kind': 'static-examples-complete',
                            'note': '本轮 supply.examples 已完整覆盖全部 userExample'
                                    ' 数据集，展示取值以原文静态样例为准'}],
                        'issues': ['样例数值已完整给出，不存在缺失的统计周期；'
                                   '请按已核对样例提交候选，或给出确实需要周期'
                                   '的结构化依据。'],
                        'instruction': RECONSIDER + PROTOCOL}
            if self.capability_facts or self.pending_trial_issues:
                if self._proven_target_selection(q, reason):
                    q['text'] = '请选择本轮要编辑的组件。'
                    q['options'] = [{'value': o['value'], 'label': o['value']} for o in _options(q)]
                elif reason == 'missing_information' and self._grounded_missing_input(q):
                    basis = q['basis']
                    q['text'] = f'请补充「{basis["field"]}」。相关要求为「{basis["sourceQuote"]}」。'
                    q.pop('options', None)
                else:
                    self.last_results.append('rejected-unverified-question')
                    self.last_detail['gateDecision'] = 'rejected-unverified-question'
                    self.rejected_fingerprints.add(fingerprint)
                    if self.repairable:
                        return self._repairable_feedback('unverified-business-question')
                    return {
                        'kind': 'clarification_feedback',
                        'facts': [{'kind': 'trial-issues', 'issues': self.pending_trial_issues},
                                  *self.capability_facts.values()],
                        'issues': ['先修正候选内部错误。仍需用户输入时，提交对应的业务字段和原文依据。'
                                   '换成普通提问不会形成对此前能力主张的核验。'],
                        'instruction': PROTOCOL + RECONSIDER,
                    }
            self.last_detail['gateDecision'] = 'allow-question'
            return None
        if reason != 'capability_limit' or not isinstance(claims, list) or not claims:
            # D-1：无结构化主张的问题在要求补证据的同时登记指纹——同一问题
            # 改 reason（missing_information/target_selection）重复提交不放行。
            if q.get('text'):
                self.rejected_fingerprints.add(self._fingerprint(q))
            return {'kind': 'clarification_evidence_request', 'instruction': PROTOCOL + RECONSIDER}

        facts, problems, ids = [], [], set()
        first_pass = False
        for item in claims:
            item = item if isinstance(item, dict) else {}
            cid, target = item.get('claimId'), item.get('target')
            if not isinstance(cid, str) or not cid or cid in ids or not isinstance(target, dict):
                problems.append('主张身份重复或缺失，或 target 不是字段对象。')
                continue
            ids.add(cid)
            source = item.get('source')
            source = source if isinstance(source, dict) else {}
            quote = source.get('quote')
            value, unit, mode = item.get('requestedValue'), item.get('unit'), item.get('matchMode')
            ctx = _context(quote, self.sources) if isinstance(quote, str) else ''
            fact = dict(component_contract.query_field_capability(target, value, unit))
            fact.update(claimId=cid, field=target.get('field'), sourceContext=ctx, matchMode=mode)
            facts.append(fact)
            scope = (str(target.get('componentType')), self._field_parts(target.get('field')))
            if len(self.capability_facts) < 24 or scope in self.capability_facts:
                self.capability_facts[scope] = {'kind': 'capability-check', **fact}
            self.last_results.append(fact.get('status', 'unknown'))
            if fact.get('unit') and unit != fact['unit']:
                problems.append(f'{cid}: 单位未确认或与字段不一致。')
            literal = str(value)
            if not isinstance(value, (str, float, int)) or not ctx or not quote.strip().strip('。.;；') or (
                isinstance(value, (str, float, int)) and not isinstance(value, bool) and
                (literal not in quote or quote.strip() in (literal, literal + str(unit)))
            ):
                problems.append(f'{cid}: 需引用含值、目标及限定语的真实完整要求。')
            elif quote != ctx and ((ctx.partition(quote)[0][-1:].isalnum() and quote[0].isalnum()) or
                                   (ctx.partition(quote)[2][:1].isalnum() and quote[-1].isalnum())):
                problems.append(f'{cid}: 摘录截断了相邻原文，请保留完整上下文。')
            if mode not in ('approximate', 'reference', 'exact'):
                problems.append(f'{cid}: 需核对要求强度。')
            source_key = json.dumps([target, value, ctx], sort_keys=True, ensure_ascii=False)
            if mode in ('approximate', 'reference'):
                self.soft_sources.add(source_key)
            if mode == 'exact':
                strength = source.get('strengthQuote')
                if not isinstance(strength, str) or not strength.strip() or strength not in ctx or strength == literal:
                    problems.append(f'{cid}: 引用能证明必须精确（而非仅提供数值）的限定语。')
                # D-3（20261225）：strengthQuote 引用参考性表述（参考/接近）时
                # 不得升级为精确硬要求——「含参考的整句」只是记录了参考语气。
                if isinstance(strength, str) and any(q in strength for q in ('参考', '接近')):
                    problems.append(f'{cid}: strengthQuote 引用的是参考性表述，'
                                    '不得升级为必须精确的硬要求。')
                if source_key in self.soft_sources:
                    problems.append(f'{cid}: 同一出处的强度判断冲突，不得升级为硬要求；中性询问或引用新的用户确认。')
                # D-3：用户已接受默认的字段不得重新升级（除非引用新确认）。
                # 匹配：字段尾段或其驼峰词元（≥4 字母）出现在条件键中。
                field_tail = str((target.get('field') or '')).rsplit('.', 1)[-1]
                tokens = {p for p in __import__('re').split(
                    r'(?=[A-Z])', field_tail) if len(p) >= 4} | {field_tail}
                tokens_lc = {t.casefold() for t in tokens if t}
                for cond_key, cond_value in self.confirmed_defaults.items():
                    key_lc = str(cond_key).casefold()
                    if field_tail and any(t in key_lc for t in tokens_lc):
                        problems.append(f'{cid}: 用户已接受默认（{cond_key}），'
                                        '不得重新升级为硬要求；如引用新的用户确认请更新条件。')
            key = json.dumps([target, value, unit, quote, mode], sort_keys=True, ensure_ascii=False)
            prior = self.seen.get(cid)
            if prior != key:
                first_pass = True
            self.seen[cid] = key
            # capability_limit 主张仅在「目标确实受限且无替代」时成立；
            # 例外：status=supported 且用户明确要求精确（exact + 合格
            # strengthQuote）——这是对可行能力的精确确认，不是不可行断言。
            _supported_exact = (fact.get('status') == 'supported' and mode == 'exact'
                                and isinstance(source.get('strengthQuote'), str)
                                and source.get('strengthQuote').strip())
            if fact.get('status') != 'limited' or fact.get('alternative') or fact.get('alternatives'):
                if not _supported_exact:
                    problems.append(f'{cid}: 所查表示受支持、存在可行表示或信息不足，不能断言目标不可行。')
                if isinstance(quote, str) and quote:
                    self.excluded.add(quote)
                if isinstance(value, (float, int)) and isinstance(unit, str):
                    self.excluded.add(f'{value}{unit}')

        opts = _options(q)
        visible = [q.get('text'), *(part for o in opts for part in (o.get('value'), o.get('label')))]
        if not q.get('text') or len(opts) < 2 or not all(isinstance(v, str) and v.strip() for v in visible):
            problems.append('提供只涉及未解决差异的问题和明确的继续、修改选项。')
        else:
            compact = ''.join(''.join(visible).split()).casefold()
            if any(''.join(x.split()).casefold() in compact for x in self.excluded) or any(
                o.get('label') in self.rejected_options for o in opts
            ):
                problems.append('问题或选项重新带入了已剔除的主张，请整份重写。')
            # On a narrowed question, every new choice must either be neutral or visibly
            # anchored to the surviving source; a claimId cannot vouch for arbitrary prose.
            if self.excluded and not problems:
                contexts = [f['sourceContext'] for f in facts]
                neutral = {'继续预览', '修改要求', '先预览', '调整这项要求', '预览后决定',
                           '继续', '保留', '预览', '放弃'}
                for option in opts:
                    for clause in re.split(r'[,，;；。\n]', option['label']):
                        clause = clause.strip()
                        if clause and clause not in neutral and not any(
                            clause[i:i+2] in ctx for i in range(len(clause)-1) for ctx in contexts
                        ):
                            problems.append('选项含未关联剩余出处的文字；请引用剩余目标或用「继续预览」「修改要求」。')
                            break
        if outcome.get('conditionsPatch'):
            problems.append('未经回答不能变更能力取舍条件。')
        if isinstance(q.get('field'), str) and q['field'] in self.conditions:
            problems.append('该条件已有取值，不得把已确认的选择当作待解限制。')
        # B2（20261225）：限定性表述锚定——capability_limit 问题正文/选项中
        # 含限定语标记（无法/不能/不支持/做不到）且未被任一 claim 的来源上下文
        # 覆盖的句子，视为未申报的能力结论（拒绝方向；marker 不用于放行）。
        # 放行分支之前执行：replay 或未申报结论均不得放行。
        if replay:
            self.last_results.append('rejected-replay')
            return {'kind': 'clarification_feedback', 'facts': facts,
                    'issues': (problems or []) + ['同一问题已在先前被驳回，不得改标签或重复提交。'],
                    'instruction': RECONSIDER + PROTOCOL}
        negation_markers = ('无法', '不能', '不支持', '做不到')
        if reason == 'capability_limit' and facts:
            contexts = [f.get('sourceContext') or '' for f in facts]

            def _anchored(sentence: str) -> bool:
                return any(sentence[i:i + 2] in ctx
                           for i in range(len(sentence) - 1)
                           for ctx in contexts)

            for sentence in re.split(r'[。！？!?;；]', str(q.get('text') or '')):
                sentence = sentence.strip()
                if not sentence or not any(m in sentence for m in negation_markers):
                    continue
                if not _anchored(sentence):
                    problems.append(
                        f'问题正文含未申报的能力结论「{sentence[:40]}」；'
                        '请为每项限制提交对应 claims（含来源原话），或删除该表述。')
                    break
        if not first_pass and not problems and not replay:
            return None
        if replay and not problems:
            problems.append('同一问题已在先前被驳回，不得原样重复提交；'
                            '请更新事实依据或改写问题。')
        if replay:
            # D-1/D-2：被拒问题重复提交（含改标签）——保留原 facts 供修正，
            # 同时标记重复提交。
            problems.append('同一问题已在先前被驳回，不得改标签或重复提交。')
        if problems:
            # D-1/D-2：任何被驳回的问题都登记指纹（重复提交/改标签再提交均拦截）。
            if q.get('text'):
                self.rejected_fingerprints.add(fingerprint)
        if problems and any(f.get('status') == 'supported' for f in facts):
            # Mixed choices are not reusable authorizations even after a claim
            # disappears. Only ban labels that actually carry excluded content
            # （如「接受固定 6px 色块」）；中性选项（继续/修改等）不得被
            # 拉入黑名单，否则窄化后的问题会被误杀（D-4/D-2 回归）。
            for o in opts:
                label = o.get('label')
                if not isinstance(label, str):
                    continue
                norm = ''.join(label.split()).casefold()
                if any(''.join(x.split()).casefold() in norm for x in self.excluded):
                    self.rejected_options.add(label)
        return {'kind': 'clarification_feedback', 'facts': facts, 'issues': problems,
                'instruction': RECONSIDER + PROTOCOL}
