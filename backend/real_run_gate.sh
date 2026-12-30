#!/bin/zsh
# 20261228 组件222。先 export W（本批次绝对路径）。
# 各专项及 L1：新建 attempt 目录，stamp-offline <dir>，执行检查并落盘，seal-offline <dir>。
# 再 verify-offline；prepare / diagnose / run 另须 export ATTEMPT（独立实验名）。
# diagnose 使用最新 focus-XXXXXXXX：先 stamp-offline，保存 args.txt、run.log、
# results.xml 和 exit（实际退出码），再 seal-offline。focus 不计入最终签收。
set -eu
umask 077
cd -P -- "${0:A:h}"
unset PYTEST_ADDOPTS PYTHONOPTIMIZE
[[ -x .venv/bin/python ]] || { print -u2 'BLOCKED: 缺项目 Python'; exit 2; }
exec .venv/bin/python -I -B - "$@" 3<&0 <<'PY'
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

BACKEND = Path.cwd()
ROOT = BACKEND.parent
EVIDENCE = ROOT / '验收证据'
SOURCE = EVIDENCE / '绑定纠错low-stQyQxlH' / 'snapshot.db'
TRACE = 'trace-5ac6e51fd864458e'
CLI = BACKEND / 'scripts/replay_component_generation.py'
sys.path.insert(0, str(BACKEND))

RING = 'test_component222_ring_closure'
REPAIR = 'test_display_generation_repair'
AUDIT = 'test_component222_audit_contract'
GATES = {
    'four': {'test_chat_streaming': 'real_http_delta_arrives_before_final',
             RING: 'tool_exception_sse_persists_failure',
             'test_component_capability_gaps': 'preview_same_component bound_preview_parity'},
    'G4': {RING: 'anchor_explicit_evidence anchor_explicit_evidence_excluded_by_scope', REPAIR: 'wrong_anchor_reference_and_true_ambiguity original_1927_five_rows'},
    'G5': {RING: 'plan_resolution_by_dependency malformed_plan_returns_field_error', REPAIR: 'unambiguous_plan_only slot_defaults_both_entries'},
    'G6': {RING: 'repair_path_and_attempt_isolation', REPAIR: 'repeated_error_preserves_last_valid local_repair_real_tool_loop repair_rejects_stale_or_unsafe_changes'},
    'G1plan': {RING: 'missing_op_cannot_report_full missing_null_empty_zero_distinct'},
    'G1chart': {RING: 'ring_pipeline_first_divergence browser_empty_ring_rejected_then_repaired valid_empty_and_non_device_series'},
    'G3': {RING: 'tool_exception_sse_persists_failure review_identity_and_last_valid', REPAIR: 'declared_outputs_none_projection_survives',
           'test_display_projection_g3': 'consumers_must_read_fields_in_projected_rows chart_title_checks_dynamic_slot totals_match_their_own_placeholder_positions static_series_is_preserved_beside_dynamic_series table_checks_every_declared_field_of_each_row'},
    'G7cli': {'test_real_run_gate': ('real_gate_propagates_failures_without_network offline_evidence_fails_closed '
                                    'diagnose_archives_failure_without_final_admission diagnose_preflight_never_sends '
                                    'distinct_attempts_keep_independent_evidence concurrent_wrappers_do_not_duplicate_archive '
                                    'prepare_refuses_invalid_environment'),
              AUDIT: 'replay_tracks_actual_source workbench_cli_reads_three_previews_without_changing_draft',
              'test_replay_component_protocol': 'sse_wire_contract snapshot_reconciliation disconnect_preserves_committed_state_in_diagnostics cli_verifies_failure_without_passing_business production_route_and_sqlite_agree'},
    'G7fault': {'test_component222_browser_probe': 'browser_single_faults_rejected original_reopen_and_source_only_counterfactual source_resolution_controls w_reversed_ring_declarations w_tooltip_semantics',
                REPAIR: 'oracle_detects_each_visible_fault'},
    'G2': {REPAIR: '1927_stream_review_reopen_chrome',
           'test_device_status_template_react': ('g2_template_react_recovers_and_reviews_without_candidate_reemission '
                                                'g2_invalid_template_input_keeps_report_unchanged')},
    'related': {'test_' + name: '' for name in ('source_provenance_contract example_evidence_and_outcome '
        'display_data_plan component222_sample_integrity generation_retry_contract trial_workspace react_workflow '
        'display_review chat_streaming layout_clarification_replay table_cell_parts').split()},
    'convergence': {**{'test_' + name: '' for name in (
        'review_convergence review_render_evidence generation_terminal generation_replay_matrix '
        'structured_requirement_trace display_metric_contract omission_quote_patch agent_tool_receipts trial_table_pie_repair '
        'device_status_template_react '
        'natural_display_measurements compact_program_review '
        'component222_browser_probe display_review generation_preflight generation_retry_contract '
        'component_generation_followup replay_component_protocol real_run_gate component222_audit_contract review_audit').split()},
        RING: 'tool_exception_sse_persists_failure', REPAIR: '1927_stream_review_reopen_chrome'},
}
OFFLINE_LABELS = ('check-config', *GATES, 'l1')
L1_CHECKS = {'L1.能力账本门禁', 'L1.六关键节点', 'L1.pytest全量', 'L1.Node协议测试', 'L1.K30覆盖映射'}
RING_FAULTS = ('one-ring-empty', 'both-rings-empty', 'no-sweep', 'wrong-value')
VISIBLE_FAULTS = {
    'both-empty': ('OUTER_ROWS', 'OUTER_COLOR INNER_ROWS INNER_COLOR OUTER_GEOMETRY INNER_GEOMETRY LABEL_CONTENT LABEL_STYLE LABEL_VISIBILITY RING_GAP CENTER_TOTAL LAYOUT TOOLTIP_CONTENT TOOLTIP_EXIT'),
    'inner-empty': ('INNER_ROWS', 'INNER_COLOR INNER_GEOMETRY RING_GAP TOOLTIP_CONTENT'),
    'hidden-zero': ('OUTER_ROWS', 'OUTER_COLOR OUTER_GEOMETRY'),
    'inner-static': ('INNER_ROWS', 'INNER_GEOMETRY TOOLTIP_CONTENT'),
    'row-order': ('TABLE_ROWS', 'TABLE_SWATCH'),
    'swapped-color': ('OUTER_COLOR', 'INNER_COLOR LABEL_STYLE'),
    'center-static': ('CENTER_TOTAL', ''), 'right-static': ('RIGHT_TOTAL', ''),
    'swatch-as-hex': ('TABLE_SWATCH', ''), 'sticky-tooltip': ('TOOLTIP_EXIT', ''),
    'label-clip': ('LABEL_VISIBILITY', ''),
    'missing-zero-row': ('TABLE_ROWS', 'TABLE_SWATCH TABLE_STYLE LAYOUT'),
}


