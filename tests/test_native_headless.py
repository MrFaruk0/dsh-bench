"""Optional integration: real DSH CLI, temporary profile, loopback-only synthetic SSE."""
import http.server
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bench'))
import native


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.server.requests += 1
        self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()
        for delta, stop in [({'role': 'assistant', 'content': 'Test'}, None), ({}, 'stop')]:
            data = dict(id='chatcmpl-test', object='chat.completion.chunk', created=1, model='local',
                        choices=[dict(index=0, delta=delta, finish_reason=stop)])
            if stop:
                data['usage'] = dict(prompt_tokens=8, completion_tokens=4, total_tokens=12)
            self.wfile.write(('data: ' + json.dumps(data) + '\n\n').encode())
        self.wfile.write(b'data: [DONE]\n\n')


def test_local_projection(tmp_path):
    if not os.environ.get('DSHB_NATIVE_CLI'):
        pytest.skip('Set DSHB_NATIVE_CLI to an absolute DSH bin.js and DSHB_NATIVE_NODE to its runtime')
    node, cli = (os.environ[k] for k in ('DSHB_NATIVE_NODE', 'DSHB_NATIVE_CLI'))
    assert Path(node).is_absolute() and Path(cli).is_absolute()
    work = tmp_path / 'work'
    work.mkdir()
    patch = tmp_path / 'fixture.yml'
    cfg = dict(provider='fixture', model='local')
    env = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TEMP', 'TMP') if k in os.environ}
    env.update(DSH_HOME=str(tmp_path / 'dsh'), USERPROFILE=str(tmp_path), HOME=str(tmp_path),
               ELECTRON_RUN_AS_NODE='1', MOCK_ONLY='dummy')
    with http.server.HTTPServer(('127.0.0.1', 0), Fixture) as server:
        server.requests = 0
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            fixture = dict(displayName='Offline', apiKeyEnv='MOCK_ONLY', api='openai-completions',
                           baseURL=f'http://127.0.0.1:{server.server_port}/v1', defaultInput=['text'],
                           models=[dict(id='local', name='local', contextWindow=131072, maxTokens=4096, input=['text'])])
            for catalog in (True, False):
                layers = [{'id': 'llm-pi-ai', 'config': {'providers': {'fixture': fixture}}}]
                layers += native.overlay(cfg, catalog, (native.HERE / 'native_probe.cjs').as_posix())
                patch.write_text(json.dumps(layers), encoding='utf-8')
                cmd = [node, cli, '--profile', 'headless', '--patch', str(patch)]
                if not catalog:
                    cmd += ['--permission-mode', 'workspace-write', '--approval-policy', 'never', '--json', '-']
                proc = subprocess.run(cmd, cwd=work, env=env, input=b'' if catalog else b'Offline fixture: no tools.',
                                      capture_output=True, timeout=35)
                assert proc.returncode == 0
                rows = [json.loads(line) for line in proc.stdout.splitlines()]
                if catalog:
                    assert server.requests == 0
                    assert rows[0]['routes'][0]['model'] == 'local'
                else:
                    assert server.requests == 1
                    result, _ = native.project(cfg, 0, rows + [dict(type='submission', answer='')])
                    assert result['status'] == 'ok' and result['metrics']['total_tokens'] == 12
                    assert result['metrics']['ttft_s'] >= 0
                    assert result['metrics']['model_s'] >= 0
                    assert result['metrics']['tool_s'] == 0
        finally:
            server.shutdown()
            worker.join()
