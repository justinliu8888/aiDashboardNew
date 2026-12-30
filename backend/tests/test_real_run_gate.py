"""Exercise the wrapper in a temporary project with no real CLI or credentials."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest


ATTEMPT = "trial-01"
SCRIPT = Path(__file__).resolve().parents[1] / "real_run_gate.sh"
FAKE_CLI = '''
import hashlib, json, os, sqlite3, time
from pathlib import Path
import sys

REPORT_ID = "rpt-9f79f58424"
TARGET_ID = "custom-b8cc8f2f-2354-481d-83ff-89ca82f1732d"
BASE_VERSION = 8
TEXT_CHARS = 1927
TEXT_SHA256 = hashlib.sha256(b"X" * TEXT_CHARS).hexdigest()
DEF_SHA256 = hashlib.sha256(b"{}").hexdigest()

def _norm_def_bytes(value):
    return value.encode()

def _read_source(source, trace):
    return dict(report_id=REPORT_ID, target_id=TARGET_ID, base_version=8,
                text=Path(source).read_text(), definition_json="{}")

if __name__ == "__main__":
    step, *args = sys.argv[1:]
    def arg(name): return args[args.index(name) + 1]
    work = Path(arg("--work"))
    with open(os.environ["FAKE_CALLS"], "a") as out:
        out.write(step + "\\n")
    if step == "run":
        assert "--one-request" in args and os.environ["AGENT_IMPL"] == "real"
        fd = os.open(work / "real-run.lock", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        time.sleep(float(os.getenv("FAKE_DELAY", "0")))
        failed = os.getenv("FAKE_FAIL") == step
        (work / "run-result.json").write_text(json.dumps({"status": "FAILED" if failed else "COMPLETED"}))
        (work / "check.json").write_text('{"from": "run"}')
    else:
        assert os.environ["AGENT_IMPL"] == "fake"
        assert "REPORT_LLM_API_KEY" not in os.environ
    if step == os.getenv("FAKE_FAIL"):
        print(f"fixture {step} failure")
        sys.exit(17)
    if step == "prepare":
        with sqlite3.connect(work / "isolated.db") as db:
            db.executescript("CREATE TABLE reports(report_id, current_version);"
                             "CREATE TABLE report_versions(report_id, version, definition_json);")
            db.execute("INSERT INTO reports VALUES (?,8)", (REPORT_ID,))
            db.execute("INSERT INTO report_versions VALUES (?,8,'{}')", (REPORT_ID,))
        (work / "prepare.json").write_text(json.dumps(dict(
            reportId=REPORT_ID, targetId=TARGET_ID, baseVersion=8, textChars=1927,
            textSha256=TEXT_SHA256, definitionSha256=DEF_SHA256,
            source=arg("--source"), trace=arg("--trace"), db=str(work / "isolated.db"))))
    elif step == "archive":
        snap = Path(arg("--out"))
        snap.write_bytes((work / "isolated.db").read_bytes())
        snap.with_suffix(".db.archive-meta.json").write_text(json.dumps(dict(
            integrity="ok", sha256="wrong" if os.getenv("FAKE_BAD_SHA") else hashlib.sha256(snap.read_bytes()).hexdigest(),
            bytes=snap.stat().st_size, out=str(snap), source=str(work / "isolated.db"))))
    elif step in {"check", "counterfactual"}:
        assert "--offline" in args
        assert not Path(arg("--snapshot")).stat().st_mode & 0o222
        if step == "check":
            failed = json.loads((work / "run-result.json").read_text())["status"] == "FAILED"
            assert ("--expect-failure" in args) == failed
            (work / "check.json").write_text('{"from": "snapshot"}')
        if step == "counterfactual":
            delta = Path(arg("--out"))
            assert delta == work.parent / "74-to-75"
            delta.mkdir()
            (delta / "result.json").write_text('{"normal": 75}')
'''


FAKE_NODE = '''
import json, os, sys, time
from pathlib import Path
from urllib.request import build_opener, ProxyHandler

if sys.argv[1] == '-e':
    print('Chrome fixture only')
    sys.exit(0)

assert Path(sys.argv[1]).name == 'trial-render-worker.cjs'
with open(os.environ['FAKE_CALLS'], 'a') as out:
    out.write('worker\\n')
data = json.load(sys.stdin)
assert data['probe'] is True and data['payload'] is None and data['targetId'] is None
assert data['pageUrl'] == data['baseUrl'] + '/trial-render.html'
assert data['baseUrl'].startswith('http://127.0.0.1:')
scratch = Path(os.environ['TMPDIR'])
assert scratch.name.startswith('gate-render-')
assert Path(data['artifactDir']).parent == scratch / 'render'
assert Path(os.environ['REPORT_SESSION_DB_PATH']) == scratch / 'unused.db'
assert Path(os.environ['REPORT_LOG_DIR']) == scratch / 'logs'
assert Path(os.environ['REPORT_ENV_FILE']) == scratch / 'no.env'
assert os.environ['AGENT_IMPL'] == 'fake' and os.environ['REPORT_FORBID_REAL_MODEL'] == '1'
assert 'REPORT_LLM_API_KEY' not in os.environ and 'AI_ACCESS_TOKEN' not in os.environ
opener = build_opener(ProxyHandler({}))
with opener.open(data['pageUrl'], timeout=2) as response:
    assert response.read() == b'fixture page'
    status = response.status
fault = os.getenv('FAKE_WORKER_FAULT')
if fault == 'crash':
    sys.exit(11)
if fault == 'timeout':
    time.sleep(60)
if fault == 'malformed':
    print('not JSON')
else:
    print(json.dumps(dict(jobId=data['jobId'], status='ok',
                          probe=dict(browserReady=fault != 'not-ready', httpStatus=status))))
'''


@pytest.fixture
def project(tmp_path):
    backend = tmp_path / "backend"
    backend.mkdir()
    shutil.copyfile(SCRIPT, backend / SCRIPT.name)
    (backend / "scripts").mkdir()
    (backend / "scripts/replay_component_generation.py").write_text(FAKE_CLI)
    (backend / ".venv/bin").mkdir(parents=True)
    (backend / ".venv/bin/python").symlink_to(sys.executable)
    (backend / ".env").write_text("# No credentials in this fixture\n")
    (backend / "app").mkdir()
    services = backend / 'app/services'
    services.mkdir()
    for name in ('preview_renderer.py', 'clock.py'):
        shutil.copyfile(SCRIPT.parent / 'app/services' / name, services / name)
    (backend / "app/config.py").write_text('''
import os
from pathlib import Path
from types import SimpleNamespace
def get_settings():
    return SimpleNamespace(agent_impl=os.environ['AGENT_IMPL'], model_available=not os.getenv('FAKE_BAD_CONFIG'),
        node_binary=os.getenv('FAKE_NODE_BINARY', 'render-node'),
        render_timeout_seconds=int(os.getenv('FAKE_RENDER_TIMEOUT', '5')),
        session_db_path=Path(os.environ['REPORT_SESSION_DB_PATH']),
        log_dir=Path(os.environ['REPORT_LOG_DIR']), render_artifact_dir=Path(os.environ['REPORT_RENDER_ARTIFACT_DIR']))
''')
    frontend = tmp_path / 'frontend'
    (frontend / '验证').mkdir(parents=True)
    (frontend / '验证/trial-render-worker.cjs').touch()
    (frontend / 'trial-render.html').write_text('fixture page')
    w = tmp_path / "验收证据" / "组件222整体闭环-fixture1"
    w.mkdir(parents=True)
    src = w.parent / "绑定纠错low-stQyQxlH/snapshot.db"
    src.parent.mkdir()
    src.write_text("X" * 1927)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    node = bin_dir / "node"
    node.write_text("#!/bin/sh\nprintf 'Chrome fixture only\\n'\n")
    node.chmod(0o700)
    worker_node = bin_dir / 'render-node'
    worker_node.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -I -B -c {shlex.quote(FAKE_NODE)} "$@"\n')
    worker_node.chmod(0o700)
    git = shutil.which('git')
    assert git
    (bin_dir / 'git').symlink_to(git)
    env = {"PATH": str(bin_dir), "W": str(w), "ATTEMPT": ATTEMPT, "FAKE_CALLS": str(tmp_path / "calls"),
           "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "REPORT_ENV_FILE": str(tmp_path / "never.env"),
           "REPORT_LLM_API_KEY": "fixture-secret", "AI_ACCESS_TOKEN": "fixture-token"}
    zsh = shutil.which("zsh")
    assert zsh, "zsh is required for the gate contract"

    def launch(*args, **overrides):
        return subprocess.Popen([zsh, str(backend / SCRIPT.name), *map(str, args)],
                                cwd=tmp_path, env=env | overrides,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def invoke(*args, **overrides):
        proc = launch(*args, **overrides)
        output, _ = proc.communicate(timeout=20)
        return proc.returncode, output

    return backend, w, invoke, launch, Path(env["FAKE_CALLS"])


def attempt(w, name=ATTEMPT):
    return w / 'attempts' / name


def test_prepare_failure_is_not_retried(project):
    _, w, invoke, _, calls = project
    rc, output = invoke("prepare", FAKE_FAIL="prepare")
    assert rc == 17, output
    summary = json.loads((attempt(w) / "real-run/prepare-summary.json").read_text())
    assert summary["prepare"] == {"status": "FAIL", "exitCode": 17}
    assert invoke("prepare")[0] != 0
    assert invoke("prepare", ATTEMPT="trial-02")[0] == 0
    assert (attempt(w, "trial-02") / "real-run/isolated.db").is_file()
    assert json.loads((attempt(w) / "real-run/prepare-summary.json").read_text()) == summary
    assert calls.read_text().splitlines() == ["prepare", "prepare"]


SPECIAL = {
    'four': ('chat_streaming:real_http_delta_arrives_before_final R:tool_exception_sse_persists_failure '
             'component_capability_gaps:preview_same_component component_capability_gaps:bound_preview_parity'),
    'G4': 'R:anchor_explicit_evidence R:anchor_explicit_evidence_excluded_by_scope N:wrong_anchor_reference_and_true_ambiguity N:original_1927_five_rows',
    'G5': 'R:plan_resolution_by_dependency R:malformed_plan_returns_field_error N:unambiguous_plan_only N:slot_defaults_both_entries',
    'G6': 'R:repair_path_and_attempt_isolation N:repeated_error_preserves_last_valid N:local_repair_real_tool_loop N:repair_rejects_stale_or_unsafe_changes',
    'G1plan': 'R:missing_op_cannot_report_full R:missing_null_empty_zero_distinct',
    'G1chart': 'R:ring_pipeline_first_divergence R:browser_empty_ring_rejected_then_repaired R:valid_empty_and_non_device_series',
    'G3': ('R:tool_exception_sse_persists_failure R:review_identity_and_last_valid N:declared_outputs_none_projection_survives '
           'D:consumers_must_read_fields_in_projected_rows D:chart_title_checks_dynamic_slot D:totals_match_their_own_placeholder_positions D:static_series_is_preserved_beside_dynamic_series D:table_checks_every_declared_field_of_each_row'),
    'G7cli': ('A:replay_tracks_actual_source A:workbench_cli_reads_three_previews_without_changing_draft '
              'G:real_gate_propagates_failures_without_network G:offline_evidence_fails_closed '
              'G:diagnose_archives_failure_without_final_admission G:diagnose_preflight_never_sends '
              'G:distinct_attempts_keep_independent_evidence G:concurrent_wrappers_do_not_duplicate_archive '
              'G:prepare_refuses_invalid_environment '
              'P:sse_wire_contract P:snapshot_reconciliation P:disconnect_preserves_committed_state_in_diagnostics P:cli_verifies_failure_without_passing_business P:production_route_and_sqlite_agree'),
    'G7fault': 'B:browser_single_faults_rejected B:original_reopen_and_source_only_counterfactual B:source_resolution_controls B:w_reversed_ring_declarations B:w_tooltip_semantics N:oracle_detects_each_visible_fault',
    'G2': ('N:1927_stream_review_reopen_chrome '
           'device_status_template_react:g2_template_react_recovers_and_reviews_without_candidate_reemission '
           'device_status_template_react:g2_invalid_template_input_keeps_report_unchanged'),
    'related': ' '.join(f'{m}:fixture' for m in ('source_provenance_contract example_evidence_and_outcome '
        'display_data_plan component222_sample_integrity generation_retry_contract trial_workspace react_workflow '
        'display_review chat_streaming layout_clarification_replay table_cell_parts').split()),
    'convergence': 'R:tool_exception_sse_persists_failure N:1927_stream_review_reopen_chrome ' + ' '.join(
        f'{m}:fixture' for m in ('review_convergence review_render_evidence generation_terminal generation_replay_matrix '
        'structured_requirement_trace display_metric_contract omission_quote_patch agent_tool_receipts trial_table_pie_repair '
        'device_status_template_react natural_display_measurements compact_program_review '
        'component222_browser_probe display_review generation_preflight generation_retry_contract component_generation_followup '
        'replay_component_protocol real_run_gate component222_audit_contract review_audit').split()),
}
MODULES = dict(R='component222_ring_closure', N='display_generation_repair', A='component222_audit_contract',
               G='real_run_gate', B='component222_browser_probe', D='display_projection_g3', P='replay_component_protocol')
CHECKS = ['L1.能力账本门禁', 'L1.六关键节点', 'L1.pytest全量', 'L1.Node协议测试', 'L1.K30覆盖映射']
FAULTS = {
    'both-empty': 'OUTER_ROWS OUTER_COLOR INNER_ROWS INNER_COLOR OUTER_GEOMETRY INNER_GEOMETRY LABEL_CONTENT LABEL_STYLE LABEL_VISIBILITY RING_GAP CENTER_TOTAL LAYOUT TOOLTIP_CONTENT TOOLTIP_EXIT',
    'inner-empty': 'INNER_ROWS INNER_COLOR INNER_GEOMETRY RING_GAP TOOLTIP_CONTENT',
    'hidden-zero': 'OUTER_ROWS OUTER_COLOR OUTER_GEOMETRY',
    'inner-static': 'INNER_ROWS INNER_GEOMETRY TOOLTIP_CONTENT', 'row-order': 'TABLE_ROWS TABLE_SWATCH',
    'swapped-color': 'OUTER_COLOR INNER_COLOR LABEL_STYLE', 'center-static': 'CENTER_TOTAL',
    'right-static': 'RIGHT_TOTAL', 'swatch-as-hex': 'TABLE_SWATCH', 'sticky-tooltip': 'TOOLTIP_EXIT',
    'label-clip': 'LABEL_VISIBILITY', 'missing-zero-row': 'TABLE_ROWS TABLE_SWATCH TABLE_STYLE LAYOUT',
}


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding='utf-8')


def xml(path, nodes, bad=None):
    suite = ET.Element('testsuite', tests=str(len(nodes)))
    for index, (module, test) in enumerate(nodes):
        case = ET.SubElement(suite, 'testcase', classname=f'tests.{module}', name=test)
        if index == 0 and bad:
            ET.SubElement(case, bad)
    ET.ElementTree(suite).write(path)


def chrome_fixtures(browser, gate):
    browser.mkdir()
    if gate == 'four':
        for driver in ('gap-preview-mutation-driver.cjs', 'bound-preview-parity-driver.cjs'):
            dump(browser / f'{driver}.ndjson', dict(event='chrome.response', url='/api/reports/fixture', status=200))
            (browser / f'{driver}.png').write_bytes(b'\x89PNG\r\n\x1a\nfixture')
    if gate == 'G1chart':
        good = list(zip(('正常', '故障', '危险', '未知'), (74, 13, 3, 5)))

        def facts(name, outer, inner, visible=True):
            layouts = [{'items': [dict(name=k, value=v, visibleSector=i == 0 or visible) for k, v in ring]}
                       for i, ring in enumerate((outer, inner))]
            dump(browser / f'{name}.json', dict(status='ok', charts=[dict(pieLayouts=layouts)]))

        for fault in ('one-ring-empty', 'both-rings-empty', 'no-sweep', 'wrong-value'):
            facts(f'{fault}-good', good, good)
        facts('one-ring-empty-bad', good, [])
        facts('both-rings-empty-bad', [], [])
        facts('no-sweep-bad', good, good, False)
        facts('wrong-value-bad', good, [('正常', 75), *good[1:]])
        facts('empty-True', [], [('备用件', 9)])
        facts('empty-False', good, [('备用件', 9)])
    if gate == 'G7fault':
        for name in ['baseline', 'reopen', 'counterfactual', 'renamed-fields', 'decoy-first',
                     'inner-static-before', 'center-static-before', 'right-static-before', *FAULTS]:
            out = browser / name
            out.mkdir()
            (out / 'exit').write_text('1' if name in FAULTS else '0')
            checks = dict.fromkeys({'RENDER', 'TOOLTIP_EXIT', 'TOOLTIP_CONTENT', 'LABEL_VISIBILITY',
                                    'TABLE_SWATCH', 'OUTER_ROWS', 'INNER_ROWS', 'CENTER_TOTAL',
                                    'RIGHT_TOTAL', 'TABLE_ROWS', 'OUTER_COLOR'}, True)
            if name in FAULTS:
                checks.update(dict.fromkeys(FAULTS[name].split(), False))
            dump(out / 'result.json', dict(chrome='123.0.0', facts={'fixture': 1}, hover=[{}], checks=checks))
    if gate == 'G2':
        from hashlib import sha256
        data = dict(reportId='rpt-9f79f58424', targetId='custom-b8cc8f2f-2354-481d-83ff-89ca82f1732d',
                    baseVersion=8, textChars=1927, textSha256=sha256(b'X' * 1927).hexdigest(),
                    requestId='req', traceId='trace', previewId='preview', engine='chrome')
        for name, normal, total in [('baseline', 74, 95), ('counterfactual', 75, 96)]:
            values = [normal, 13, 3, 5]
            shot = name + '.png'
            (browser / shot).write_bytes(b'\x89PNG\r\n\x1a\nfixture')
            data[name] = dict(sourceValues=[*values, 0], rings=[values, values], centerTotal=total,
                              sideTotal=total, hoverCount=8, hoverRestored=True, screenshot=shot)
        dump(browser / 'end-to-end.json', data)


def init_repo(project):
    backend, *_ = project
    root = backend.parent
    git = str(root / 'bin/git')
    (root / '验收测试').mkdir(exist_ok=True)
    paths = ['backend', 'frontend']
    if any((root / '验收测试').iterdir()):
        paths.append('验收测试')
    for args in [('init', '-q'), ('-c', 'core.precomposeunicode=true', 'add', '--', *paths),
                 ('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture')]:
        subprocess.run([git, *args], cwd=root, check=True, capture_output=True,
                       env={'PATH': '/usr/bin:/bin', 'HOME': str(root)})


def focus_input(project, bad=None):
    _, w, invoke, _, _ = project
    focus = w / 'focus-ABC12345'
    focus.mkdir()
    assert invoke('stamp-offline', focus) == (0, '')
    xml(focus / 'results.xml', [('test_fixture', 'test_delta')], bad)
    (focus / 'exit').write_text('0\n')
    (focus / 'args.txt').write_text('tests/test_fixture.py::test_delta\n')
    (focus / 'run.log').write_text('fixture checks')
    assert invoke('seal-offline', focus) == (0, '')
    return focus


def test_diagnose_archives_failure_without_final_admission(project):
    _, w, invoke, _, calls = project
    init_repo(project)
    focus = focus_input(project)
    assert invoke('prepare')[0] == 0
    assert invoke('run')[0] == 2
    rc, output = invoke('diagnose', FAKE_FAIL='run')
    assert rc == 17, output
    r = attempt(w) / 'real-run'
    summary = json.loads((r / 'exit-summary.json').read_text())
    assert summary['mode'] == 'diagnose' and summary['finalAcceptanceEligible'] is False
    assert summary['admission']['focus'] == focus.name
    assert summary['firstFailure'] == 'run' and summary['exitCode'] == 17
    assert summary['firstError']['log'] == 'run.log' and 'fixture run failure' in (r / 'run.log').read_text()
    assert json.loads((r / 'run-check.json').read_text()) == {'from': 'run'}
    assert json.loads((r / 'check.json').read_text()) == {'from': 'snapshot'}
    assert {key: step['exitCode'] for key, step in summary['steps'].items()} == dict(
        run=17, archive=0, check=0, counterfactual=0)
    assert json.loads((attempt(w) / '74-to-75/result.json').read_text()) == {'normal': 75}
    assert not (w / 'offline-gate.json').exists()
    assert invoke('diagnose')[0] == 2
    assert calls.read_text().splitlines() == ['prepare', 'worker', 'run', 'archive', 'check', 'counterfactual']


def test_distinct_attempts_keep_independent_evidence(project):
    _, w, invoke, _, calls = project
    init_repo(project)
    focus_input(project)
    for name in (ATTEMPT, 'trial-02'):
        assert invoke('prepare', ATTEMPT=name)[0] == 0
        rc, output = invoke('diagnose', ATTEMPT=name)
        assert rc == 0, output
        current = attempt(w, name)
        summary = json.loads((current / 'real-run/exit-summary.json').read_text())
        assert summary['attempt'] == name and summary['finalAcceptanceEligible'] is False
        assert (current / '74-to-75/result.json').is_file()
        if name == ATTEMPT:
            evidence = {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes())
                        for p in current.rglob('*') if p.is_file()}
    assert all((p.stat().st_ino, p.stat().st_mtime_ns, p.read_bytes()) == before
               for p, before in evidence.items())
    assert calls.read_text().splitlines() == ['prepare', 'worker', 'run', 'archive', 'check', 'counterfactual'] * 2


def offline_inputs(project, issue=None):
    backend, w, invoke, _, _ = project
    root = backend.parent
    lib = root / '验收测试/lib'
    lib.mkdir(parents=True)
    # Stand-in for repo-specific capability registry. Raw XML, JSON, hashes and gate decisions are real.
    (lib / 'l1_capabilities.py').write_text('CAPABILITIES = {"CAP.fixture": object()}\n')
    (lib / 'l1_adapter.py').write_text('def k_coverage(nodes): return {"unmappedNodeIds": []}\n')
    (lib / 'l1_ledger.py').write_text('''
import hashlib, json, xml.etree.ElementTree as ET
def verify_batch_identity(batch):
    manifest = json.loads((batch / '证据清单.json').read_text())
    return [name for name, digest in manifest.items() if hashlib.sha256((batch / name).read_bytes()).hexdigest() != digest]
def collect_results(batch):
    return {'pytest': {f"tests/{case.attrib['classname'].split('.')[-1]}.py::{case.attrib['name']}": {}
                      for case in ET.parse(batch / 'audit/backend.xml').iter('testcase')}}
def annotate(caps, result):
    return dict(ledger={'CAP.fixture': {'blocker': ''}}, branchTotal=1, branchPass=1,
                branchFail=0, branchSkip=0, branchMissing=0)
def gate_problems(book): return []
''')
    frontend = root / 'frontend/验证'
    (frontend / 'fixture.test.cjs').write_text('// fixture')
    (backend / 'scripts/audit_component222_assertions.py').write_text('''
def _verify(args):
    if (args.run / 'fixture.json').read_text() != args.review.read_text():
        raise ValueError('fixture mutation evidence mismatch')
    return 1
''')
    init_repo(project)
    full = set()
    config = w / 'check-config-ABC12345'
    config.mkdir()
    assert invoke('stamp-offline', config) == (0, '')
    for gate, selection in SPECIAL.items():
        path = w / f'{gate}-ABC12345'
        path.mkdir()
        assert invoke('stamp-offline', path) == (0, '')
        if gate in {'four', 'G1chart', 'G7fault', 'G2', 'convergence'}:
            chrome_fixtures(path / 'browser', gate)
        nodes = [(f'test_{MODULES.get(module, module)}', f'test_{name}')
                 for module, name in (part.split(':') for part in selection.split())]
        full.update(nodes)
        selected = config / gate
        selected.mkdir()
        (selected / 'args.txt').write_text(selection)
        (selected / 'exit').write_text('0\n')
        (selected / 'run.log').write_text(''.join(f'tests/{mod}.py::{name}\n' for mod, name in nodes)
                                        + ('tests/test_generation_terminal.py::test_missing_param[one]\n'
                                           if gate == 'convergence' and issue == 'config-mismatch' else ''))
        xml(path / 'results.xml', [] if issue == 'empty' and gate == 'G4' else nodes,
            issue if gate == 'G4' and issue in {'failure', 'skipped'} else None)
        (path / 'exit').write_text('0\n')
        (path / 'args.txt').write_text(selection)
        (path / 'run.log').write_text('isolated fixture output')
        assert invoke('seal-offline', path) == (0, '')
    assert invoke('seal-offline', config) == (0, '')
    mutations = w / 'mutations'
    mutations.mkdir()
    dump(mutations / 'fixture.json', {'red': True})
    dump(w / 'assertion-review.json', {'red': issue != 'invalid-assertion'})
    full = sorted(full)
    l1 = w / 'l1-ABC12345'
    l1.mkdir()
    assert invoke('stamp-offline', l1) == (0, '')
    batch = l1 / 'level01_20261228_000000'
    (batch / 'audit').mkdir(parents=True)
    for command in ('validate', 'run', 'ledger'):
        (l1 / f'{command}.exit').write_text('0\n')
        (l1 / f'{command}.log').write_text('fixture output\n')
    (l1 / 'args.txt').write_text('fixture commands\n')
    (l1 / 'after.txt').write_text('')
    xml(batch / 'audit/backend.xml', full[:-1] if issue == 'outside-full' else full)
    xml(batch / 'audit/critical.xml', full[:6])
    dump(batch / 'node-results.json', {'results': [dict(file='frontend/验证/fixture.test.cjs', name='fixture',
                                                       matchedName='fixture', status='passed')]})
    dump(batch / '检查结果.json', [dict(checkId=key, status='PASS') for key in CHECKS])
    dump(batch / '节点映射.json', {'unmappedNodeIds': []})
    dump(batch / '覆盖账本.json', dict(ledger={'CAP.fixture': {'blocker': ''}}, branchTotal=1, branchPass=1,
                     branchFail=0, branchSkip=0, branchMissing=0))
    runs = {name: dict(exitCode=0, failed=0, skipped=0, passed=count, total=count)
            for name, count in [('full', len(full)), ('critical', 6), ('node', 1)]}
    dump(batch / '批次.json', dict(mode='fake', layer=1, status='completed', capIds=['CAP.fixture'],
                     runs=runs, collect={'pytestNodes': len(full)}, kCoverage={'unmappedCount': 0},
                     capability=dict(gateProblemCount=0, gateProblems=[])))
    from hashlib import sha256
    dump(batch / '证据清单.json', {name: sha256((batch / name).read_bytes()).hexdigest()
                                 for name in ('audit/backend.xml', 'audit/critical.xml', 'node-results.json')})
    (w / 'l1-path.txt').write_text(str(batch))
    assert invoke('seal-offline', l1) == (0, '')
    return l1, batch


@pytest.mark.parametrize('fault, expected, first', [
    ('', ['run', 'archive', 'check', 'counterfactual'], None),
    ('run', ['run', 'archive', 'check', 'counterfactual'], 'run'),
    ('archive', ['run', 'archive'], 'archive'),
    ('check', ['run', 'archive', 'check'], 'check'),
    ('counterfactual', ['run', 'archive', 'check', 'counterfactual'], 'counterfactual'),
    ('bad-sha', ['run', 'archive'], 'archive'),
])
def test_real_gate_propagates_failures_without_network(project, fault, expected, first):
    _, w, invoke, _, calls = project
    offline_inputs(project)
    rc, output = invoke('verify-offline')
    assert rc == 0, output
    rc, output = invoke('prepare')
    assert rc == 0, output
    rc, output = invoke('run', FAKE_FAIL=fault, FAKE_BAD_SHA='1' if fault == 'bad-sha' else '')
    assert rc == (2 if fault == 'bad-sha' else 17 if fault else 0), output
    summary_path = attempt(w) / 'real-run/exit-summary.json'
    summary = json.loads(summary_path.read_text())
    assert summary['mode'] == 'run' and summary['finalAcceptanceEligible'] is (rc == 0)
    assert summary['firstFailure'] == first and summary['exitCode'] == rc
    for step, data in summary['steps'].items():
        status = ('BLOCKED' if fault == 'bad-sha' and step == first else 'FAIL' if step == first
                  else 'PASS' if step in expected else 'NOT_RUN')
        assert data['status'] == status
        assert data['exitCode'] == (None if step not in expected else 17 if step == fault else 0)
    assert invoke('run')[0] != 0
    assert json.loads(summary_path.read_text()) == summary
    assert calls.read_text().splitlines() == ['prepare', 'worker', *expected]


@pytest.mark.parametrize('case', ['missing', 'empty', 'failure', 'skipped', 'old-batch', 'tampered',
                                  'source-changed', 'outside-full', 'newer-unsealed', 'config-mismatch', 'invalid-assertion'])
def test_offline_evidence_fails_closed(project, case):
    backend, w, invoke, _, calls = project
    offline_inputs(project, case)
    gate = w / 'G4-ABC12345'
    if case == 'missing':
        (gate / 'results.xml').unlink()
    elif case == 'old-batch':
        gate.rename(w / 'G4-XYZ67890')
    elif case == 'tampered':
        (gate / 'run.log').write_text('edited after sealing')
    elif case == 'source-changed':
        (backend / 'new_untracked.py').write_text('# changed after all checks')
    elif case == 'newer-unsealed':
        (w / 'G4-XYZ67890').mkdir()
    rc, output = invoke('verify-offline')
    assert rc == 2 and 'BLOCKED:' in output, output
    assert not (w / 'offline-gate.json').exists()
    assert not calls.exists()


def test_concurrent_wrappers_do_not_duplicate_archive(project):
    _, w, invoke, launch, calls = project
    offline_inputs(project)
    focus_input(project)
    assert invoke('verify-offline')[0] == invoke('prepare')[0] == 0
    a = launch('run', FAKE_DELAY='1')
    b = launch('diagnose', FAKE_DELAY='1')
    a.communicate(timeout=20)
    b.communicate(timeout=20)
    assert sorted([a.returncode, b.returncode]) == [0, 2]
    steps = calls.read_text().splitlines()
    assert 1 <= steps.count('worker') <= 2 and steps[1] == 'worker'
    assert [step for step in steps if step != 'worker'] == ['prepare', 'run', 'archive', 'check', 'counterfactual']
    assert (attempt(w) / 'real-run/real-run.lock').exists()


@pytest.mark.parametrize('case', ['missing-record', 'edited-record', 'changed-code', 'cli-lock', 'occupied-delta'])
def test_run_preflight_never_calls_cli(project, case):
    backend, w, invoke, _, calls = project
    if case != 'missing-record':
        offline_inputs(project)
        rc, output = invoke('verify-offline')
        assert rc == 0, output
    assert invoke('prepare')[0] == 0
    gate = w / 'offline-gate.json'
    if case == 'edited-record':
        payload = json.loads(gate.read_text())
        payload['attempts'].clear()
        dump(gate, payload)
    elif case == 'changed-code':
        (backend / 'new_untracked.py').write_text('# after verification')
    elif case == 'cli-lock':
        (attempt(w) / 'real-run/real-run.lock').write_text('existing claim')
    elif case == 'occupied-delta':
        (attempt(w) / '74-to-75').mkdir()
    rc, output = invoke('run')
    assert rc == 2 and 'BLOCKED:' in output, output
    assert calls.read_text().splitlines() == ['prepare']
    assert not (attempt(w) / 'real-run/run.log').exists()


@pytest.mark.parametrize('case', ['no-w', 'relative-w', 'legacy-w', 'outside-w', 'w-link',
                                  'missing-node', 'missing-cli', 'source-link', 'occupied',
                                  'no-attempt', 'traversal', 'attempts-link', 'attempt-link'])
def test_prepare_refuses_invalid_environment(project, case):
    backend, w, invoke, _, calls = project
    overrides = {}
    sentinel = None
    if case in {'no-w', 'relative-w', 'outside-w', 'w-link'}:
        outside = backend.parent / 'outside'
        outside.mkdir()
        alias = w.parent / 'alias'
        alias.symlink_to(outside, target_is_directory=True)
        overrides['W'] = {'no-w': '', 'relative-w': w.name, 'outside-w': str(outside), 'w-link': str(alias)}[case]
    elif case == 'legacy-w':
        sentinel = w / 'run-offline-collected.sh'
    elif case == 'missing-node':
        (backend.parent / 'bin/node').unlink()
    elif case == 'missing-cli':
        (backend / 'scripts/replay_component_generation.py').unlink()
    elif case == 'source-link':
        source_dir = w.parent / '绑定纠错low-stQyQxlH'
        moved = source_dir.rename(backend.parent / 'old-source')
        source_dir.symlink_to(moved, target_is_directory=True)
    elif case in {'no-attempt', 'traversal'}:
        overrides['ATTEMPT'] = '' if case == 'no-attempt' else '../outside'
    elif case in {'attempts-link', 'attempt-link'}:
        link = attempt(w).parent if case == 'attempts-link' else attempt(w)
        link.parent.mkdir(exist_ok=True)
        target = backend.parent / 'old-evidence'
        target.mkdir()
        link.symlink_to(target, target_is_directory=True)
        sentinel = target / 'sentinel'
    else:
        (attempt(w) / 'real-run').mkdir(parents=True)
        sentinel = attempt(w) / 'real-run/sentinel'
    if sentinel:
        sentinel.write_text('preserve')
    rc, output = invoke('prepare', **overrides)
    assert rc == 2 and 'BLOCKED:' in output, output
    assert not calls.exists()
    if sentinel:
        assert list(sentinel.parent.iterdir()) == [sentinel]
        assert sentinel.read_text() == 'preserve'


@pytest.mark.parametrize('case', ['missing-focus', 'red-focus', 'tampered-focus', 'stale-focus', 'newer-unsealed',
                                  'bad-config', 'model-forbidden', 'missing-configured-node',
                                  'moved-directory', 'work-link', 'source-hardlink'])
def test_diagnose_preflight_never_sends(project, case):
    backend, w, invoke, _, calls = project
    init_repo(project)
    if case != 'missing-focus':
        focus = focus_input(project, 'failure' if case == 'red-focus' else None)
    assert invoke('prepare')[0] == 0
    r = attempt(w) / 'real-run'
    if case == 'tampered-focus':
        (focus / 'run.log').write_text('post-seal changes')
    elif case == 'stale-focus':
        (backend / 'changed.py').write_text('# after focus')
    elif case == 'newer-unsealed':
        (w / 'focus-XYZ67890').mkdir()
    elif case == 'moved-directory':
        moved = r.rename(r.with_name('original'))
        shutil.copytree(moved, r)
        moved.rename(backend.parent / 'original')
    elif case == 'work-link':
        (r / 'render').symlink_to(w, target_is_directory=True)
    elif case == 'source-hardlink':
        (r / 'isolated.db').rename(r.parent.parent / 'fixture-original.db')
        os.link(w.parent / '绑定纠错low-stQyQxlH/snapshot.db', r / 'isolated.db')
    overrides = {'bad-config': {'FAKE_BAD_CONFIG': '1'}, 'model-forbidden': {'REPORT_FORBID_REAL_MODEL': '1'},
                 'missing-configured-node': {'FAKE_NODE_BINARY': 'missing-node'}}
    rc, output = invoke('diagnose', **overrides.get(case, {}))
    assert rc == 2 and 'BLOCKED:' in output, output
    assert calls.read_text().splitlines() == ['prepare']
    assert not (r / 'wrapper-run.claim').exists()


@pytest.mark.parametrize('mode, fault, message', [
    ('diagnose', 'crash', '预检失败'), ('diagnose', 'timeout', '预检超时'),
    ('run', 'malformed', '预检失败'), ('run', 'not-ready', '预检未确认试做页就绪'),
])
def test_worker_preflight_failure_preserves_attempt(project, mode, fault, message):
    backend, w, invoke, _, calls = project
    if mode == 'run':
        offline_inputs(project)
        assert invoke('verify-offline')[0] == 0
    else:
        init_repo(project)
        focus_input(project)
    assert invoke('prepare')[0] == 0
    r = attempt(w) / 'real-run'
    before = {p.name: p.read_bytes() for p in r.iterdir()}
    rc, output = invoke(mode, FAKE_WORKER_FAULT=fault, FAKE_RENDER_TIMEOUT='1' if fault == 'timeout' else '5')
    assert rc == 2 and 'BLOCKED:' in output and message in output, output
    assert calls.read_text().splitlines() == ['prepare', 'worker']
    assert {p.name: p.read_bytes() for p in r.iterdir()} == before
    assert not list(backend.parent.glob('gate-render-*'))
    rc, output = invoke(mode)
    assert rc == 0, output
    assert calls.read_text().splitlines() == ['prepare', 'worker', 'worker', 'run', 'archive', 'check', 'counterfactual']