class Blocked(Exception):
    pass


def need(condition, message):
    if not condition:
        raise Blocked(message)


def directory(path):
    need(path.is_dir() and path.resolve() == path and not path.is_symlink(),
         f'不是规范的普通目录: {path}')
    return path


def work_paths(action):
    global W, A, R, DELTA
    raw = os.environ.get('W', '')
    W = Path(raw)
    need(W.is_absolute() and raw == str(W) and W.parent == EVIDENCE,
         f'必须显式 export 项目验收证据下本批次的规范绝对 W: {EVIDENCE}/<batch>')
    directory(EVIDENCE)
    directory(W)
    need(not any(os.path.lexists(W / name) for name in (
         'run-offline-collected.sh', 'real-run', '74-to-75', 'snapshot.db', 'real-run.lock')),
         'W 是旧证据或源库目录；请为本批次创建新 W')
    if action not in {'prepare', 'diagnose', 'run'}:
        return
    name = os.environ.get('ATTEMPT', '')
    need(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', name), '必须 export 安全单段 ATTEMPT')
    attempts = W / 'attempts'
    if os.path.lexists(attempts):
        directory(attempts)
    A = attempts / name
    R = A / 'real-run'
    DELTA = A / '74-to-75'


def run_identity():
    return {str(path): [info.st_dev, info.st_ino] for path in (W, A, R)
            for info in (directory(path).stat(),)}


def file(path):
    need(path.is_file() and not path.is_symlink() and path.stat().st_size > 0,
         f'缺少非空普通文件: {path}')
    return path


def load(path):
    return json.loads(file(path).read_text(encoding='utf-8'))


def sha(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def atomic_new(path, data):
    # Atomic publication without replacing an existing record.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.gate-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, sort_keys=True, indent=2)
            stream.write('\n')
        os.link(name, path)
    finally:
        os.unlink(name)


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, timeout=30)


CODE_EXT = {'.py', '.sh', '.js', '.cjs', '.mjs', '.ts', '.tsx', '.jsx', '.css',
            '.html', '.json', '.jsonc', '.toml', '.cfg', '.ini', '.txt', '.md', '.yaml', '.yml', '.lock'}


def digest_map(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def worktree():
    paths = git('ls-files', '-z', '--cached', '--others', '--exclude-standard', '--',
                'backend', 'frontend', '验收测试').split(b'\0')
    entries = {}
    for raw in sorted(set(paths) - {b''}):
        rel = Path(os.fsdecode(raw))
        if any(p.startswith(('.', '$')) or p in {'__pycache__', 'node_modules', 'logs', 'render'}
               for p in rel.parts) or rel.suffix not in CODE_EXT:
            continue
        path = ROOT / rel
        need(not path.is_symlink(), f'源码范围不接受符号链接: {rel}')
        entries[rel.as_posix()] = sha(path) if path.is_file() else None
    need('backend/real_run_gate.sh' in entries, '工作树摘要缺门禁脚本')
    return {'head': git('rev-parse', 'HEAD').decode().strip(), 'sha256': digest_map(entries), 'files': entries}


def attempt_label(path):
    for label in (*OFFLINE_LABELS, 'focus', 'assertion-audit'):
        if re.fullmatch(re.escape(label) + r'[-.][A-Za-z0-9_-]+', path.name):
            return label
    raise Blocked(f'未知离线关卡目录: {path.name}')


def attempt_path(raw):
    path = Path(raw)
    need(path.parent == W and path == path.resolve() and path.is_dir(), f'尝试目录必须直接位于 W: {path}')
    attempt_label(path)
    return path


def evidence_files(path, label):
    if label == 'check-config':
        return [path / gate / name for gate in GATES for name in ('exit', 'args.txt', 'run.log')]
    if label == 'assertion-audit':
        return [path / name for name in ('exit', 'args.txt', 'run.log')]
    if label == 'l1':
        batches = list(path.glob('level01_*'))
        need(len(batches) == 1 and batches[0].is_dir() and not batches[0].is_symlink(), 'L1 必须恰好一个本批目录')
        b = batches[0]
        names = ['批次.json', '检查结果.json', '覆盖账本.json', '节点映射.json', '证据清单.json',
                 'audit/backend.xml', 'audit/critical.xml', 'node-results.json']
        return [path / name for name in ('args.txt', 'validate.exit', 'run.exit', 'ledger.exit',
                                         'validate.log', 'run.log', 'ledger.log', 'after.txt')] + [b / n for n in names]
    paths = [path / n for n in ('exit', 'args.txt', 'results.xml', 'run.log')]
    if label in {'four', 'G1chart', 'G7fault', 'G2', 'convergence', 'focus', 'related', 'G7cli'}:
        browser = path / 'browser'
        if label in {'four', 'G1chart', 'G7fault', 'G2', 'convergence'} or os.path.lexists(browser):
            directory(browser)
            paths += [p for p in browser.rglob('*') if not p.is_dir() or p.is_symlink()]
    return paths


def manifest(path, label, since):
    result = {}
    for p in evidence_files(path, label):
        # A successful browser command can have an empty stderr log.
        logged = p if p.name in {'stderr.log', 'after.txt'} and p.is_file() and not p.is_symlink() else file(p)
        need(p.resolve() == p and logged.stat().st_mtime_ns >= since,
             f'证据不是本次采集: {p}')
        result[p.relative_to(path).as_posix()] = sha(p)
    return result


def stamp(path):
    need(all(p.is_dir() and not p.is_symlink() and not any(p.iterdir())
             for p in path.iterdir()), '采集前尝试目录必须为空（可含空子目录）')
    atomic_new(path / 'gate-start.json', dict(work=str(W), attempt=path.name,
               code=worktree(), startedNs=time.time_ns()))


def start_record(path, code):
    start = load(path / 'gate-start.json')
    need(start['work'] == str(W) and start['attempt'] == path.name, f'旧批次或尝试身份不符: {path.name}')
    need(start['code'] == code, f'{path.name}: 源码已变，须在最终工作树复跑')
    need(0 < start['startedNs'] <= time.time_ns(), f'{path.name}: 无效的采集时间')
    return start


def seal(path):
    start = start_record(path, worktree())
    files = manifest(path, attempt_label(path), start['startedNs'])
    need(start['code'] == worktree(), '封存期间源码变化')
    atomic_new(path / 'gate-seal.json', {'startSha256': sha(path / 'gate-start.json'), 'files': files})


def junit(path):
    root = ET.parse(file(path)).getroot()
    suites = [root] if root.tag == 'testsuite' else list(root)
    need(suites and all(s.tag == 'testsuite' for s in suites), f'无效 JUnit: {path}')
    nodes = set()
    for suite in suites:
        cases = suite.findall('testcase')
        need(int(suite.attrib['tests']) == len(cases) and cases
             and all(int(suite.attrib.get(k, '0')) == 0 for k in ('failures', 'errors', 'skipped')),
             f'JUnit 为空、计数不符、失败或跳过: {path}')
        for case in cases:
            need(not any(c.tag in {'failure', 'error', 'skipped'} for c in case), f'JUnit 非 PASS: {path}')
            name = case.attrib['name']
            module = next((part for part in case.attrib['classname'].split('.') if part.startswith('test_')), '')
            key = module, name
            need(module and name and key not in nodes, f'JUnit 节点身份为空或重复: {key}')
            nodes.add(key)
    return nodes


def has_nodes(nodes, expected, label):
    for module, funcs in expected.items():
        available = {name.partition('[')[0] for mod, name in nodes if mod == module}
        need(available and {'test_' + n for n in funcs.split()} <= available,
             f'{label}: 缺实际收集节点 {module}::{funcs}')


def config_nodes(label, listing):
    need(label in GATES, f'未知专项: {label}')
    nodeids = [line.strip() for line in listing if re.match(r'^tests/test_[^/]+\.py::', line)]
    nodes = set()
    for node in nodeids:
        path, name = node.split('::', 1)
        func, mark, params = name.partition('[')
        nodes.add((Path(path).stem, func.rsplit('::', 1)[-1] + mark + params))
    need(len(nodes) == len(nodeids), f'{label}: 配置收集节点重复')
    has_nodes(nodes, GATES[label], label)
    need({module for module, _ in nodes} == set(GATES[label]), f'{label}: 收集了未声明的测试模块')
    from importlib import import_module
    coverage = import_module('验收测试.lib.l1_adapter').k_coverage(nodeids)
    need(not coverage['unmappedNodeIds'], f"{label}: K 未映射 {coverage['unmappedNodeIds']}")
    print(f'{label}: collected={len(nodeids)}; gate=ok; K unmapped=0')
    return nodes


def config_evidence(path):
    nodes = {}
    for label in GATES:
        pass_exit(path / label / 'exit')
        with file(path / label / 'run.log').open(encoding='utf-8') as listing:
            nodes[label] = config_nodes(label, listing)
    return nodes


def ring_values(facts):
    need(facts['status'] == 'ok' and len(facts['charts']) == 1, 'Chrome 未生成目标图表')
    rings = facts['charts'][0]['pieLayouts']
    need(len(rings) == 2, 'Chrome 未读取两圈')
    return [[(item['name'], item['value']) for item in ring['items']] for ring in rings]


def browser_evidence(path, label):
    browser = path / 'browser'
    if label == 'four':
        for driver in ('gap-preview-mutation-driver.cjs', 'bound-preview-parity-driver.cjs'):
            events = [json.loads(line) for line in file(browser / f'{driver}.ndjson').read_text().splitlines()]
            need(any(row['event'] == 'chrome.response' and row.get('url', '').startswith('/api/')
                     and 200 <= row.get('status', 0) < 300 for row in events), f'four: 缺 Chrome API 响应: {driver}')
            need(file(browser / f'{driver}.png').read_bytes().startswith(b'\x89PNG\r\n\x1a\n'),
                 f'four: 缺 Chrome 截图: {driver}')
    good = list(zip(('正常', '故障', '危险', '未知'), (74, 13, 3, 5)))
    if label == 'G1chart':
        for fault in RING_FAULTS:
            healthy = load(browser / f'{fault}-good.json')
            bad = load(browser / f'{fault}-bad.json')
            need(ring_values(healthy) == [good, good], f'Chrome 健康双环不符: {fault}')
            need(all(item['visibleSector'] is True for layout in healthy['charts'][0]['pieLayouts']
                     for item in layout['items']), f'Chrome 健康样本扇区不可见: {fault}')
            rings = ring_values(bad)
            if fault == 'no-sweep':
                layout = bad['charts'][0]['pieLayouts'][1]
                need(rings == [good, good] and all(item['visibleSector'] is False for item in layout['items']),
                     'Chrome 无可见扇区变异未触发')
            else:
                expect = {'both-rings-empty': [[], []], 'one-ring-empty': [good, []],
                          'wrong-value': [good, [('正常', 75), *good[1:]]]}[fault]
                need(rings == expect, f'Chrome 变异未命中: {fault}')
        for empty in (True, False):
            expect = [([] if empty else good), [('备用件', 9)]]
            need(ring_values(load(browser / f'empty-{empty}.json')) == expect, 'Chrome 空态或非设备对照不符')
    if label == 'G7fault':
        controls = ('baseline', 'reopen', 'counterfactual', 'renamed-fields', 'decoy-first',
                    'inner-static-before', 'center-static-before', 'right-static-before')
        for name in (*controls, *VISIBLE_FAULTS):
            row = load(browser / name / 'result.json')
            checks = row['checks']
            need(row['chrome'] and row['facts'] and checks['RENDER'] is True
                 and all(type(v) is bool for v in checks.values()), f'缺 Chrome 实测结果: {name}')
            failed = {k for k, v in checks.items() if not v}
            rc = file(browser / name / 'exit').read_text().strip()
            if name in VISIBLE_FAULTS:
                primary, related = VISIBLE_FAULTS[name]
                need(rc == '1' and failed == {primary, *related.split()}, f'负例未命中指定检查: {name}')
            else:
                need(rc == '0' and not failed and checks.get('TOOLTIP_EXIT') is True,
                     f'健康、重开或动态对照不通过: {name}')
    if label == 'G2':
        # The end-to-end test must export the actual reopen and source-change observations.
        end = load(browser / 'end-to-end.json')
        replay = source_contract()
        for key in ('reportId', 'targetId', 'baseVersion', 'textChars', 'textSha256'):
            need(end[key] == replay[key], f'G2 输入身份不符: {key}')
        need(end['requestId'] and end['traceId'] and end['previewId'] and end['engine'] == 'chrome', 'G2 链路身份不全')
        for key, normal, total in [('baseline', 74, 95), ('counterfactual', 75, 96)]:
            phase = end[key]
            values = [normal, 13, 3, 5]
            need(phase['sourceValues'] == [*values, 0] and phase['rings'] == [values, values]
                 and phase['centerTotal'] == phase['sideTotal'] == total
                 and phase['hoverCount'] == 8 and phase['hoverRestored'] is True, f'G2 Chrome 事实不符: {key}')
            shot = browser / phase['screenshot']
            need(shot.resolve().parent == browser and shot.suffix == '.png'
                 and file(shot).read_bytes().startswith(b'\x89PNG\r\n\x1a\n'), f'G2 缺实际截图: {key}')


def pass_exit(path):
    need(file(path).read_text().strip() == '0', f'实际退出非零: {path}')


def sealed_attempt(path, code):
    start = start_record(path, code)
    files = manifest(path, attempt_label(path), start['startedNs'])
    need(load(path / 'gate-seal.json') == {'startSha256': sha(path / 'gate-start.json'), 'files': files},
         f'{path.name}: 封存后证据改动')
    return start, files


def test_evidence(path, label):
    pass_exit(path / 'exit')
    nodes = junit(path / 'results.xml')
    if label != 'focus':
        has_nodes(nodes, GATES[label], label)
        browser_evidence(path, label)
    return nodes


def assertion_evidence(before):
    from types import SimpleNamespace
    from scripts import audit_component222_assertions as audit
    review = W / 'assertion-review.json'
    mutations = directory(W / 'mutations')
    paths = [review, *(p for p in mutations.rglob('*') if not p.is_dir() or p.is_symlink())]

    def hashes():
        result = {}
        for path in paths:
            need(file(path).resolve() == path and path.stat().st_mtime_ns <= before,
                 f'弱断言证据必须在本轮 L1 前落盘: {path}')
            result[path.relative_to(W).as_posix()] = sha(path)
        return result

    initial = hashes()
    risks = audit._verify(SimpleNamespace(root=ROOT, work=W, run=mutations, review=review))
    need(risks > 0 and initial == hashes(), '弱断言证据在核验期间变化或为空')
    return {'risks': risks, 'sha256': digest_map(initial)}


def l1_evidence(attempt, all_special):
    for name in ('validate.exit', 'run.exit', 'ledger.exit'):
        pass_exit(attempt / name)
    batch, = attempt.glob('level01_*')
    from 验收测试.lib.l1_capabilities import CAPABILITIES
    from 验收测试.lib.l1_ledger import annotate, collect_results, gate_problems, verify_batch_identity
    from 验收测试.lib.l1_adapter import k_coverage

    problems = verify_batch_identity(batch)
    need(not problems, f'L1 批次身份或证据不符: {problems[:3]}')
    meta = load(batch / '批次.json')
    need(meta['mode'] == 'fake' and meta['layer'] == 1 and meta['status'] == 'completed'
         and meta['capIds'] == sorted(CAPABILITIES) and CAPABILITIES, '不是本轮 L1 全量')
    path = W / 'l1-path.txt'
    need(Path(file(path).read_text().strip()).resolve() == batch, 'l1-path.txt 未指向最新本轮 L1')
    full = junit(batch / 'audit/backend.xml')
    critical = junit(batch / 'audit/critical.xml')
    need(all_special <= full and len(critical) == 6 and critical <= full, 'L1 缺专项或六关键节点')
    nodes = load(batch / 'node-results.json')['results']
    need(nodes and all(r['status'] == 'passed' and r['name'] and r['matchedName'] == r['name'] for r in nodes)
         and len({(r['file'], r['name']) for r in nodes}) == len(nodes), 'Node 实际结果缺失、失败、跳过或身份冲突')
    expected_node_files = {f'frontend/验证/{p.name}' for p in (ROOT / 'frontend/验证').glob('*.test.cjs')}
    need(expected_node_files == {r['file'] for r in nodes}, 'Node 全量文件集合不符')
    checks = load(batch / '检查结果.json')
    need(len(checks) == len(L1_CHECKS) and {r['checkId'] for r in checks} == L1_CHECKS
         and all(r['status'] == 'PASS' for r in checks), 'L1 实际检查未全绿')
    mapped = load(batch / '节点映射.json')
    for name, count in (('full', len(full)), ('critical', len(critical)), ('node', len(nodes))):
        row = meta['runs'][name]
        need(row['exitCode'] == row['failed'] == row['skipped'] == 0
             and row['passed'] == row['total'] == count, f'L1 {name} 汇总与原始结果不符')
    need(meta['collect']['pytestNodes'] == len(full) and meta['kCoverage']['unmappedCount'] == 0
         and mapped['unmappedNodeIds'] == [], 'L1 实际收集计数或 K 映射未通过')
    result = collect_results(batch)
    full_ids = list(result['pytest'])
    need(len(full_ids) == len(full) and all(not item.get('conflict') for item in result['pytest'].values())
         and not k_coverage(full_ids)['unmappedNodeIds'], 'L1 K 映射离线复算未通过')
    ledger = load(batch / '覆盖账本.json')
    need(ledger == annotate(CAPABILITIES, result) and not gate_problems(ledger)
         and meta['capability']['gateProblemCount'] == 0 and meta['capability']['gateProblems'] == []
         and ledger['branchTotal'] == ledger['branchPass'] > 0
         and ledger['branchFail'] == ledger['branchSkip'] == ledger['branchMissing'] == 0,
         'L1 账本离线复算不符或有未通过分支')
    # Do not admit newly added blockers: compare to the frozen pre-task registry.
    baseline = git('show', 'HEAD:验收测试/lib/l1_capabilities.py').decode()
    for cap, entry in ledger['ledger'].items():
        if entry['blocker']:
            need(json.dumps(entry['blocker'], ensure_ascii=False)[1:-1] in baseline,
                 f'L1 新增受阻: {cap}')
    return {'batch': batch.name, 'backend': len(full), 'node': len(nodes), 'branches': ledger['branchPass']}


def verify_offline():
    code = worktree()
    attempts = {label: [] for label in OFFLINE_LABELS}
    for path in W.iterdir():
        # Do not treat independently named red/mutation sub-runs as whole-gate attempts.
        match = re.fullmatch(r'(' + '|'.join(attempts) + r')-(?:(?:final|verify|pass)-)?[A-Za-z0-9]{8}', path.name)
        if match:
            attempts[match[1]].append(directory(path))
    recorded, all_special = {}, set()
    selected = {}
    for label, candidates in attempts.items():
        need(candidates, f'缺关卡证据: {label}')
        path = max(candidates, key=lambda p: ((p / 'gate-start.json').stat().st_mtime_ns
                   if (p / 'gate-start.json').is_file() else p.stat().st_mtime_ns, p.name))
        start, files = sealed_attempt(path, code)
        if label == 'l1':
            need(start['startedNs'] >= max(v['sealedNs'] for v in recorded.values()), 'L1 必须在所有专项封存后执行')
            counts = l1_evidence(path, all_special)
            assertion = assertion_evidence(start['startedNs'])
        elif label == 'check-config':
            selected = config_evidence(path)
            counts = {gate: len(nodes) for gate, nodes in selected.items()}
        else:
            nodes = test_evidence(path, label)
            need(nodes == selected[label], f'{label}: 实测节点与 check-config 不一致')
            all_special.update(nodes)
            counts = {'pytest': len(nodes)}
        recorded[label] = dict(attempt=path.name, startedNs=start['startedNs'],
                               sealedNs=(path / 'gate-seal.json').stat().st_mtime_ns,
                               sourceSha256=start['code']['sha256'], files=files, counts=counts)
    need(code == worktree(), '核验期间源码变化')
    return dict(schema=2, status='PASS', work=str(W), code=code, attempts=recorded, assertionAudit=assertion,
                source=source_contract(), l1PathSha256=sha(W / 'l1-path.txt'))


def verify_focus():
    candidates = [p for p in W.iterdir() if re.fullmatch(r'focus-[A-Za-z0-9]{8}', p.name)]
    need(candidates, '缺少已封存的 focus-XXXXXXXX 定向检查')
    path = max(candidates, key=lambda p: (p.lstat().st_mtime_ns, p.name))
    directory(path)
    code = worktree()
    sealed_attempt(path, code)
    seal_path = path / 'gate-seal.json'
    nodes = test_evidence(path, 'focus')
    need(code == worktree(), '定向证据核验期间源码变化')
    return dict(focus=path.name, sourceSha256=code['sha256'], sealSha256=sha(seal_path), tests=len(nodes))


def source_contract():
    file(CLI)
    file(SOURCE)
    need(SOURCE.resolve() == SOURCE, '来源路径不得经符号链接')
    from scripts import replay_component_generation as replay
    try:
        sample = replay._read_source(str(SOURCE), TRACE)
    except SystemExit as exc:
        raise Blocked(str(exc)) from exc
    result = dict(reportId=sample['report_id'], targetId=sample['target_id'], baseVersion=sample['base_version'],
                  textChars=len(sample['text']), textSha256=hashlib.sha256(sample['text'].encode()).hexdigest(),
                  definitionSha256=hashlib.sha256(replay._norm_def_bytes(sample['definition_json'])).hexdigest(),
                  source=str(SOURCE), trace=TRACE)
    need(tuple(result.values())[:6] == (replay.REPORT_ID, replay.TARGET_ID, replay.BASE_VERSION,
         replay.TEXT_CHARS, replay.TEXT_SHA256, replay.DEF_SHA256), '冻结来源身份、原文或基线摘要不符')
    return result


def prepared(source):
    p = load(R / 'prepare.json')
    db = file(R / 'isolated.db')
    need(db.stat().st_nlink == 1 and not db.samefile(SOURCE)
         and p['db'] == str(db) and all(p[k] == v for k, v in source.items()),
         'prepare 与本轮冻结来源不一致')
    from scripts import replay_component_generation as replay
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
        row = conn.execute('SELECT r.current_version, v.definition_json FROM reports r JOIN report_versions v '
                           'ON r.report_id=v.report_id AND r.current_version=v.version WHERE r.report_id=?',
                           (source['reportId'],)).fetchone()
    need(row and row[0] == source['baseVersion'] and hashlib.sha256(replay._norm_def_bytes(row[1])).hexdigest()
         == source['definitionSha256'], '隔离库基线与 prepare 不一致')


def preflight(node_binary='node'):
    node = shutil.which(node_binary)
    need(node, 'PATH 中缺 Node；请先启用项目可用的 Node')
    chrome = '''const {chromium}=require("playwright");
    (async()=>{const b=await chromium.launch({channel:"chrome",headless:true});
    try{console.log(b.version())}finally{await b.close()}})().catch(e=>{console.error(e);process.exitCode=1});'''
    subprocess.run([node, '-e', chrome], cwd=ROOT / 'frontend', check=True, timeout=45)
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))


