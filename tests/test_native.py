"""No Docker daemon, accounts, or remote services required."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'bench'))
import native


@pytest.fixture
def cfg():
    return native.run_bench.load_cfg(ROOT / 'config.native.example.json', execution_mode='dsh-native')


def events(cfg):
    route = {k: cfg[k] for k in ('provider', 'model')}
    return [dict(type='session', sessionId='s', cwd='/work'),
            dict(type='status', phase='turn_start', turn=1),
            dict(type='status', phase='step_start', turn=1, step=1),
            dict(type='route', **route, reasoningEffort='high'), dict(type='source', **route),
            dict(type='status', phase='step_end', turn=1, step=1, usage=dict(inputTokens=8, outputTokens=4)),
            dict(type='counts', retries=0, compactions=0),
            dict(type='status', phase='turn_end', turn=1, reason={'kind': 'completed'}),
            dict(type='final', sessionId='s', reason={'kind': 'completed'}, text='private text'),
            dict(type='submission', answer='B')]


def test_default_api_no_fallback(tmp_path):
    path = tmp_path / 'cfg.json'
    path.write_text('{}')
    assert native.run_bench.load_cfg(path)['_dir'] == str(tmp_path)
    with pytest.raises(SystemExit):
        native.run_bench.load_cfg(ROOT / 'config.native.example.json')


@pytest.mark.parametrize('bad', [dict(preset='other'), dict(image='latest'), dict(network='host'),
                                 dict(api_key='synthetic'), dict(dsh_home='.'), dict(model='../wrong'),
                                 dict(execution_mode='unknown'), dict(services=[None])])
def test_refuse_unsafe_settings(cfg, bad):
    with pytest.raises(ValueError):
        native.validate({**cfg, **bad})


def test_catalog_route_and_effort(cfg):
    routes = [dict(provider=cfg['provider'], model=cfg['model'], efforts=['high'])]
    native.check_catalog(cfg, routes)
    for change in [dict(model='wrong'), dict(reasoning_effort='unsupported'), dict(provider='wrong')]:
        with pytest.raises(ValueError):
            native.check_catalog({**cfg, **change}, routes)
    assert native.overlay(cfg, True)[1]['disabled'] is True
    assert native.overlay(cfg, False)[0]['config']['reasoningEffort'] == 'high'


def test_route_mismatch_and_subagents(cfg):
    for index in (3, 4):
        data = events(cfg)
        data[index]['model'] = 'unexpected'
        with pytest.raises(ValueError):
            native.project(cfg, 0, data)
    data = events(cfg)
    data.insert(3, dict(type='unexpected_session'))
    assert native.project(cfg, 0, data)[0]['status'] == 'invalid'


def test_missing_usage_is_not_a_free_run(cfg):
    data = events(cfg)
    data[5].pop('usage')
    data[6].update(modelMs=1250, toolMs=0)
    result, answer = native.project(cfg, 0, data)
    assert answer == 'B' and result['status'] == 'ok' and not result['usage_complete']
    assert result['metrics']['input_tokens'] is None
    assert result['metrics']['model_s'] == 1.25 and result['metrics']['tool_s'] == 0


@pytest.mark.parametrize('code, expected', [(401, 'auth_error'), (429, 'rate_limit')])
def test_no_retry_or_fallback(cfg, monkeypatch, code, expected):
    calls = []

    def fake(*args):
        calls.append(True)
        return 1, [{'type': 'error', 'message': f'{code} private fixture'}]

    monkeypatch.setattr(native, 'invoke', fake)
    row = native.attempt(cfg, {'task_id': 'id'}, 'test', {})
    assert row['status'] == expected and row['passed'] is None
    assert row['metrics']['steps'] is None and 'private fixture' not in json.dumps(row)
    assert len(calls) == 1


def test_public_network_refused(cfg, monkeypatch):
    monkeypatch.setattr(native.host_resources, 'memory_status', lambda: dict(
        commit_available_bytes=8 * 1024**3, physical_available_bytes=4 * 1024**3))

    def inspect(args, **kw):
        assert args[:2] == ['network', 'inspect']
        return subprocess.CompletedProcess([], 0, b'false ' + b'a' * 64)

    monkeypatch.setattr(native, 'docker', inspect)
    with pytest.raises(ValueError):
        native.invoke(cfg, 'test')


def test_isolation_and_cleanup(cfg, monkeypatch):
    calls = []

    def fake(args, **kw):
        calls.append(args)
        if args[0] == 'network':
            return subprocess.CompletedProcess([], 0, b'true ' + b'a' * 64)
        if args[0] == 'run':
            assert '--read-only' in args and '--log-driver=none' in args
            assert not {'-v', '--mount', '--privileged'} & set(args)
            assert 'DSH_HOME=/tmp/dsh' in args and 'synthetic-secret' not in str(kw)
            raise subprocess.TimeoutExpired(args, 1)
        return subprocess.CompletedProcess([], 0)

    monkeypatch.setenv('OPENAI_API_KEY', 'synthetic-secret')
    monkeypatch.setattr(native.host_resources, 'memory_status', lambda: dict(
        commit_available_bytes=8 * 1024**3, physical_available_bytes=4 * 1024**3))
    monkeypatch.setattr(native, 'docker', fake)
    result = native.attempt(cfg, {'task_id': 'id', 'timeout_s': 1}, 'test', {})
    assert result['status'] == 'timeout' and result['passed'] is None
    assert calls[-1] == ['rm', '-f', calls[1][calls[1].index('--name') + 1]]


def test_cli_without_proxy(cfg, tmp_path, monkeypatch):
    out = tmp_path / 'pilot'
    calls = []

    def mock(settings, prompt=None, timeout=None):
        calls.append(prompt is not None)
        if prompt is None:
            return 0, [dict(type='catalog', routes=[dict(provider=cfg['provider'], model=cfg['model'], efforts=['high'])])]
        return 0, events(cfg)

    monkeypatch.setattr(native, 'invoke', mock)
    argv = ['native.py', str(ROOT / 'config.native.example.json')]
    monkeypatch.setattr(sys, 'argv', argv + ['--dry-run'])
    native.main()
    assert calls == []
    monkeypatch.setattr(sys, 'argv', argv + ['--run-one', str(out)])
    native.main()
    assert calls == [False, True]
    raw = (out / 'report.json').read_text(encoding='utf-8')
    report = json.loads(raw)
    assert report['attempts'][0]['passed'] in (True, False)
    assert report['token_coverage'] == 1 and report['cost'] is None
    assert 'private text' not in raw and 'private text' not in (out / 'report.html').read_text(encoding='utf-8')
    with pytest.raises(SystemExit):
        native.main()
    assert calls.count(True) == 1
