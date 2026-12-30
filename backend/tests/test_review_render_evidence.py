import asyncio
import json
import logging
import os
import subprocess
import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from app.services import preview_renderer as preview


@pytest.fixture
def worker(tmp_path, monkeypatch):
    script = tmp_path / 'worker.py'
    script.write_text('''
import json, os, sys, time
from pathlib import Path

data = json.load(sys.stdin)
calls = Path(__file__).with_suffix('.jsonl')
attempt = len(calls.read_text().splitlines()) + 1 if calls.exists() else 1
with calls.open('a') as f:
    f.write(json.dumps({'pid': os.getpid(), 'input': data}) + '\\n')
mode = os.environ['RENDER_TEST_MODE']
stage = 'navigate' if mode == 'navigate' else 'launch'
print('render-stage:' + stage, file=sys.stderr, flush=True)
print('private-url-token', file=sys.stderr, flush=True)
if mode == 'worker_error':
    print('render-error:Error', file=sys.stderr, flush=True)
    sys.exit(1)
if mode != 'once' or attempt == 1:
    if mode == 'hang':
        time.sleep(30)
    print('render-timing:' + stage + ':7', file=sys.stderr, flush=True)
    print('render-error:TimeoutError', file=sys.stderr, flush=True)
    sys.exit(3)
print(json.dumps({'jobId': data['jobId'], 'status': 'ok', 'stage': 'ok'}))
''')
    monkeypatch.setattr(preview, 'WORKER_PATH', script)
    return script.with_suffix('.jsonl')


def renderer(tmp_path, *, binary=sys.executable, timeout=3, base_url='http://127.0.0.1:1'):
    return preview.PreviewRenderer(SimpleNamespace(
        render_base_url=base_url, node_binary=binary,
        render_artifact_dir=tmp_path / 'render', render_timeout_seconds=timeout,
        render_max_concurrency=1,
    ))


def test_launch_recovery_reuses_payload_and_supply(tmp_path, worker, monkeypatch, caplog):
    monkeypatch.setenv('RENDER_TEST_MODE', 'once')
    caplog.set_level(logging.INFO, logger=preview.__name__)
    data = {'payload': {'rows': [{'name': 'one', 'value': 17}]}, 'targetId': 'one',
            'supplyDigest': {'dataIdentity': 'fixed', 'window': {'period': 'yesterday'}}}
    result = asyncio.run(renderer(tmp_path).render(data, expected_input_hash='expected'))
    first, second = [json.loads(line) for line in worker.read_text().splitlines()]
    for call in (first, second):
        assert call['input']['payload'] == data['payload']
        assert call['input']['supplyDigest'] == data['supplyDigest']
        assert call['input']['targetId'] == 'one'
        assert call['input']['expectedInputHash'] == 'expected'
        with pytest.raises(ProcessLookupError):
            os.kill(call['pid'], 0)
    assert first['input']['artifactDir'] != second['input']['artifactDir']
    assert result['jobId'] == second['input']['jobId'] != first['input']['jobId']
    assert result['status'] == 'ok'
    assert 'launch_retry' in caplog.text and "'launch': 7" in caplog.text
    assert 'private-url-token' not in caplog.text


