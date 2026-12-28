#!/usr/bin/env python3
"""Opt-in, single-task native headless pilot. Never enter API setup or billing."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time

import external_suite
import grade
import host_resources
import native_report
import native_usage
import prompting
import provenance
import run_bench

HERE = Path(__file__).resolve().parent
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def validate(cfg):
    keys = {'provider', 'model', 'task_id', 'dsh_version', 'image', 'network', 'execution_mode'}
    require(keys <= cfg.keys() <= keys | {'_dir', 'reasoning_effort', 'services', 'preset'},
            'Missing or unexpected native settings; no keys, URLs or API fallback allowed')
    require(cfg['execution_mode'] == 'dsh-native', 'Expected dsh-native')
    require(cfg.get('preset', 'headless') == 'headless', 'Headless cannot select a Desktop agent preset')
    services = cfg.get('services', [])
    require(isinstance(services, list), 'Expected a service list')
    ids = [cfg[k] for k in ('provider', 'model', 'task_id', 'dsh_version')]
    if 'reasoning_effort' in cfg:
        ids.append(cfg['reasoning_effort'])
    require(all(isinstance(s, str) and ID.fullmatch(s) for s in ids + services), 'Invalid native identifier')
    require(re.fullmatch(r'sha256:[a-f0-9]{64}', str(cfg['image'])), 'Pin a local Docker image ID')
    require(re.fullmatch(r'bench-[a-z0-9-]+', str(cfg['network'])), 'Dedicated internal network required')


def overlay(cfg, catalog, probe='/tmp/probe.cjs'):
    services = cfg.get('services', [])
    selection = {'provider': cfg['provider'], 'model': cfg['model']}
    if 'reasoning_effort' in cfg:
        selection['reasoningEffort'] = cfg['reasoning_effort']
    observer = {'id': 'native-probe', 'name': probe,
                'config': {'catalog': catalog, 'provider': cfg['provider'], 'services': services}}
    # Title generation makes a second model request outside step_end usage.
    disabled = ['session-title-llm', 'tool-web', 'tool-subagent', 'tool-subagent-fork',
                'session-telemetry-otel', 'llm-retry']
    return [{'id': 'agent-default-model', 'config': selection},
            {'id': 'headless-runner', 'disabled': catalog, 'inject': ['headlessStartup'] + services},
            {'id': 'session-log-deepseek', 'config': {'enabled': False}},
            *({'id': name, 'disabled': True} for name in disabled),
            {'insert': [observer]}]


def check_catalog(cfg, routes):
    matches = [r for r in routes if (r['provider'], r['model']) == (cfg['provider'], cfg['model'])]
    require(len(matches) == 1, 'Missing or ambiguous provider/model in DSH catalog')
    efforts = matches[0]['efforts']
    require(isinstance(efforts, list) and (cfg.get('reasoning_effort') in efforts if efforts else
            'reasoning_effort' not in cfg), 'Select an explicit supported effort, or omit for locked models')


def docker(args, **kw):
    # No CLI diagnostics, user environment pass-through (-e KEY), or log files.
    return subprocess.run(['docker'] + args, stderr=subprocess.DEVNULL, stdout=subprocess.PIPE, **kw)


def invoke(cfg, prompt=None, timeout=60, *, discover=False):
    require(not host_resources.guard_reasons({}, host_resources.memory_status()), 'Host memory gate closed')
    net = docker(['network', 'inspect', '--format', '{{.Internal}} {{.Id}}', cfg['network']], timeout=15)
    require(net.returncode == 0 and re.fullmatch(rb'true [a-f0-9]{64}', net.stdout.strip()),
            'An isolated internal Docker network is required')
    name = 'native-' + secrets.token_hex(12)
    patch = overlay(cfg, prompt is None)
    if discover:
        require(prompt is None, 'Discovery cannot start a task')
        patch[-1]['insert'][0]['config'].pop('provider')
    payload = {'probe': (HERE / 'native_probe.cjs').read_text(encoding='utf-8'),
               'overlay': patch, 'prompt': prompt, 'pin': cfg['dsh_version']}
    args = ['run', '--rm', '-i', '--pull=never', '--name', name, '--log-driver=none',
            '--network', net.stdout.split()[1].decode(), '--cap-drop=ALL', '--security-opt=no-new-privileges',
            '--read-only', '--user=1000:1000', '--pids-limit=128', '--memory=1g', '--cpus=1',
            '--tmpfs=/tmp:rw,nosuid,nodev,size=256m,mode=1777',
            '--tmpfs=/work:rw,nosuid,nodev,size=16m,mode=1777', '-w', '/work',
            '-e', 'HOME=/tmp/home', '-e', 'DSH_HOME=/tmp/dsh', '--entrypoint=node', cfg['image'],
            '-e', (HERE / 'native_container.cjs').read_text(encoding='utf-8')]
    try:
        p = docker(args, input=json.dumps(payload).encode(), timeout=timeout)
    except BaseException:
        try:
            cleanup = docker(['rm', '-f', name], timeout=15)
            if cleanup.returncode:
                print('Container cleanup unverified:', name, file=sys.stderr)
        except (OSError, subprocess.SubprocessError):
            print('Container cleanup unverified:', name, file=sys.stderr)
        raise
    rows = [json.loads(line) for line in p.stdout.splitlines()]
    require(rows and rows[0] == {'type': 'version', 'value': cfg['dsh_version']}, 'DSH version mismatch')
    return p.returncode, rows[1:]


def project(cfg, rc, events):
    stream, routes, sources, counts, answers = [], [], [], [], []
    for event in events:
        target = {'route': routes, 'source': sources, 'counts': counts, 'submission': answers}
        target.get(event['type'], stream).append(event)
    result = native_usage.summarize(stream, rc)
    if result['status'] != 'ok':
        return result, None
    expected = (cfg['provider'], cfg['model'])
    require(routes and sources and all((r['provider'], r['model']) == expected for r in routes + sources)
            and all(r.get('reasoningEffort') == cfg.get('reasoning_effort') for r in routes),
            'Missing or mixed DSH route evidence')
    require(len(answers) == len(counts) == result['metrics']['turns'] == 1, 'Incomplete attempt')
    for key in ('retries', 'compactions'):
        value = counts[0][key]
        require(type(value) is int and 0 <= value < 2**53, 'Invalid event count')
        result['metrics'][key] = value
    for field, key in [('modelMs', 'model_s'), ('toolMs', 'tool_s'), ('ttftMs', 'ttft_s')]:
        value = counts[0].get(field)
        if type(value) in (float, int) and 0 <= value < 2**53:
            result['metrics'][key] = value / 1000
            result['sources'][key] = 'DSH event-derived'
    reads = [e.get('input') for e in stream if e['type'] == 'tool_call' and e['tool'] == 'read']
    if all(isinstance(r, dict) and isinstance(r.get('file_path'), str) for r in reads):
        result['metrics']['repeated_reads'] = len(reads) - len({r['file_path'] for r in reads})
        result['sources']['repeated_reads'] = 'DSH read calls, exact file_path only'
    answer = answers[0]['answer']
    require(isinstance(answer, str) and len(answer.encode()) <= 256, 'Invalid submission')
    return result, answer


def prepare(cfg):
    validate(cfg)
    tasks = HERE.parent / 'tasks'
    task = next((t for t in run_bench.load_tasks(str(tasks), 'main') if t['task_id'] == cfg['task_id']), None)
    require(task and task['grader'] in ('mcq', 'exact_int') and not prompting.revision(task),
            'Pilot supports single-turn built-in MCQ and integer tasks only')
    tdir = task['_task_dir']
    prompt = prompting.render(task)
    require(prompt.strip(), 'Empty prompt')
    with tempfile.TemporaryDirectory() as tmp:
        work = os.path.join(tmp, 'work')
        run_bench.stage_workspace(task, tdir, work, True)
        require(os.listdir(work) == ['.gitkeep'] and not (Path(work) / '.gitkeep').stat().st_size
                and not run_bench.preflight(prompt, work, {}, [], []),
                'Pilot requires a clean, empty workspace and a leak-free prompt')
    identity = {k: v for k, v in cfg.items() if k != '_dir'}
    identity['task_sha'] = external_suite.task_fingerprint(task, tdir)
    files = ['native.py', 'native_usage.py', 'native_probe.cjs', 'native_container.cjs', 'grade.py', 'prompting.py']
    identity['runner'] = {name: provenance.file_digest(str(HERE / name)) for name in files}
    return task, prompt, identity


def attempt(cfg, task, prompt, identity):
    start = time.monotonic()
    try:
        rc, events = invoke(cfg, prompt, min(task.get('timeout_s', 1200), 180))
        result, answer = project(cfg, rc, events)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RecursionError) as exc:
        result = native_usage.summarize([], 1, isinstance(exc, subprocess.TimeoutExpired))
        answer = None
    result['metrics']['wall_s'] = round(time.monotonic() - start, 3)
    result['metrics']['timeouts'] = int(result['status'] == 'timeout')
    for key in ('ttft_s', 'model_s', 'tool_s', 'repeated_reads', 'retries', 'compactions', 'cost_per_success'):
        if key not in result['metrics']:
            result['metrics'][key] = None
            result['sources'][key] = 'unavailable'
    result['sources']['wall_s'] = 'runner monotonic clock (includes container startup)'
    result.update(task_id=task['task_id'], experiment_id=provenance.digest(identity), passed=None)
    if answer is not None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'ANSWER.txt').write_text(answer, encoding='utf-8')
            try:
                require(external_suite.task_fingerprint(task, task['_task_dir']) == identity['task_sha'],
                        'Task changed during pilot')
                grade_result = grade.grade(task['_task_dir'], tmp)
                require('grader_error' not in grade_result['detail'], 'Grading failed')
                result['passed'] = grade_result['pass']
            except Exception:
                result['status'] = 'grader_error'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--dry-run', action='store_true', help='Offline plan only')
    group.add_argument('--catalog', action='store_true', help='List DSH route and effort IDs in the image')
    group.add_argument('--check', action='store_true', help='Probe the image catalog, no generation')
    group.add_argument('--run-one', metavar='NEW_OUTPUT_DIRECTORY', type=Path)
    args = parser.parse_args()
    try:
        cfg = run_bench.load_cfg(args.config, execution_mode='dsh-native')
    except SystemExit:
        raise SystemExit('Invalid native configuration. Expected a unique-key dsh-native JSON object.') from None
    try:
        task, prompt, identity = prepare(cfg)
        if args.dry_run:
            print('Offline plan: 1 task, 1 attempt. Catalog and authentication NOT verified.')
            return
        rc, rows = invoke(cfg, discover=True) if args.catalog else invoke(cfg)
        require(rc == 0 and len(rows) == 1 and rows[0]['type'] == 'catalog', 'Catalog unavailable')
        if args.catalog:
            for route in rows[0]['routes']:
                fields = [route['provider'], route['model'], *route['efforts']]
                if all(isinstance(s, str) and ID.fullmatch(s) for s in fields):
                    print(*fields)
            return
        check_catalog(cfg, rows[0]['routes'])
        if args.check:
            print('Catalog matched. Authentication NOT verified.')
            return
        out = args.run_one
        out.mkdir(exist_ok=False)
        report = native_report.build([attempt(cfg, task, prompt, identity)])
        report['conditions'] = identity
        (out / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        (out / 'report.html').write_text(native_report.render(report), encoding='utf-8')
        if report['attempts'][0]['status'] != 'ok':
            raise SystemExit(1)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, RecursionError):
        raise SystemExit('Native check failed: verify config, task, isolated image, services and route. No fallback.') from None


if __name__ == '__main__':
    main()