def cli_env(real):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('REPORT_', 'PYTHON'))}
    env.update(AGENT_IMPL='real' if real else 'fake', REPORT_TEST_SUPPORT='0' if real else '1',
               REPORT_IDENTITY_MODE='demo', REPORT_ENV_FILE=str(BACKEND / '.env' if real else R / 'no.env'),
               REPORT_SESSION_DB_PATH=str(R / 'isolated.db'), REPORT_LOG_DIR=str(R / 'logs'),
               REPORT_RENDER_ARTIFACT_DIR=str(R / 'render'))
    if real:
        env.update(NO_PROXY='localhost,127.0.0.1', REPORT_DESIGN_MODEL='glm-5.3-flash',
                   REPORT_DESIGN_REASONING_EFFORT='max', REPORT_LLM_TEMPERATURE='0.2',
                   REPORT_LLM_DESIGN_TIMEOUT='1200', REPORT_ROUND_DEADLINE_SECONDS='1200',
                   REPORT_ROUND_MODEL_BUDGET='16')
        if os.environ.get('REPORT_FORBID_REAL_MODEL') == '1':
            env['REPORT_FORBID_REAL_MODEL'] = '1'
    else:
        env['REPORT_FORBID_REAL_MODEL'] = '1'
    return env


def render_config():
    file(BACKEND / '.env')
    # Read the same settings as run without importing the server or printing credentials.
    probe = '''import json, os, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from app.config import get_settings
s = get_settings()
valid = s.agent_impl == 'real' and s.model_available and all(
    actual == Path(os.environ[key]) for actual, key in (
        (s.session_db_path, 'REPORT_SESSION_DB_PATH'), (s.log_dir, 'REPORT_LOG_DIR'),
        (s.render_artifact_dir, 'REPORT_RENDER_ARTIFACT_DIR')))
if not valid or s.render_timeout_seconds <= 0:
    sys.exit(2)
print(json.dumps([s.node_binary, s.render_timeout_seconds]))
'''
    env = cli_env(True)
    need(env.get('REPORT_FORBID_REAL_MODEL') != '1', '当前环境禁止真实模型')
    result = subprocess.run([sys.executable, '-I', '-B', '-c', probe], env=env,
                            capture_output=True, text=True, timeout=20)
    need(result.returncode == 0 and result.stdout.strip(), '配置不可用：请核对 .env、真实模型凭据及隔离路径')
    return json.loads(result.stdout)


