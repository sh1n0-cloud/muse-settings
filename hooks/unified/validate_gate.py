#!/usr/bin/env python3
"""Syntax and shape validation for the unified gate config."""
import json
import re
import sys


class ValidationError(ValueError):
    pass


def require(ok, message):
    if not ok:
        raise ValidationError(message)


def validate_string_list(value, label):
    require(isinstance(value, list) and all(isinstance(x, str) and x for x in value), f'{label} must be a list of non-empty strings')


def validate_sqlite_params(value):
    scalar = (str, bytes, int, float)
    require(isinstance(value, (list, dict)), 'SQLite params must be a list or mapping')
    values = value if isinstance(value, list) else value.values()
    require(all(x is None or isinstance(x, scalar) for x in values), 'SQLite params must contain scalar values')


def validate(c):
    require(isinstance(c, dict) and c.get('schema') == 'unified-gate/v1', 'schema is invalid')
    require(set(c) == {'schema', 'hosts', 'hooks', 'items'}, 'top level keys are invalid')
    require(isinstance(c['hosts'], dict) and isinstance(c['hooks'], dict) and isinstance(c['items'], list), 'hosts/hooks/items have wrong types')
    for name, host in c['hosts'].items():
        require(isinstance(host, dict) and set(host) == {'ssh', 'timeout_sec'}, f'host {name} is invalid')
        require(isinstance(host['ssh'], list) and bool(host['ssh']) and all(isinstance(x, str) and x for x in host['ssh']), f'host {name} has an invalid ssh command')
        require(type(host['timeout_sec']) in (int, float) and host['timeout_sec'] > 0, f'host {name} has an invalid timeout')
    fields = {'status', 'mode', 'target_chat', 'prompt_ref', 'interval_min', 'on_change_safetynet_min', 'ledger', 'safety_net', 'origin'}
    for name, h in c['hooks'].items():
        require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_-]+', name) is not None, 'hook ID is invalid')
        require(isinstance(h, dict) and set(h) == fields, f'hook {name} has missing or extra fields')
        require(h['status'] in ('candidate', 'equivalent-reference') and h['mode'] in ('shadow', 'live', 'stopped'), f'hook {name} has an invalid status or mode')
        require(h['status'] != 'equivalent-reference' or h['mode'] == 'stopped', f'hook {name} has an invalid status/mode combination')
        require(type(h['interval_min']) in (int, float) and h['interval_min'] > 0, f'hook {name} has an invalid interval')
        require(all(isinstance(h[k], str) and h[k] for k in fields - {'interval_min', 'on_change_safetynet_min'}), f'hook {name} has an empty string field')
        require(type(h['on_change_safetynet_min']) in (int, float) and h['on_change_safetynet_min'] >= 0, f'hook {name} on_change_safetynet_min is invalid')
        require(h['safety_net'].split(':', 1)[-1] != h['origin'].split(':', 1)[-1], f'hook {name} safety_net and origin are identical')
    seen = set()
    for item in c['items']:
        require(isinstance(item, dict) and {'id', 'hook', 'source', 'select', 'key', 'expect'} <= item.keys() and set(item) <= {'id', 'hook', 'source', 'select', 'key', 'where', 'expect'}, 'item has missing or extra fields')
        require(isinstance(item['id'], str) and item['id'] and item['id'] not in seen, 'item id is invalid or duplicated')
        seen.add(item['id'])
        require(item['hook'] in c['hooks'] and isinstance(item['key'], str) and item['key'], 'hook or key is invalid')
        s = item['source']
        require(isinstance(s, dict) and s.get('kind') in ('remote_files', 'local_json', 'local_sqlite'), 'source is invalid')
        kind = s['kind']
        required = {'remote_files': {'kind', 'host', 'dir', 'glob'}, 'local_json': {'kind', 'path'}, 'local_sqlite': {'kind', 'path', 'table'} if 'path' in s or 'table' in s else {'kind', 'db', 'query'}}[kind]
        require(required <= s.keys() and set(s) <= required | ({'params'} if kind == 'local_sqlite' and 'query' in required else set()), 'source has missing or extra fields')
        require(all(isinstance(s[k], str) and s[k] for k in required), 'source has wrong field types')
        if kind == 'local_sqlite' and 'params' in s:
            validate_sqlite_params(s['params'])
        if kind == 'remote_files':
            require(s['host'] in c['hosts'], 'host is not defined')
        if kind == 'local_sqlite' and 'query' in s:
            require(re.match(r'^\s*SELECT\b', s['query'], re.I) is not None and ';' not in s['query'], 'query must be a single SELECT statement')
        require(isinstance(item['select'], str) and re.fullmatch(r'\$(?:\.[A-Za-z0-9_-]+(?:\[\*\])?)*', item['select']) is not None and item['select'].count('[*]') <= 1, 'select is invalid')
        require(kind == 'local_json' or item['select'] == '$', 'select must be $ for this source kind')
        expect = item['expect']
        require(isinstance(expect, dict) and expect.get('source_present') is True and set(expect) <= {'source_present', 'require', 'record_keys', 'columns'}, 'expect is invalid')
        for field in ('require', 'record_keys', 'columns'):
            if field in expect:
                validate_string_list(expect[field], f'expect.{field}')
        require(kind == 'local_sqlite' or 'columns' not in expect, 'expect.columns only applies to local_sqlite')
        require(kind == 'local_json' or 'require' not in expect, 'expect.require only applies to local_json')
        require(isinstance(item.get('where', []), list), 'where is invalid')
        for cond in item.get('where', []):
            require(isinstance(cond, dict) and set(cond) == {'field', 'op', 'value'} and isinstance(cond['field'], str) and cond['field'], 'where condition is invalid')
            op, v = cond['op'], cond['value']
            require(op in ('eq', 'ne', 'in', 'not_in', 'exists', 'regex'), 'operator is invalid')
            require((op not in ('in', 'not_in') or isinstance(v, list) and len(v) > 0) and (op != 'exists' or type(v) is bool), 'operator value is invalid')
            if op == 'regex':
                require(isinstance(v, str), 'regex value must be a string')
                try:
                    re.compile(v)
                except re.error as e:
                    raise ValidationError(f'regex is invalid: {e}') from e
    require(set(c['hooks']) == {x['hook'] for x in c['items']}, 'a hook is referenced by no item')
    for hook in c['hooks']:
        hosts = {x['source']['host'] for x in c['items'] if x['hook'] == hook and x['source']['kind'] == 'remote_files'}
        require(len(hosts) <= 1, 'one hook may use at most one remote host')


def main():
    try:
        with open(sys.argv[1], encoding='utf-8') as f:
            validate(json.load(f))
    except (OSError, ValueError, KeyError, TypeError, IndexError) as e:
        print(f'config error: {e}', file=sys.stderr)
        return 1
    print('OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
