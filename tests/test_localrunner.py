import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from agentos import authority
from agentos.localrunner import LocalRunner
from agentos.runtime import Runtime


@unittest.skipUnless(shutil.which('git'), 'Git is required')
class LocalRunnerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.git = shutil.which('git')
        self.git_call('init')
        (self.source / 'base.txt').write_text('base\n')
        self.git_call('add', 'base.txt')
        self.git_call('-c', 'user.name=AgentOS Test', '-c', 'user.email=test@invalid.example',
                      'commit', '-m', 'fixture')
        self.revision = self.git_call('rev-parse', 'HEAD').strip()
        self.state = self.root / 'state'
        self.runner = LocalRunner(self.state, self.root / 'worktrees', git=self.git)

    def git_call(self, *args):
        return subprocess.check_output([self.git, '-C', str(self.source), *args],
                                       stderr=subprocess.STDOUT, text=True,
                                       env={'PATH': os.defpath, 'LANG': 'C.UTF-8',
                                            'GIT_CONFIG_NOSYSTEM': '1',
                                            'GIT_CONFIG_GLOBAL': '/dev/null'})

    def prepare(self, project, **kwargs):
        return self.runner.prepare(project, self.source, self.revision, trusted=True, **kwargs)

    def submit(self, project, key, argv, **kwargs):
        return self.runner.submit(project, key, argv, trusted=True, **kwargs)

    def test_two_workers_receipts_worktree_cleanup(self):
        left = self.prepare('demo/left')
        right = self.prepare('demo/right')
        self.assertNotEqual(left, right)
        code = 'from pathlib import Path; Path("worker.txt").write_text(str(Path.cwd())); print(Path.cwd()); print(Path("base.txt").read_text().strip())'
        argv = [sys.executable, '-c', code]
        first = self.submit('demo/left', 'one', argv)
        second = self.submit('demo/right', 'two', argv)
        self.assertEqual(self.submit('demo/left', 'one', argv)['id'], first['id'])
        report = self.runner.run_once()
        self.assertEqual(report['workers_launched'], 2)
        with Runtime(self.state) as rt:
            statuses = [rt.status(first['id']), rt.status(second['id'])]
            self.assertNotEqual(statuses[0]['worker_pid'], statuses[1]['worker_pid'])
            for item, path in zip(statuses, (left, right)):
                self.assertEqual(item['state'], 'completed')
                self.assertEqual(rt.result(item['id'])['stdout'], str(path) + '\nbase\n')
                event = next(e for e in rt.events('operator') if e['task'] == item['id'] and e['kind'] == 'completed')
                receipt = rt.consume(event['id'], 'operator')
                self.assertEqual(receipt, rt.consume(event['id'], 'operator'))
                rt.ack(event['id'], 'operator')
        self.assertEqual(self.git_call('status', '--porcelain'), '')
        self.assertFalse((self.source / 'worker.txt').exists())
        self.assertEqual((left / 'worker.txt').read_text(), str(left))
        self.assertEqual((right / 'worker.txt').read_text(), str(right))
        with self.assertRaises(ValueError):
            self.runner.cleanup('demo/left')
        (left / 'worker.txt').unlink()
        (right / 'worker.txt').unlink()
        self.runner.cleanup('demo/left')
        self.runner.cleanup('demo/right')
        self.assertFalse(left.exists())
        self.assertFalse(right.exists())
        with Runtime(self.state) as rt:
            self.assertIn('base', rt.result(first['id'])['stdout'])
        self.assertEqual(self.git_call('status', '--porcelain'), '')
        self.assertEqual(self.git_call('worktree', 'list', '--porcelain').count('worktree '), 1)
        with self.assertRaises(ValueError):
            self.prepare('demo/left')

    def test_explicit_trust_conflicts_and_dirty_cleanup(self):
        with self.assertRaises(ValueError):
            self.runner.prepare('slot', self.source, self.revision)
        path = self.prepare('slot')
        self.assertEqual(path, self.prepare('slot'))
        with self.assertRaises(ValueError):
            self.runner.submit('slot', 'k', ['/bin/echo', 'hello'])
        with self.assertRaises(ValueError):
            self.submit('slot', 'k', ['echo', 'hello'])
        task = self.submit('slot', 'k', [sys.executable, '-c', 'print("ok")'])
        with self.assertRaises(ValueError):
            self.runner.cleanup('slot')
        self.runner.run_once()
        (path / 'uncommitted.txt').write_text('retain')
        with self.assertRaises(ValueError):
            self.runner.cleanup('slot')
        self.assertTrue((path / 'uncommitted.txt').exists())
        (path / 'uncommitted.txt').unlink()
        self.runner.cleanup('slot')
        self.assertFalse(path.exists())

    def test_protected_slot_revocation_and_pending_cancel(self):
        authority.protect(self.state)
        with self.assertRaises(PermissionError):
            self.prepare('slot', team='team', role='role')
        authority.grant(self.state, 'slot', 'team', 'role')
        self.prepare('slot', team='team', role='role')
        first = self.submit('slot', 'first', ['/bin/echo', 'ok'], team='team', role='role')
        second = self.submit('slot', 'second', ['/bin/echo', 'cancel'], team='team', role='role')
        self.assertEqual(self.runner.cancel_pending(second['id'])['state'], 'cancelled')
        self.assertEqual(self.runner.cancel_pending(second['id'])['state'], 'cancelled')
        authority.revoke(self.state, 'slot', 'team', 'role')
        with self.assertRaises(PermissionError):
            self.submit('slot', 'denied', ['/bin/echo', 'no'], team='team', role='role')
        self.assertEqual(self.runner.run_once()['denied_tasks'], [first['id']])
        with Runtime(self.state) as rt:
            self.assertEqual(rt.status(first['id'])['state'], 'claimed')
            self.assertEqual(rt.status(second['id'])['state'], 'cancelled')
            event = next(e for e in rt.events('operator') if e['kind'] == 'cancelled')
            self.assertEqual(rt.consume(event['id'], 'operator'), rt.consume(event['id'], 'operator'))
            rt.ack(event['id'], 'operator')
        self.runner.cancel_pending(first['id'])
        self.runner.cleanup('slot')

    def test_cancel_owned_task_through_local_team_cli(self):
        import json
        import time
        path = self.prepare('slot')
        code = ('from pathlib import Path; import time; '
                'Path("started.txt").write_text("one"); time.sleep(5); Path("finished.txt").touch()')
        task = self.submit('slot', 'cancel-active', [sys.executable,'-c',code])
        root = Path(__file__).resolve().parents[1]
        sup = subprocess.Popen([sys.executable,'-m','agentos','--data-dir',str(self.state),'supervise','--once'],
                                cwd=root,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            end = time.monotonic()+8
            while not (path/'started.txt').exists() and time.monotonic()<end:
                time.sleep(.025)
            self.assertTrue((path/'started.txt').exists())
            result=json.loads(subprocess.check_output([sys.executable,'-m','agentos.localteam',
                '--data-dir',str(self.state),'cancel','--worktree-root',str(self.root/'worktrees'),
                '--git',self.git,task['id']],cwd=root,text=True,timeout=10))
            self.assertTrue(result['cancel_requested'])
            sup.communicate(timeout=10)
            self.assertEqual(sup.returncode,0)
            self.assertEqual(self.runner.cancel(task['id'])['state'],'cancelled')
            with Runtime(self.state) as rt:
                self.assertTrue(rt.result(task['id'])['child_exit_confirmed'])
            self.assertEqual((path/'started.txt').read_text(),'one')
            self.assertFalse((path/'finished.txt').exists())
        finally:
            # The synthetic command is finite even on a failed assertion.
            try: sup.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                sup.kill()
                sup.communicate(timeout=10)
        (path/'started.txt').unlink()
        self.runner.cleanup('slot')

    def test_timeout_and_explicit_retry(self):
        path = self.prepare('slot')
        task = self.submit('slot', 'timeout', [sys.executable, '-c', 'import time; time.sleep(2)'], timeout=0.25)
        self.runner.run_once()
        with Runtime(self.state) as rt:
            self.assertEqual(rt.status(task['id'])['state'], 'failed')
            self.assertEqual(rt.result(task['id'])['error'], 'TimeoutExpired')
            with self.assertRaises(ValueError):
                rt.retry(task['id'], False)
            retried = rt.retry(task['id'], True)
            self.assertEqual(retried['generation'], 2)
            self.assertNotEqual(retried['attempt'], task['attempt'])
        self.runner.cancel_pending(task['id'])
        self.runner.cleanup('slot')
        self.assertFalse(path.exists())