def worker_preflight(node_binary, render_timeout):
    # The real worker only needs the static page. Do not start the app or open the database.
    probe = '''import asyncio, sys, threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, str(Path.cwd()))
from app.services.preview_renderer import PreviewRenderer, RenderTimeoutError

class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

frontend, scratch, node, timeout = sys.argv[1:]
with ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=frontend)) as server:
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
    thread.start()
    try:
        renderer = PreviewRenderer(SimpleNamespace(
            render_base_url=f'http://127.0.0.1:{server.server_port}', node_binary=node,
            render_artifact_dir=Path(scratch) / 'render', render_timeout_seconds=float(timeout),
            render_max_concurrency=1))
        result = asyncio.run(renderer.preflight())
        if result.get('status') != 'ok' or result.get('probe') != {'browserReady': True, 'httpStatus': 200}:
            sys.exit(4)
    except RenderTimeoutError:
        sys.exit(3)
    finally:
        server.shutdown()
        thread.join()
'''
    node = shutil.which(node_binary)
    need(node, '渲染 worker 预检：缺少配置的 Node')
    timeout = min(render_timeout, 45)
    with tempfile.TemporaryDirectory(prefix='gate-render-') as scratch:
        tmp = Path(scratch)
        env = cli_env(False)
        env.pop('AI_ACCESS_TOKEN', None)
        env.update(REPORT_ENV_FILE=str(tmp / 'no.env'), REPORT_SESSION_DB_PATH=str(tmp / 'unused.db'),
                   REPORT_LOG_DIR=str(tmp / 'logs'), REPORT_RENDER_ARTIFACT_DIR=str(tmp / 'render'),
                   TMPDIR=scratch, NO_PROXY='localhost,127.0.0.1')
        try:
            result = subprocess.run([sys.executable, '-I', '-B', '-c', probe, str(ROOT / 'frontend'),
                                     scratch, str(Path(node).absolute()), str(timeout)],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=timeout + 5)
        except subprocess.TimeoutExpired:
            raise Blocked('渲染 worker 预检超时') from None
        need(result.returncode == 0, {3: '渲染 worker 预检超时', 4: '渲染 worker 预检未确认试做页就绪'}
             .get(result.returncode, '渲染 worker 预检失败：请检查 worker、Chrome 及本地试做页'))


