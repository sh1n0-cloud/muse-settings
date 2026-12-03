#!/usr/bin/env python3
"""Unified polling gate for Muse hooks.

Reads a declarative config (gate.json), evaluates every watched source
for one hook, and prints FIRE when an agent should be woken or SILENT
when nothing needs one. The gate itself uses no model tokens. Treat the
config as read-only while evaluating.
"""
import argparse
import fcntl
import fnmatch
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
    selected = []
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
            selected.append(rec)
    keys = sorted(str(r[item['key']]) for r in selected if isinstance(r.get(item['key']), (str, int)))
    return {'id': item['id'], 'R': 'T' if selected else 'F', 'n': len(selected), 'ids': keys[:200], 'ids_truncated': len(keys) > 200, 'keys': keys[:500], 'keys_truncated': len(keys) > 500}


def should_fire(mode, result, now, last, interval):
    return mode == 'live' and result == 'T' and (last is None or now - last >= (interval - 1) * 60)


# A hook whose config sets on_change_safetynet_min above zero fires on
# change instead of on presence. It wakes only when the target set (the
# matched keys and count of every item) differs from the set at the last
# firing, and once more when the safetynet interval passes with no
# change, so time-based conditions cannot be lost. Presence-based hooks
# with a long-lived target set otherwise wake on every throttle interval
# for as long as the set stays non-empty.


def match_signature(results):
    return json.dumps([[r['id'], r.get('keys', []), r['n']] for r in results], ensure_ascii=True, sort_keys=True)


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
    p = subprocess.run(command + ['python3 -c ' + shlex.quote(REMOTE)], input=json.dumps(items), text=True, capture_output=True, timeout=host['timeout_sec'], check=True)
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
    uri = Path(os.path.expanduser(s.get('path', s.get('db')))).resolve().as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True)
    try:
        db.row_factory = sqlite3.Row
        if 'table' in s:
            # SQLite identifiers cannot be bound as parameters, so
            # double quotes are escaped instead.
            table = '"' + s['table'].replace('"', '""') + '"'
            cur = db.execute('SELECT * FROM ' + table)
        else:
            cur = db.execute(s['query'], s.get('params', []))
        cols = {x[0] for x in cur.description}
        if not set(item['expect'].get('columns', [])) <= cols:
            raise ValueError('columns missing')
        return [dict(r) for r in cur]
    finally:
        db.close()


def stamp(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--hook', required=True)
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
        if remote:
            try:
                data = remote_read(remote, config['hosts'][remote[0]['source']['host']])
            except Exception:
                data = {}
        results = []
        for item in items:
            try:
                if item['source']['kind'] == 'remote_files':
                    records = data[item['id']]['records']
                else:
                    records = local_read(item)
                if not isinstance(records, list):
                    raise ValueError('invalid records')
                results.append(evaluate_records(item, records))
            except Exception:
                results.append({'id': item['id'], 'R': 'N', 'n': None, 'ids': [], 'ids_truncated': False})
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
            spacing_ok = last is None or t0 - last >= (hook['interval_min'] - 1) * 60
            safetynet_due = last is not None and t0 - last >= hook['on_change_safetynet_min'] * 60
            fire = not dry and hook['mode'] == 'live' and spacing_ok and (sig != last_sig or safetynet_due)
        else:
            fire = not dry and should_fire(hook['mode'], rh, t0, last, hook['interval_min'])
        # Keep 30 seconds of headroom under the runtime's 600 second
        # limit for hook scripts.
        if fire and time.monotonic() - start > 570:
            fire = False
        if fire or seeded:
            new_state = {'last_fire_at': t0}
            if on_change:
                new_state['last_signature'] = sig
            try:
                state_dir.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=state_dir, delete=False) as f:
                    tmp = f.name
                    json.dump(new_state, f)
                os.replace(tmp, statefile)
                with statefile.open(encoding='utf-8') as f:
                    if json.load(f) != new_state:
                        raise ValueError('state verification failed')
            except Exception:
                fire = False
                seeded = False
        result = {'inv': os.environ.get('HATCH_HOOK_INVOCATION_ID') or None, 't0': stamp(t0), 't_end': stamp(time.time()), 'mode': hook['mode'], 'items': results, 'R_h': rh, 'fire': fire}
        if on_change:
            result['sig_changed'] = sig != last_sig
            result['seeded'] = seeded
        if dry:
            print(json.dumps(result, ensure_ascii=True))
        else:
            try:
                log_dir.mkdir(parents=True, exist_ok=True)
                with (log_dir / (args.hook + '.jsonl')).open('a', encoding='utf-8') as f:
                    f.write(json.dumps(result, ensure_ascii=True) + '\n')
            except OSError:
                pass
        print('FIRE' if fire else 'SILENT')
    except Exception as e:
        print(f'gate error: {type(e).__name__}: {e}', file=sys.stderr)
        print('SILENT')
    finally:
        if lock is not None:
            lock.close()


if __name__ == '__main__':
    main()