@pytest.mark.parametrize(('mode', 'error', 'stage', 'count'), [
    ('always', preview.RenderTimeoutError, 'launch', 2),
    ('navigate', preview.RenderTimeoutError, 'navigate', 1),
    ('worker_error', preview.RenderInfraError, 'launch', 1),
    ('hang', preview.RenderTimeoutError, 'launch', 1),
])
def test_launch_recovery_has_fixed_failure_bound(tmp_path, worker, monkeypatch, mode, error, stage, count):
    monkeypatch.setenv('RENDER_TEST_MODE', mode)
    async def run():
        render = renderer(tmp_path, timeout=1)
        with pytest.raises(error) as caught:
            await render.render({})
        calls = [json.loads(line) for line in worker.read_text().splitlines()]
        assert len(calls) == count
        assert caught.value.diagnostic['renderStage'] == stage
        assert 'private-url-token' not in str(caught.value)
        attempts = caught.value.diagnostic['renderTiming']['attempts']
        assert [item['retry'] for item in attempts] == ([True, False] if count == 2 else [False])
        for call in calls:
            with pytest.raises(ProcessLookupError):
                os.kill(call['pid'], 0)
        monkeypatch.setenv('RENDER_TEST_MODE', 'once')
        result = await render.render({})
        assert result['status'] == 'ok'
        assert len(result['renderTiming']['attempts']) == 1

    asyncio.run(run())


def test_cancel_reaps_only_own_worker_and_releases_queue(tmp_path, worker, monkeypatch):
    monkeypatch.setenv('RENDER_TEST_MODE', 'hang')
    with subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']) as unrelated:
        async def run():
            render = renderer(tmp_path)
            first = asyncio.create_task(render.render({}))
            async with asyncio.timeout(2):
                while not worker.exists() or not worker.read_text().strip():
                    await asyncio.sleep(.01)
            pid = json.loads(worker.read_text())['pid']

            monkeypatch.setenv('RENDER_TEST_MODE', 'once')
            second = asyncio.create_task(render.render({}))
            await asyncio.sleep(.05)
            assert not second.done()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            result = await second
            assert result['status'] == 'ok'
            assert result['renderTiming']['queueMs'] >= 40
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
            assert unrelated.poll() is None

        try:
            asyncio.run(run())
        finally:
            unrelated.terminate()


def test_real_worker_preflight_and_render_timings(tmp_path, monkeypatch):
    from tests.test_trial_renderer import line_template_with_supply, materialized_payload, render_input_for
    from app.services.trial_service import canonical_sha256

    chrome_tmp = tmp_path / 'chrome-tmp'
    chrome_tmp.mkdir()
    monkeypatch.setenv('TMPDIR', str(chrome_tmp))
    monkeypatch.delenv('AI_ACCESS_TOKEN', raising=False)
    frontend = Path(__file__).resolve().parents[2] / 'frontend'
    handler = partial(SimpleHTTPRequestHandler, directory=frontend)
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        try:
            render = renderer(tmp_path, binary='node', timeout=20, base_url=base)
            probe = asyncio.run(render.preflight())
            assert probe['probe'] == {'browserReady': True, 'httpStatus': 200}
            assert 'screenshot' not in probe['renderTiming']['attempts'][-1]['timingsMs']

            template, supply = line_template_with_supply()
            data = render_input_for(materialized_payload(template, 'comp-line', supply), 'comp-line', supply)
            expected = canonical_sha256(data)
            result = asyncio.run(render.render(data, expected_input_hash=expected))
            assert (result['status'], result['renderInputHash'], result['hashMatches']) == ('ok', expected, True)
            assert result['charts'][0]['seriesTypes'] == ['line']
            shot = Path(result['artifactDir']) / result['screenshotRef']
            assert shot.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
            timings = result['renderTiming']['attempts'][-1]['timingsMs']
            assert {'launch', 'navigate', 'render', 'screenshot', 'cleanup'} <= timings.keys()
            assert timings['launch'] > 0 and timings['screenshot'] > 0

            with pytest.raises(preview.RenderInfraError) as caught:
                asyncio.run(renderer(tmp_path, binary='node', timeout=20, base_url=base + '/missing').preflight())
            assert caught.value.diagnostic['renderStage'] == 'navigate'
            assert len(caught.value.diagnostic['renderTiming']['attempts']) == 1
            processes = subprocess.check_output(['ps', '-axo', 'command'], text=True)
            assert str(chrome_tmp) not in processes
            assert list(chrome_tmp.iterdir()) == []
        finally:
            server.shutdown()
            thread.join()