def cli(step, *args, real=False):
    with (R / f'{step}.log').open('x', encoding='utf-8') as log:
        try:
            ret = subprocess.run([sys.executable, '-u', '-B', str(CLI), step, '--work', str(R),
                                  *map(str, args)], env=cli_env(real), stdout=log, stderr=subprocess.STDOUT,
                                 timeout=1260 if real else 300).returncode
            return ret if ret >= 0 else 128 - ret
        except subprocess.TimeoutExpired:
            print('FAIL: CLI timeout', file=log)
            return 124
        except OSError as exc:
            print(f'BLOCKED: {exc}', file=log)
            return 127


def state(code=None, status=None):
    return {'status': status or ('NOT_RUN' if code is None else 'PASS' if code == 0 else 'FAIL'), 'exitCode': code}


def prepare():
    need(not os.path.lexists(A), 'ATTEMPT 已存在，禁止重复 prepare')
    source = source_contract()
    preflight()
    A.parent.mkdir(exist_ok=True)
    directory(A.parent)
    A.mkdir()  # Atomic reservation, including partial and failed prepares.
    R.mkdir()
    identity = run_identity()
    rc = cli('prepare', '--source', SOURCE, '--trace', TRACE)
    status = state(rc)
    if rc == 0:
        try:
            prepared(source)
        except (Blocked, OSError, ValueError, KeyError, sqlite3.Error) as exc:
            status.update(status='FAIL', reason=str(exc))
    atomic_new(R / 'prepare-summary.json', {'prepare': status, 'identity': identity})
    print(f'prepare={status["status"]} cliExit={rc} evidence={R}')
    return rc or (0 if status['status'] == 'PASS' else 2)


