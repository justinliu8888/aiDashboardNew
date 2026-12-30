"""A（20261226 任务书 §2）：样例证据的共享来源解析入口。

独立、无网络、可单测。输入=服务器确认的请求原文、当前 displayDataPlan、
模型提交的样例行与来源引用；输出=规范化行、每个展示值可回查的证据、
结构化问题（带 dataset/rowKey/field/path）。工具与直接候选共用同一判据。

判定算法（确定性解析，不含意图路由/话术分类）：
1. 原文分块为行级锚段（超长行按句再分），每块携带原文偏移。
2. 每个样例行以 rowKey 值为对象锚点——锚点必须是原文精确词元（前后不
   被字母/数字/下划线扩展），否则该行无归属依据。
3. 行的每个非键字段值必须在「至少一个锚点块」内以词边界精确共现；
   同一字段的不同行不得共享同一锚点证据（值-对象一一对应）。
4. 数值按真实词元核对（3 不得命中 13、0 不得命中 10 或色号）；色号、
   带引号文本、整数/小数各自独立词元化；等价表示（74/74.0）允许。
5. 归属歧义（字段值同时出现在其他对象的锚点块、锚点多处但字段证据
   无法唯一定位）返回未决问题，不假装程序可确定。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field as dc_field

#: 结构化问题原因（稳定枚举，供 TrialIssue.details / 工具观察 / Trace 使用）
PROVENANCE_OK = "OK"
PROVENANCE_MISSING_REF = "EXAMPLE_REF_MISSING"       # userExample 数据集缺来源引用
PROVENANCE_BAD_TARGET = "EXAMPLE_REF_UNKNOWN_DATASET"  # 引用指向未声明的数据集
PROVENANCE_QUOTE_NOT_IN_TEXT = "EXAMPLE_REF_NOT_IN_TEXT"  # 引用片段与原文不符
PROVENANCE_SUBJECT_NOT_FOUND = "EXAMPLE_SUBJECT_NOT_IN_TEXT"  # 行键在原文无归属
PROVENANCE_FIELD_NO_EVIDENCE = "EXAMPLE_FIELD_NO_EVIDENCE"  # 字段值与对象无共现证据
PROVENANCE_FIELD_AMBIGUOUS = "EXAMPLE_FIELD_AMBIGUOUS"      # 归属歧义（需模型补证）
PROVENANCE_ROW_SHARING = "EXAMPLE_ROW_EVIDENCE_SHARED"      # 两行共享同一证据块
PROVENANCE_VALUE_SUBJECT_MISMATCH = "EXAMPLE_VALUE_SUBJECT_MISMATCH"  # 值与对象错配（互换/串行）

MAX_EXAMPLES_ROWS = 50
MAX_EXAMPLE_FIELDS = 16


@dataclass
class FieldEvidence:
    dataset: str
    row_key: str
    field: str
    value: object
    value_type: str
    seg_index: int          # 证据块序号
    span: tuple[int, int]   # 相对真实消息的字符偏移
    stable_key: object
    message_id: str
    subject_span: tuple[int, int]
    field_label: str | None = None
    unit: str | None = None


@dataclass
class ProvenanceResult:
    rows: dict[str, list[dict]] = dc_field(default_factory=dict)
    evidence: list[FieldEvidence] = dc_field(default_factory=list)
    problems: list[dict] = dc_field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def problem(self, path: str, code: str, message: str, **extra) -> None:
        item = {"path": path, "code": code, "message": message, "reason": code}
        item.update(extra)
        self.problems.append(item)


# ---------------------------------------------------------------------------
# 原文分块与词元匹配（确定性）
# ---------------------------------------------------------------------------

def _segments(text: str) -> list[dict]:
    """三层锚段：行级 → 句级 → 短语级（粗到细，供归属回退查找）。

    - 行级：原文非空行（列表/表格/分节行各自成块）；
    - 句级：行内按。！？!?；；切分（短文一行多对象时分离归属）；
    - 短语级：句内按，、切分（逗号并列的重复值对象各自成块）。
    每层保留原文偏移；查找按层回退（粗层被其他对象占用时降层）。
    """
    segments: list[dict] = []
    offset = 0
    for raw_line in text.split("\n"):
        line = raw_line.strip()
        rel = raw_line.find(line) if line else 0
        if not line:
            offset += len(raw_line) + 1
            continue
        line_start = offset + rel
        segments.append({"start": line_start, "end": line_start + len(line),
                         "text": line, "level": 0})
        pos = line_start
        for sent in re.split(r"(?<=[。！？!?；；])", line):
            sent = sent.strip()
            if not sent:
                continue
            s2 = text.find(sent, pos, line_start + len(line) + 1)
            s2 = s2 if s2 >= 0 else pos
            sent_start = s2
            if sent != line:
                segments.append({"start": sent_start, "end": sent_start + len(sent),
                                 "text": sent, "level": 1})
            qpos = sent_start
            for phrase in re.split(r"[，,、]", sent):
                phrase = phrase.strip()
                if not phrase or phrase == sent:
                    continue
                p2 = text.find(phrase, qpos, sent_start + len(sent) + 1)
                p2 = p2 if p2 >= 0 else qpos
                segments.append({"start": p2, "end": p2 + len(phrase),
                                 "text": phrase, "level": 2})
                qpos = p2 + len(phrase)
            pos = sent_start + len(sent)
        offset += len(raw_line) + 1
    return segments


def _value_tokens(value: object, value_type: str | None) -> list[str]:
    """字段值的可接受原文词元形态（等价表示；不做子串泛匹配）。"""
    if value is None:
        return []
    if isinstance(value, bool):
        return ["true" if value else "false"]
    if isinstance(value, (int, float)):
        if isinstance(value, float) and float(value).is_integer():
            return [str(int(value))]
        return [repr(value) if isinstance(value, float) and not value.is_integer()
                else str(value)]
    text = str(value).strip()
    if not text:
        return []
    # 引号包裹值去掉引号壳（引号本身不出现在原文时）
    stripped = text.strip("“”\"'「」『』")
    return [stripped] if stripped else []


def _token_span(seg_text: str, token: str, value_type: str | None) -> tuple[int, int] | None:
    """词边界精确命中：token 是 seg 的子串且边界不被字母/数字/下划线扩展。

    数值类型额外限制两侧不得是数字或小数点（3 不命中 13、0 不命中 10）。
    色号（# 开头）与普通词元只要求非标识符字符边界。
    """
    if not token:
        return None
    numeric = value_type in {"integer", "number", "float"}
    pattern = re.escape(token)
    if numeric and re.fullmatch(r"-?\d+", token):
        pattern += r"(?:\.0+)?"
    for match in re.finditer(pattern, seg_text):
        start, end = match.span()
        left = seg_text[start - 1] if start else ""
        right = seg_text[end] if end < len(seg_text) else ""
        if _is_word(left) or _is_word(right):
            continue
        if numeric and (left in {".", "-", "+", "#"} or right == "."
                        or left.isdigit() or right.isdigit()):
            continue
        return start, end
    return None


def _token_hit(seg_text: str, token: str, value_type: str | None) -> bool:
    return _token_span(seg_text, token, value_type) is not None


def _is_word(ch: str) -> bool:
    # 仅 ASCII 字母/数字/下划线视为标识符字符：中文 isalnum() 为 True，
    # 会把「为0」「常、」等 CJK 邻接误判为边界扩展。
    return bool(ch) and ch.isascii() and (ch.isalnum() or ch == "_")


def _subject_hit(seg_text: str, subject: str) -> bool:
    return bool(subject) and _token_hit(seg_text, subject, None)


# ---------------------------------------------------------------------------
# 共享解析入口
# ---------------------------------------------------------------------------

def resolve_example_provenance(
    user_text: str,
    plan: dict | None,
    examples: dict | None,
    refs: dict | None,
    *,
    request_id: str = "",
    client_message_id: str = "",
    related_messages: dict[str, str] | None = None,
    displayed_keys: dict[str, set[str]] | None = None,
) -> ProvenanceResult:
    """校验样例行与来源引用的归属、值-对象关联，产出结构化证据与问题。

    保留旧输入契约：``examples[datasetId]``（行数组）与
    ``exampleRefs[datasetId]={messageId, quote}``；quote 必须是本轮原文子串。
    归属判定在原文锚段层面做（锚点+字段值共现），quote 不要求抄长文。
    """
    result = ProvenanceResult()
    if not (isinstance(plan, dict) and (plan.get("outputs") or [])):
        return result
    datasets = [d for d in (plan.get("datasets") or []) if isinstance(d, dict)]
    # P0-1（20261227）：id 须为字符串——非字符串 id 产生结构化拒绝而非类型替换
    for i, d in enumerate(datasets):
        _id = d.get("id")
        if _id is not None and not isinstance(_id, str):
            result.problem(
                f"displayDataPlan.datasets[{i}].id", PROVENANCE_BAD_TARGET,
                f"dataset id 类型 {type(_id).__name__} 不合法；"
                "id 必须是非空字符串（如 groups、status 等）")
    ds_ids = {d.get("id") for d in datasets if isinstance(d.get("id"), str)}
    examples = examples if isinstance(examples, dict) else {}
    refs = refs if isinstance(refs, dict) else {}
    origin = client_message_id or request_id or "current"
    messages = {origin: user_text or ""}
    messages.update({k: v for k, v in (related_messages or {}).items()
                     if k and k not in {origin, "current", client_message_id}})
    aliases = {a: origin for a in ("current", client_message_id, request_id) if a}
    all_segs = []
    for mid, content in messages.items():
        for segment in _segments(content):
            segment["message_id"] = mid
            segment["index"] = len(all_segs)
            all_segs.append(segment)

    if len(refs) > 32:
        result.problem("supply.exampleRefs", PROVENANCE_BAD_TARGET, "样例引用数量超过上限 32")
        return result

    known_ids = sorted(str(i) for i in ds_ids if i is not None)
    for ds_id in (refs.keys() | examples.keys()) - ds_ids:
        prefix = "supply.exampleRefs" if ds_id in refs else "supply.examples"
        result.problem(f"{prefix}.{ds_id}", PROVENANCE_BAD_TARGET,
                       f"样例引用指向未知数据集 {ds_id!r}（合法 id：{known_ids}）")

    def locate(ref, path: str, default_message: str = "") -> list[tuple[str, int, int]]:
        if not isinstance(ref, dict):
            result.problem(path, PROVENANCE_MISSING_REF, "来源引用必须是 {messageId, quote} 对象")
            return []
        mid = ref.get("messageId", default_message)
        key = aliases.get(mid, mid) if isinstance(mid, str) and mid else None
        if key not in messages:
            result.problem(f"{path}.messageId", PROVENANCE_QUOTE_NOT_IN_TEXT,
                           "样例只能引用本轮可信用户消息（跨请求/跨目标拒绝）")
            return []
        quote = ref.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            result.problem(f"{path}.quote", PROVENANCE_MISSING_REF, "来源引用必须携带原文片段")
            return []
        ranges = [(key, match.start(), match.end())
                  for match in re.finditer(re.escape(quote), messages[key])]
        if not ranges:
            result.problem(f"{path}.quote", PROVENANCE_QUOTE_NOT_IN_TEXT,
                           "引用片段与本轮用户消息原文不符（可使用多段短引用）")
        return ranges

    # 同一消息内的旧格式短引用仍兼容跨章节；不同数据集锚点和新版多片段严格定界。
    scopes_by_dataset = {}
    for ds_id, ref in refs.items():
        if ds_id not in ds_ids:
            continue
        path = f"supply.exampleRefs.{ds_id}"
        ranges = locate(ref, path)
        if not ranges:
            continue
        extra_scopes = ref.get("scopes", [])
        row_refs = ref.get("rowRefs", {})
        if not isinstance(extra_scopes, list) or len(extra_scopes) > 32:
            result.problem(f"{path}.scopes", PROVENANCE_BAD_TARGET, "scopes 必须是至多 32 个短引用")
            continue
        if not isinstance(row_refs, dict) or len(row_refs) > MAX_EXAMPLES_ROWS:
            result.problem(f"{path}.rowRefs", PROVENANCE_BAD_TARGET, "rowRefs 必须按行键索引")
            continue
        for i, scope in enumerate(extra_scopes):
            ranges.extend(locate(scope, f"{path}.scopes[{i}]", ranges[0][0]))
        scopes_by_dataset[ds_id] = ranges

    distinct_sources = len({tuple(ranges) for ranges in scopes_by_dataset.values()}) > 1

    def inside(mid: str, start: int, end: int, ranges: list[tuple[str, int, int]]) -> bool:
        return any(m == mid and a <= start <= end <= b for m, a, b in ranges)

    # 2) 逐数据集逐行逐字段
    for ds in datasets:
        ds_id = ds.get("id")
        if ds.get("source") != "userExample":
            if ds_id in (examples or {}) or ds_id in refs:
                result.problem(
                    f"supply.examples.{ds_id}", PROVENANCE_BAD_TARGET,
                    f"来源为 {ds.get('source')} 的数据集不使用消息样例")
            continue
        declared_fields = ds.get("fields") if isinstance(ds.get("fields"), dict) else {}
        row_key_field = str(ds.get("rowKey") or "")
        rows = (examples or {}).get(ds_id)
        if not isinstance(rows, list) or not rows:
            result.problem(
                f"supply.examples.{ds_id}", PROVENANCE_MISSING_REF,
                "userExample 数据集必须提供非空样例行数组")
            continue
        if len(rows) > MAX_EXAMPLES_ROWS:
            result.problem(
                f"supply.examples.{ds_id}", PROVENANCE_BAD_TARGET,
                f"样例行数超过上限 {MAX_EXAMPLES_ROWS}")
            continue
        ranges = scopes_by_dataset.get(ds_id)
        if not ranges:
            if ds_id not in refs:
                result.problem(f"supply.exampleRefs.{ds_id}", PROVENANCE_MISSING_REF,
                               "userExample 数据集必须携带来源引用 {messageId, quote}")
            continue
        ref = refs[ds_id]
        scoped = bool(ref.get("scopes")) or distinct_sources
        row_refs = ref.get("rowRefs", {})
        segments = [seg for seg in all_segs if seg["message_id"] == ranges[0][0]
                    or scoped and any(mid == seg["message_id"] for mid, _, _ in ranges)]

        def subject_fields(row, hint):
            """显式身份优先；旧格式只接受行键或有独立字段证据的对象名。"""
            if not isinstance(row, dict):
                return []
            subject_field = hint.get("subjectField")
            if subject_field:
                keys = [subject_field]
            else:
                keys = [row_key_field] + [k for k, value in row.items()
                                         if k != row_key_field and isinstance(value, str)
                                         and not value.strip().startswith("#")
                                         and not re.fullmatch(r"[+\-]?\d+(?:\.\d+)?", value.strip())]
            matches = []
            for key in keys:
                value = row.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                subject = value.strip()
                anchors = [seg for seg in segments if _subject_hit(seg["text"], subject)]
                if anchors:
                    matches.append((key, subject, anchors))
            if not subject_field and matches and matches[0][0] == row_key_field:
                return matches[:1]
            return matches

        norm_rows: list[dict] = []
        row_subjects = []
        for row in rows:
            hint = row_refs.get(str(row.get(row_key_field)), {}) if isinstance(row, dict) else {}
            row_subjects.append(subject_fields(row, hint if isinstance(hint, dict) else {}))
        dataset_subjects = [(choices[0][1], i) for i, choices in enumerate(row_subjects)
                            if len(choices) == 1]
        # 行证据占用表：同一证据块不得服务两行（值-对象一一对应）；
        # 同对象同类型字段已用块表：多字段命中同块 → 歧义。
        seg_owner: dict[int, tuple[str, str]] = {}
        used_type_blocks: dict[tuple[str, str, str], int] = {}
        for r_idx, row in enumerate(rows):
            path_prefix = f"supply.examples.{ds_id}[{r_idx}]"
            if not isinstance(row, dict):
                result.problem(path_prefix, PROVENANCE_FIELD_NO_EVIDENCE,
                               "样例行必须是对象")
                continue
            if len(row) > MAX_EXAMPLE_FIELDS:
                result.problem(path_prefix, PROVENANCE_BAD_TARGET,
                               f"单行字段数超过上限 {MAX_EXAMPLE_FIELDS}")
                continue
            key = row.get(row_key_field)
            row_hint = row_refs.get(str(key), {})
            if not isinstance(row_hint, dict) or not isinstance(row_hint.get("fields", {}), dict):
                result.problem(path_prefix, PROVENANCE_FIELD_AMBIGUOUS, "逐行引用格式错误")
                continue
            row_choices = row_subjects[r_idx]
            if len(row_choices) != 1:
                reason = PROVENANCE_SUBJECT_NOT_FOUND if not row_choices else PROVENANCE_FIELD_AMBIGUOUS
                result.problem(f"{path_prefix}.{row_key_field or 'rowKey'}", reason,
                               "无法唯一确定原文对象，请用 rowRefs.subjectField 指定业务标识")
                continue
            anchor_field, subject, anchor_segs = row_choices[0]
            anchor_seg_ids = {s["index"] for s in anchor_segs}
            norm_row: dict = {}
            fields = row_hint.get("fields", {})
            for fname, value in row.items():
                vtype = str(declared_fields.get(fname) or "") or None
                if fname == row_key_field and fname != anchor_field and isinstance(value, str) \
                        and (fname not in (displayed_keys or {}).get(ds_id, set())):
                    # 仅独立的机器行键可省略取值证据，业务字段必须逐项核对。
                    norm_row[fname] = value
                    continue
                is_anchor_field = fname == anchor_field
                if is_anchor_field and not scoped and fname not in fields:
                    # 旧格式省略逐字段引用时复用对象身份；显式提交的证据不能跳过。
                    norm_row[fname] = value
                    continue
                tokens = _value_tokens(value, vtype)
                if not tokens:
                    # 空值/None：允许（显式缺省），不伪造证据
                    norm_row[fname] = value
                    continue
                # 专属共现：块须同时含本对象锚点与值，且不含其他对象锚点——
                # 粗层（行/句）多对象共存时共现不充分，须降到专属层。
                # 值只出现在其他对象的专属块 → 明确串行；无任何专属块且
                # 粗层有多对象共现 → 歧义。
                # 其他「对象」= 其他行贡献的原文命中词；本行自己的字段值
                # （如该行色号）不构成其他对象锚点。
                other_subjects = [v for (v, ri) in dataset_subjects if ri != r_idx]
                field_refs = None
                label = unit = None
                if fname in fields:
                    field_ref = fields[fname]
                    field_path = f"supply.exampleRefs.{ds_id}.rowRefs.{key}.fields.{fname}"
                    field_refs = locate(field_ref, field_path, ranges[0][0])
                    if not field_refs:
                        continue
                    label = field_ref.get("label")
                    unit = field_ref.get("unit")
                    expected_label = (ds.get("fieldLabels") or {}).get(fname)
                    if (not isinstance(label, str) or not label.strip()
                            or expected_label is not None and label != expected_label
                            or unit is not None and (not isinstance(unit, str) or not unit.strip())):
                        result.problem(field_path, PROVENANCE_FIELD_AMBIGUOUS,
                                       "逐字段证据需给出原文指标名和实际使用的单位")
                        continue
                exclusive, foreign = [], []
                value_positions = {}
                if field_refs:
                    token = re.escape(tokens[0])
                    if is_anchor_field and label == tokens[0]:
                        # 原文用对象名作标签时，同一个词元就是身份和值。
                        evidence_pattern = r"(?<![A-Za-z0-9_])(?P<value>" + token + r")(?![A-Za-z0-9_])"
                    else:
                        evidence_pattern = (re.escape(label) + r"(?:[\s:=：\(（]*|[ \t]*[,，][ \t]*)"
                                            + r"(?P<value>" + token + ")")
                    if unit:
                        evidence_pattern += r"\s*" + re.escape(unit)
                for seg in segments:
                    if seg["index"] not in anchor_seg_ids:
                        continue
                    if field_refs:
                        # 字段名、取值、单位连续对照；引用必须覆盖整段字段证据。
                        loc = None
                        for match in re.finditer(evidence_pattern, seg["text"]):
                            a, b = match.span()
                            if not inside(seg["message_id"], seg["start"] + a,
                                          seg["start"] + b, field_refs):
                                continue
                            if scoped and not inside(seg["message_id"], seg["start"] + a,
                                                     seg["start"] + b, ranges):
                                continue
                            value_start, value_end = match.span("value")
                            if _token_span(seg["text"][value_start:], tokens[0], vtype) == (0, len(tokens[0])):
                                loc = (value_start, value_end)
                                break
                    else:
                        loc = _token_span(seg["text"], tokens[0], vtype)
                        if loc and scoped and not inside(seg["message_id"], seg["start"] + loc[0],
                                                         seg["start"] + loc[1], ranges):
                            loc = None
                    if not loc:
                        continue
                    if any(_subject_hit(seg["text"], o) for o in other_subjects):
                        foreign.append(seg)
                    else:
                        exclusive.append(seg)
                        value_positions[seg["index"]] = loc
                hits = [(seg["index"], seg, seg["level"]) for seg in exclusive]
                if not exclusive:
                    if foreign:
                        # 值只与其他对象共现 → 值-对象错配（互换/串行）
                        holders = sorted({o for o in other_subjects
                                           for seg in foreign
                                           if _subject_hit(seg["text"], o)
                                           and _token_hit(seg["text"], tokens[0], vtype)})
                        result.problem(
                            f"{path_prefix}.{fname}", PROVENANCE_VALUE_SUBJECT_MISMATCH,
                            f"字段值 {value!r} 在原文中只与对象 {holders[:2]} 共现、"
                            f"未与 {subject!r} 共现；请核对该对象在原文中的对应取值"
                            "（疑似与其他对象的取值互换）")
                        continue
                    if field_refs:
                        message = (f"对象 {subject!r} 的逐字段引用未能验证 {fname}={value!r}；"
                                   f"请核对 {field_path}：quote 需在允许范围内覆盖原文的"
                                   "指标名（label）、取值和填写的单位（unit）。")
                    else:
                        message = (f"字段值 {value!r} 在本轮原文中与对象 {subject!r} 无共现依据"
                                   f"（字段 {fname}，类型 {vtype or '未声明'}）；"
                                   "请核对该对象在原文中的对应取值")
                    result.problem(f"{path_prefix}.{fname}", PROVENANCE_FIELD_NO_EVIDENCE, message)
                    continue
                # 证据块不得服务两个不同对象（值-对象一一对应）；查找按
                # 行→句→短语层回退：粗层被其他对象占用时降到更细层。
                # 同一对象的多个同类型字段命中同一块时判歧义（程序无法区分
                # 字段语义——要求模型补短证据或语义映射，不假装可确定）。
                ordered = []
                for seg_key, seg, level in sorted(hits, key=lambda h: h[2]):
                    owner = seg_owner.get(seg_key)
                    if owner is None or owner == (ds_id, subject):
                        ordered.append((seg_key, seg))
                if not ordered:
                    owners = {seg_owner.get(h[0]) for h in hits}
                    owners.discard(None)
                    other = sorted(str(o[1]) for o in owners)[:2]
                    result.problem(
                        f"{path_prefix}.{fname}", PROVENANCE_ROW_SHARING,
                        f"字段值 {value!r} 的共现证据段落已被对象 {other} 占用，"
                        "值-对象对应关系不唯一；请核对归属或拆分引用")
                    continue
                seg_key, seg = ordered[0]
                # 锚点字段（对象身份）不参与同类型歧义：它的值就是对象本身，
                # 与其他字段同块共现是身份证据，不是语义歧义。
                same_type_block = used_type_blocks.get((ds_id, subject, vtype or "string"))
                if not field_refs and not is_anchor_field \
                        and same_type_block is not None and same_type_block == seg_key:
                    result.problem(
                        f"{path_prefix}.{fname}", PROVENANCE_FIELD_AMBIGUOUS,
                        f"对象 {subject!r} 的多个同类型字段命中同一原文段落，"
                        f"程序无法区分字段 {fname} 的语义归属；请提供更精确的引用"
                        "片段或字段-原文语义映射")
                    continue
                seg_owner[seg_key] = (ds_id, subject)
                if vtype is not None and not is_anchor_field:
                    used_type_blocks[(ds_id, subject, str(vtype))] = seg_key
                value_start, value_end = value_positions[seg_key]
                if is_anchor_field and field_refs and tokens[0] == subject:
                    subject_start, subject_end = value_start, value_end
                else:
                    subject_start, subject_end = _token_span(seg["text"], subject, None)
                result.evidence.append(FieldEvidence(
                    dataset=str(ds_id), row_key=subject, field=str(fname),
                    value=value, value_type=vtype or "string", seg_index=seg_key,
                    span=(seg["start"] + value_start, seg["start"] + value_end),
                    stable_key=key, message_id=seg["message_id"],
                    subject_span=(seg["start"] + subject_start, seg["start"] + subject_end),
                    field_label=label, unit=unit))
                norm_row[fname] = value
            norm_rows.append(norm_row)
        result.rows[str(ds_id)] = norm_rows
    return result


def detect_sample_signal(user_text: str, *, min_rows: int = 3) -> dict | None:
    """G2（20261227）：原文行级样例信号——通用结构检测，非行业词/数字特判。

    「数据样例」结构特征：原文中存在 ≥min_rows 个非空段，同段内同时出现
    非数字业务词元与独立数值（形如「分类：数量」「名称 数值」的表/列表行），
    且数值非纯序号（≥3 个互不相同数值）。命中即表示用户明确提供了分类-数值
    样例集合；候选需要行数据而无数据计划/样例时不得以模拟值替代。

    不触发：纯序号、纯尺寸/颜色码段落（无数值+词元共现行结构）、时间、
    百分比说明、款式参考等非行级样例文本。
    """
    if not isinstance(user_text, str) or not user_text.strip():
        return None
    segs = _segments(user_text)
    rows: list[dict] = []
    seen_values: set[str] = set()
    seen_texts: set[str] = set()
    for seg in segs:
        text = seg["text"]
        if text in seen_texts:  # 同一文本（行/句/短语分层产生重复）只计一次
            continue
        # 排除百分比与年份（时间描述不构成数据样例行）
        cleaned = re.sub(r"\d+(?:\.\d+)?\s*%", "", text)
        cleaned = re.sub(r"(?<![\w])(19|20)\d{2}(?![\w])", "", cleaned)
        # 行内须同时有：独立数值词元 + 非数字业务词元
        numbers = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])", cleaned)
        words = [w for w in re.findall(r"[\u4e00-\u9fa5A-Za-z]{2,}", cleaned)]
        if not numbers or not words:
            continue
        # 数值不是行内唯一信息（排除纯数值/序号行），业务词元不全是色号
        if all(w.startswith("#") or all(c in "0123456789ABCDEFabcdef" for c in w)
               for w in words):
            continue
        seen_texts.add(text)
        rows.append({"span": (seg["start"], seg["end"]), "text": text[:80],
                     "values": numbers})
        seen_values.update(numbers)
        if len(rows) >= min_rows and len(seen_values) >= min_rows:
            return {"rowSpanCount": len(rows),
                    "distinctValues": sorted(seen_values, key=len)[:8],
                    "sampleRows": [r["text"] for r in rows[:min_rows]],
                    "spans": [list(r["span"]) for r in rows[:min_rows]]}
    return None
