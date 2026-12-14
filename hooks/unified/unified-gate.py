#!/usr/bin/env python3
"""Unified polling gate for Muse hooks.

Reads a declarative config (gate.json), evaluates every watched source
for one hook, and prints FIRE when an agent should be woken or SILENT
when nothing needs one. The gate itself uses no model tokens. Treat the
config as read-only while evaluating.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

from validate_gate import validate

ROOT = Path(__file__).resolve().parent


def evaluate_records(item, records):
    keys = []
    for rec in records:
        if not isinstance(rec, dict):
            raise ValueError('record is not an object')
        if any(k not in rec for k in item['expect'].get('record_keys', [])):
            raise ValueError('record_keys missing')
        match = True
        for cond in item.get('where', []):
            field, op, val = cond['field'], cond['op'], cond['value']
            present = field in rec
            candidate = rec.get(field)
            if op == 'regex':
                if field == 'name' and isinstance(candidate, str) and candidate.endswith('\n'):
                    candidate = candidate[:-1]
                result = present and isinstance(candidate, str) and re.search(val, candidate) is not None
            elif op == 'exists':
                result = present == val
            elif op == 'eq':
                result = present and candidate == val
            elif op == 'ne':
                result = not present or candidate != val
            elif op == 'in':
                result = present and candidate in val
            else:
                result = not present or candidate not in val
            match &= result
        if match:
            key = rec.get(item['key'])
            if type(key) not in (str, int):
                raise ValueError('invalid record key')
            # JSONで型と境界を保ち、取得順やログの表示上限に左右されず全件を比較する。
            keys.append(json.dumps(key, ensure_ascii=True))
    keys.sort()
    digest = hashlib.sha256()
    for key in keys:
        digest.update(key.encode('ascii') + b'\n')
    return {'id': item['id'], 'R': 'T' if keys else 'F', 'n': len(keys),
            'digest': digest.hexdigest()}


def interval_due(now, last, interval):
    return last is None or now - last >= interval * 60


def should_fire(mode, result, now, last, interval):
    return mode == 'live' and result == 'T' and interval_due(now, last, interval)


# A hook whose config sets on_change_safetynet_min above zero fires on
# change instead of on presence. It wakes only when the target set (the
# matched keys and count of every item) differs from the set at the last
# firing, and once more when the safetynet interval passes with no
# change, so time-based conditions cannot be lost. Presence-based hooks
# with a long-lived target set otherwise wake on every throttle interval
# for as long as the set stays non-empty.


def match_signature(results):
    # 旧形式は最大500件で欠落しうるため、移行時は一度だけ変化として扱う。
    return 'v2:' + json.dumps([[r['id'], r.get('digest'), r['n']] for r in results])


# All requests go over one connection. The find output is NUL separated
# so file names containing newlines survive.
REMOTE = r'''import fnmatch,json,os,subprocess,sys
req=json.loads(sys.stdin.read())
out={}
for item in req:
 try:
  s=item['source']; d=os.path.expanduser(s['dir'])
  p=subprocess.run(['find',d,'-mindepth','1','-maxdepth','1','-type','f','-print0'],capture_output=True,check=True)
  rows=[]
  for path in p.stdout.split(b'\0'):
   if not path: continue
   name=os.fsdecode(os.path.basename(path))
   if name.startswith('.') or not fnmatch.fnmatchcase(name,s['glob']): continue
   st=os.stat(path,follow_symlinks=False)
   rows.append({'name':name,'size':st.st_size,'mtime':st.st_mtime})
  out[item['id']]={'records':rows}
 except Exception:
  out[item['id']]={'error':True}
print(json.dumps(out,ensure_ascii=True))'''


def remote_read(items, host):
    command = shlex.split(os.environ['GATE_SSH_COMMAND']) if os.environ.get('GATE_SSH_COMMAND') else host['ssh']
    # 絞り込み条件と識別キーはローカル専用。接続先には一覧取得に必要な項目だけ渡す。
    requests = [{'id': i['id'], 'source': i['source']} for i in items]
    p = subprocess.run(command + ['python3 -c ' + shlex.quote(REMOTE)], input=json.dumps(requests), text=True, capture_output=True, timeout=host['timeout_sec'], check=True)
    result = json.loads(p.stdout)
    if not isinstance(result, dict):
        raise ValueError('invalid remote response')
    return result


def local_read(item):
    s = item['source']
    if s['kind'] == 'local_json':
        with open(os.path.expanduser(s['path']), encoding='utf-8') as f:
            root = json.load(f)
        for key in item['expect'].get('require', []):
            if key not in root:
                raise ValueError('required field missing')
        values = [root]
        for part in item['select'].split('.')[1:]:
            many = part.endswith('[*]')
            key = part[:-3] if many else part
            values = [v for obj in values for v in (obj[key] if many else [obj[key]])]
        return values[0] if len(values) == 1 and isinstance(values[0], list) else values
    return sqlite_records(item)


def sqlite_records(item):
    s = item['source']
    uri = Path(os.path.expanduser(s.get('path', s.get('db')))).resolve().as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True)
    try:
        db.row_factory = sqlite3.Row
        if 'table' in s:
            # SQLite identifiers cannot be bound as parameters, so
            # double quotes are escaped instead.
            table = '"' + s['table'].replace('"', '""') + '"'
            # 存在しない条件列は従来どおり「欠落」として扱う。大きな未使用列は読まない。
            schema = db.execute('SELECT * FROM ' + table + ' LIMIT 0').description
            needed = {item['key'], *(cond['field'] for cond in item.get('where', []))}
            needed.update(item['expect'].get('record_keys', []))
            needed.update(item['expect'].get('columns', []))
            names = ['"' + name.replace('"', '""') + '"' for name, *_ in schema if name in needed]
            # 必要列が全て欠落した場合にも合成列をキーとして扱わない。
            projection = ', '.join(names) or '*'
            cur = db.execute('SELECT ' + projection + ' FROM ' + table)
        else:
            cur = db.execute(s['query'], s.get('params', []))
        cols = {x[0] for x in cur.description}
        if not set(item['expect'].get('columns', [])) <= cols:
            raise ValueError('columns missing')
        for row in cur:
            yield dict(row)
    finally:
        db.close()


def error_type(exc):
    # 設定値、取得した本文、SSHの標準エラーはログに含めない。
    for kind, code in ((subprocess.TimeoutExpired, 'timeout'),
                       (subprocess.CalledProcessError, 'ssh_failed'),
                       (json.JSONDecodeError, 'invalid_json'),
                       (sqlite3.Error, 'sqlite'),
                       (FileNotFoundError, 'not_found'),
                       (PermissionError, 'permission'),
                       (OSError, 'io'),
                       ((ValueError, KeyError, TypeError), 'invalid_data')):
        if isinstance(exc, kind):
            return code
    return 'unexpected'


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--hook', required=True)
    parser.add_argument('--dispatch', action='store_true', help='ロック内でMuseのwakeを実行')
    parser.add_argument('--config', default=str(ROOT / 'gate.json'))
    args = parser.parse_args()
    t0 = time.time()
    start = time.monotonic()
    dry = os.environ.get('HATCH_HOOK_DRY_RUN') == '1'
    state_dir = Path(os.path.expanduser(os.environ.get('GATE_STATE_DIR', '~/hooks/state/unified')))
    lock_dir = Path(os.path.expanduser(os.environ.get('GATE_LOCK_DIR', '~/hooks/state/unified')))
    log_dir = Path(os.path.expanduser(os.environ.get('GATE_LOG_DIR', '~/hooks/logs/unified')))
    lock = None
    try:
        # The hook id is used in a lock path, so it is checked before
        # the config is loaded.
        if not re.fullmatch(r'[A-Za-z0-9_-]+', args.hook):
            raise ValueError('invalid hook id')
        if not dry:
            lock_dir.mkdir(parents=True, exist_ok=True)
            lock = open(lock_dir / (args.hook + '.lock'), 'a')
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(args.config, encoding='utf-8') as f:
            config = json.load(f)
        validate(config)
        hook = config['hooks'][args.hook]
        if not dry and hook['mode'] == 'stopped':
            if args.dispatch:
                return 1
            print('SILENT')
            return
        statefile = state_dir / (args.hook + '.json')
        last_sig = None
        try:
            with statefile.open(encoding='utf-8') as f:
                state = json.load(f)
            last = state['last_fire_at']
            if type(last) not in (int, float):
                raise ValueError('invalid state')
            if isinstance(state.get('last_signature'), str):
                last_sig = state['last_signature']
        except FileNotFoundError:
            last = None
        items = [i for i in config['items'] if i['hook'] == args.hook]
        remote = [i for i in items if i['source']['kind'] == 'remote_files']
        data = {}
        remote_error = None
        if remote:
            try:
                data = remote_read(remote, config['hosts'][remote[0]['source']['host']])
            except Exception as exc:
                remote_error = error_type(exc)
        results = []
        for item in items:
            kind = item['source']['kind']
            failure = None
            try:
                if kind == 'remote_files':
                    failure = remote_error or 'remote_read'
                    records = data[item['id']]['records']
                    failure = None
                else:
                    records = local_read(item)
                if kind != 'local_sqlite' and not isinstance(records, list):
                    raise ValueError('invalid records')
                results.append(evaluate_records(item, records))
            except Exception as exc:
                results.append({'id': item['id'], 'R': 'N', 'n': None,
                                'source_kind': kind, 'error_type': failure or error_type(exc)})
        rh = 'T' if any(r['R'] == 'T' for r in results) else ('N' if any(r['R'] == 'N' for r in results) else 'F')
        on_change = hook.get('on_change_safetynet_min', 0) > 0
        sig = match_signature(results) if on_change else None
        seeded = False
        if on_change and last_sig is None:
            # On the first run, record the current set as the baseline
            # and do not fire. The set at switch-over time is handled by
            # the path being replaced.
            fire = False
            seeded = not dry and hook['mode'] == 'live'
        elif on_change:
            spacing_ok = interval_due(t0, last, hook['interval_min'])
            safetynet_due = last is not None and t0 - last >= hook['on_change_safetynet_min'] * 60
            fire = not dry and hook['mode'] == 'live' and spacing_ok and (sig != last_sig or safetynet_due)
        else:
            fire = not dry and should_fire(hook['mode'], rh, t0, last, hook['interval_min'])
        # Keep 30 seconds of headroom under the runtime's 600 second
        # limit for hook scripts.
        if fire and time.monotonic() - start > 570:
            fire = False
        failure = None
        accepted = False
        if fire or seeded:
            new_state = {'last_fire_at': t0}
            if on_change:
                new_state['last_signature'] = sig
            tmp = None
            try:
                state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=state_dir, delete=False) as f:
                    tmp = Path(f.name)
                    json.dump(new_state, f)
                if fire and args.dispatch:
                    # wakeがexitしても親はロックを保持し、成功時だけ発火済み状態を確定する。
                    # 失敗途中の出力とsilentが同時にランタイムへ渡るのを避ける。
                    command = ('source "$HATCH_HOOK_RUNTIME"\n'
                               'wake "The unified gate detected a change in a watched target"')
                    reply = subprocess.run(['bash', '-e', '-u', '-o', 'pipefail', '-c', command],
                                           check=True, stdout=subprocess.PIPE)
                    sys.stdout.buffer.write(reply.stdout)
                    sys.stdout.buffer.flush()
                    accepted = True
                os.replace(tmp, statefile)
                tmp = None
                with statefile.open(encoding='utf-8') as f:
                    if json.load(f) != new_state:
                        raise ValueError('state verification failed')
            except Exception as exc:
                failure = 'wake_failed' if isinstance(exc, subprocess.CalledProcessError) else 'state_failed'
                print(f'gate error: {failure}', file=sys.stderr)
                fire = accepted
                seeded = False
            finally:
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        print('gate error: temporary_state_cleanup', file=sys.stderr)
        result = {'inv': os.environ.get('HATCH_HOOK_INVOCATION_ID') or None, 't0': stamp(t0), 't_end': stamp(time.time()), 'mode': hook['mode'], 'items': results, 'R_h': rh, 'fire': fire}
        if failure:
            result['error_type'] = failure
        if on_change:
            result['sig_changed'] = sig != last_sig
            result['seeded'] = seeded
        if dry:
            print(json.dumps(result, ensure_ascii=True))
        else:
            try:
                log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                path = log_dir / (args.hook + '.jsonl')
                with open(path, 'a', encoding='utf-8', opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
                    f.write(json.dumps(result, ensure_ascii=True) + '\n')
            except OSError:
                print('gate error: log_write_failed', file=sys.stderr)
        if args.dispatch:
            return 0 if accepted else 1
        print('FIRE' if fire else 'SILENT')
    except Exception as e:
        print(f'gate error: {type(e).__name__}', file=sys.stderr)
        if args.dispatch:
            return 1
        print('SILENT')
    finally:
        if lock is not None:
            lock.close()


if __name__ == '__main__':
    sys.exit(main())