def run_admission(mode):
    if mode == 'diagnose':
        return verify_focus()
    path = W / 'offline-gate.json'
    recorded = load(path)
    need(recorded == verify_offline(), '离线准入记录与当前代码或证据不一致')
    return dict(sourceSha256=recorded['code']['sha256'], offlineGateSha256=sha(path))


def run(mode):
    identity = run_identity()
    need(set(A.iterdir()) == {R}, '已有对照或其他证据，禁止重复执行')
    allowed = {'prepare.json', 'prepare-summary.json', 'prepare.log', 'isolated.db', 'logs', 'render'}
    for path in R.iterdir():
        need(path.name in allowed and not path.is_symlink(), f'已有锁、链接或执行证据: {path}')
        if path.name in {'logs', 'render'}:
            need(not any(directory(path).iterdir()), f'非空执行目录: {path}')
    record = load(R / 'prepare-summary.json')
    need(record['prepare'] == state(0) and record['identity'] == identity, 'prepare 未通过或目录身份不符')
    prepared(source_contract())
    admission = run_admission(mode)
    worker_preflight(*render_config())
    need(run_admission(mode) == admission, '预检期间准入证据变化')
    need(run_identity() == identity, '预检期间尝试目录身份变化')
    context = dict(mode=mode, admission=admission, attempt=A.name)
    # Serialize wrapper artifacts. The CLI still owns its separate O_EXCL payment lock.
    with (R / 'wrapper-run.claim').open('x', encoding='utf-8') as claim:
        json.dump(dict(context, pid=os.getpid()), claim)
    steps = {name: state() for name in ('run', 'archive', 'check', 'counterfactual')}
    snap = R / 'isolated-consistent.db'
    def stage(name, *args, real=False):
        try:
            steps[name] = state(cli(name, *args, real=real))
        except OSError as exc:
            steps[name].update(status='BLOCKED', reason=str(exc))

    stage('run', '--source', SOURCE, '--trace', TRACE, '--one-request', real=True)
    stage('archive', '--out', snap)
    if steps['archive']['status'] == 'PASS':
        try:
            meta = load(snap.with_suffix('.db.archive-meta.json'))
            if not (file(snap) and snap.stat().st_nlink == 1 and not snap.samefile(R / 'isolated.db')
                    and not snap.samefile(SOURCE) and meta['integrity'] == 'ok'
                    and meta['sha256'] == sha(snap) and meta['bytes'] == snap.stat().st_size
                    and meta['out'] == str(snap) and meta['source'] == str(R / 'isolated.db')):
                raise Blocked('archive 归档完整性或 SHA-256 核对失败')
            with closing(sqlite3.connect(snap.as_uri() + '?mode=ro&immutable=1', uri=True)) as conn:
                if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise Blocked('归档 SQLite integrity_check 未通过')
            snap.chmod(0o400)
        except (Blocked, OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            steps['archive'].update(status='BLOCKED', reason=str(exc))
        else:
            try:
                check = R / 'check.json'
                if os.path.lexists(check):
                    with file(check).open('rb') as previous, (R / 'run-check.json').open('xb') as saved:
                        shutil.copyfileobj(previous, saved)
                    need(check.stat().st_nlink == 1, 'run 的检查文件不得指向其他证据')
                try:
                    failure = steps['run']['status'] != 'PASS' and load(R / 'run-result.json')['status'] == 'FAILED'
                except (Blocked, OSError, ValueError, TypeError, KeyError):
                    failure = False  # Still try read-only check on incomplete/malformed run evidence.
                stage('check', '--offline', '--snapshot', snap, *(['--expect-failure'] if failure else []))
            except (Blocked, OSError) as exc:
                steps['check'].update(status='BLOCKED', reason=str(exc))
            if steps['check']['status'] == 'PASS':
                stage('counterfactual', '--offline', '--snapshot', snap, '--out', DELTA)
    first = next((key for key, value in steps.items() if value['status'] != 'PASS'), None)
    exit_code = (steps[first]['exitCode'] or 2) if first else 0
    first_error = dict(steps[first], log=f'{first}.log') if first else None
    atomic_new(R / 'exit-summary.json', dict(context, status='PASS' if not first else steps[first]['status'],
               finalAcceptanceEligible=mode == 'run' and first is None, exitCode=exit_code,
               firstFailure=first, firstError=first_error, steps=steps))
    with (R / 'run.exit').open('x', encoding='utf-8') as out:
        out.write(f'{steps["run"]["exitCode"]}\n')
    summary = ' '.join(f'{name}={value["status"]}({value["exitCode"]})' for name, value in steps.items())
    with (R / 'exit-summary.txt').open('x', encoding='utf-8') as out:
        out.write(f'{mode}: {summary} firstFailure={first} exit={exit_code}\n')
    print(f'{mode}: {summary}')
    return exit_code


def main():
    args = sys.argv[1:]
    need(args and ((len(args) == 1 and args[0] in {'prepare', 'verify-offline', 'run', 'diagnose', 'check-work'})
                   or (len(args) == 2 and args[0] in {'stamp-offline', 'seal-offline', 'check-offline-config', 'check-offline-attempt'})),
         'usage: real_run_gate.sh prepare|verify-offline|run|diagnose|check-work|stamp-offline DIR|seal-offline DIR|check-offline-config LABEL|check-offline-attempt DIR')
    action = args[0]
    work_paths(action)
    if action == 'check-work':
        return 0
    if action == 'check-offline-config':
        with os.fdopen(3) as listing:
            config_nodes(args[1], listing)
        return 0
    if action == 'check-offline-attempt':
        path = attempt_path(args[1])
        label = attempt_label(path)
        sealed_attempt(path, worktree())
        if label == 'check-config':
            config_evidence(path)
        else:
            print(f'{label}: actual PASS {len(test_evidence(path, label))}')
        return 0
    if action == 'prepare':
        return prepare()
    if action in {'run', 'diagnose'}:
        return run(action)
    if action == 'verify-offline':
        record = verify_offline()
        path = W / 'offline-gate.json'
        if path.exists():
            need(load(path) == record, '既有 offline-gate.json 不匹配；拒绝覆盖')
        else:
            atomic_new(path, record)
        print(f'PASS: {path}')
    else:
        {'stamp-offline': stamp, 'seal-offline': seal}[action](attempt_path(args[1]))
    return 0


# ROOT is required for imports whose package name is the acceptance-runner directory.
sys.path.insert(1, str(ROOT))
try:
    sys.exit(main())
except (Blocked, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ImportError,
        SyntaxError, sqlite3.Error, ET.ParseError, subprocess.SubprocessError) as exc:
    print(f'BLOCKED: {exc}', file=sys.stderr)
    sys.exit(2)
PY
