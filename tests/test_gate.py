import importlib.util
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

SRC = Path(__file__).resolve().parents[1] / 'hooks' / 'unified'
sys.path.insert(0, str(SRC))
spec = importlib.util.spec_from_file_location('gate', SRC / 'unified-gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class Matching(unittest.TestCase):
    def signature(self, keys):
        item = {'id': 'watch', 'key': 'id', 'expect': {}}
        return gate.match_signature([gate.evaluate_records(item, [{'id': v} for v in keys])])

    def test_tail_changes(self):
        for size in (500, 501, 1000):
            with self.subTest(size=size):
                keys = [f'{i:04}' for i in range(size)]
                self.assertEqual(self.signature(keys), self.signature(reversed(keys)))
                self.assertNotEqual(self.signature(keys), self.signature(keys[:-1] + ['Z']))

    def test_key_type(self):
        self.assertNotEqual(self.signature([1]), self.signature(['1']))

    def test_invalid_key(self):
        for row in ({}, {'id': None}, {'id': True}, {'id': []}):
            with self.subTest(row=row), self.assertRaises(ValueError):
                gate.evaluate_records({'id': 'x', 'key': 'id', 'expect': {}}, [row])

    def test_interval(self):
        for elapsed in (0, 239, 240, 299, 300):
            with self.subTest(elapsed=elapsed):
                self.assertEqual(gate.should_fire('live', 'T', elapsed, 0, 5), elapsed >= 300)


class Hook(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ('unified-gate.sh', 'unified-gate.py', 'validate_gate.py'):
            shutil.copyfile(SRC / name, self.root / name)
        self.config = json.loads((SRC / 'gate.example.json').read_text())
        self.hook = self.config['hooks']['queue-gate']
        self.item = self.config['items'][2]
        self.queue = self.root / 'queue.json'
        self.item['source']['path'] = str(self.queue)
        self.queue.write_text('{"active":[{"id":"private-name"}]}')
        self.state = self.root / 'state' / 'queue-gate.json'
        self.log = self.root / 'log' / 'queue-gate.jsonl'
        self.runtime = self.root / 'runtime.sh'
        self.runtime.write_text('wake() { echo WAKE; exit "${FAIL:-0}"; }\n'
                                'silent() { echo SILENT; exit 0; }\nlog() { echo "$2"; }\n')

    def poll(self, **env):
        (self.root / 'gate.json').write_text(json.dumps(self.config))
        options = dict(PATH=os.environ['PATH'], HATCH_HOOK_RUNTIME=str(self.runtime),
                       HATCH_HOOK_ID='queue-gate', GATE_LOG_DIR=str(self.log.parent),
                       GATE_STATE_DIR=str(self.state.parent), GATE_LOCK_DIR=str(self.state.parent))
        return subprocess.run(['bash', str(self.root / 'unified-gate.sh')],
                              env={**options, **env}, text=True, capture_output=True, timeout=10)

    def last(self):
        return json.loads(self.log.read_text().splitlines()[-1])

    def age(self, seconds):
        state = json.loads(self.state.read_text())
        state['last_fire_at'] -= seconds
        self.state.write_text(json.dumps(state))

    def test_change(self):
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')
        self.assertTrue(self.last()['seeded'])
        self.queue.write_text('{"active":[]}')
        self.age(250)
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')
        self.age(60)
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')
        self.age(310)
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')

    def test_private(self):
        self.poll()
        self.assertNotIn('private-name', self.log.read_text())
        self.assertNotIn('private-name', self.state.read_text())

    def test_dry(self):
        result = self.poll(HATCH_HOOK_DRY_RUN='1')
        self.assertIn('SILENT', result.stdout)
        self.assertNotIn('private-name', result.stdout)
        self.assertFalse(self.state.exists() or self.log.exists())

    def test_failed_wake(self):
        self.poll()
        self.age(310)
        self.queue.write_text('{"active":[]}')
        self.assertEqual(self.poll(FAIL='1').stdout.strip(), 'SILENT')
        self.assertEqual(self.last()['error_type'], 'wake_failed')
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')

    def test_old_signature(self):
        self.state.parent.mkdir()
        self.state.write_text(json.dumps({'last_fire_at': 0, 'last_signature': '[]'}))
        self.hook['on_change_safetynet_min'] = 10**9
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')
        self.assertTrue(json.loads(self.state.read_text())['last_signature'].startswith('v2:'))
        self.age(310)
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')

    def test_no_state_in_shadow(self):
        self.hook['mode'] = 'shadow'
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')
        self.assertFalse(self.state.exists())
        self.assertIn('digest', self.last()['items'][0])

    def test_remote_failure(self):
        # SSHへは接続せず、終了コードだけを模擬する。
        result = self.poll(HATCH_HOOK_ID='inbox-gate', GATE_SSH_COMMAND='false')
        self.assertEqual(result.stdout.strip(), 'SILENT')
        self.log = self.log.with_name('inbox-gate.jsonl')
        self.assertEqual(self.last()['items'][0]['error_type'], 'ssh_failed')

    def test_write_errors(self):
        self.log.parent.touch()
        self.assertIn('log_write_failed', self.poll().stderr)
        self.log.parent.unlink()
        # リンク先がないため状態の読み込みは初回扱い、保存先の作成だけ失敗する。
        broken = self.root / 'broken'
        broken.symlink_to(self.root / 'missing', target_is_directory=True)
        self.assertIn('state_failed', self.poll(GATE_STATE_DIR=str(broken)).stderr)
        self.assertEqual(self.last()['error_type'], 'state_failed')

    def test_level(self):
        self.hook['on_change_safetynet_min'] = 0
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')
        self.assertEqual(self.poll().stdout.strip(), 'SILENT')
        self.age(310)
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')

    def test_error_and_recovery(self):
        self.poll()
        self.age(310)
        self.queue.write_text('{')
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')
        self.assertEqual(self.last()['items'][0]['error_type'], 'invalid_json')
        self.age(310)
        self.queue.write_text('{"active":[]}')
        self.assertEqual(self.poll().stdout.strip(), 'WAKE')

    def test_sqlite(self):
        db = self.root / 'sample.db'
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.executescript("CREATE TABLE items(id, status, data);"
                           "INSERT INTO items VALUES(1,'submitted','unused'),(2,'done','unused');")
        item = self.config['items'][1]
        item['source']['db'] = str(db)
        self.assertEqual(list(gate.local_read(item)), [{'id': 1, 'status': 'submitted'}])
        # 旧table形式ではSQLのWHERE相当をゲートの条件に指定する。
        item['source'] = {'kind': 'local_sqlite', 'path': str(db), 'table': 'items'}
        item['where'] = [{'field': 'status', 'op': 'eq', 'value': 'submitted'}]
        rows = gate.local_read(item)
        self.assertNotIsInstance(rows, list)
        self.assertNotIn('data', next(gate.local_read(item)))
        self.assertEqual(gate.evaluate_records(item, rows)['n'], 1)
        item['where'] = []
        item['source'] = {'kind': 'local_sqlite', 'db': str(db),
                          'query': 'SELECT id, status FROM items WHERE status = :s',
                          'params': {'s': 'submitted'}}
        self.assertEqual(list(gate.local_read(item)), [{'id': 1, 'status': 'submitted'}])
