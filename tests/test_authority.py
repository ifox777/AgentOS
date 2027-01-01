import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agentos import authority
from agentos.coordinator import Coordinator
from agentos.runtime import Runtime

ROOT = pathlib.Path(__file__).resolve().parents[1]


class AuthorityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT'))
        self.base = pathlib.Path(self.tmp.name)
        self.state, self.work = self.base/'state', self.base/'work'
        self.work.mkdir()
        self.c = Coordinator(self.state)
        for args in [('user','operator'), ('team','team','operator'), ('role','developer','team')]:
            self.c.identity(*args)
        self.args = ('project', self.work, 'one', ROOT/'examples/routing-catalog.json', ROOT/'examples/routing-request.json', ['/bin/echo','ok'], 30, 'team', 'developer')

    def tearDown(self):
        self.c.close()
        self.tmp.cleanup()

    def test_baseline_labels_are_unprotected(self):
        task = self.c.submit(*self.args)['task']['id']
        authority.check_start(self.state, task)

    def test_protected_grants_binding_revocation_restart_and_duplicate(self):
        authority.protect(self.state)
        with self.assertRaises(PermissionError): self.c.submit(*self.args)
        authority.grant(self.state, 'other', 'team', 'developer')
        with self.assertRaises(PermissionError): self.c.submit(*self.args)
        authority.grant(self.state, 'project', 'team', 'developer')
        authority.grant(self.state, 'project', 'team', 'developer')
        first = self.c.submit(*self.args)
        self.assertEqual(first, self.c.submit(*self.args))
        task = first['task']['id']
        authority.check_start(self.state, task)
        with patch('agentos.authority.principal', return_value=os.getuid()+1):
            with self.assertRaises(PermissionError): authority.check_start(self.state, task)
        self.c.close()
        self.c = Coordinator(self.state)
        authority.check_start(self.state, task)
        authority.revoke(self.state, 'project', 'team', 'developer')
        with self.assertRaises(PermissionError): authority.check_start(self.state, task)
        with self.assertRaises(PermissionError): self.c.submit(*self.args)
        authority.grant(self.state, 'project', 'team', 'developer')
        with self.assertRaises(PermissionError): authority.check_start(self.state, task)
        with self.assertRaises(PermissionError): self.c.submit(*self.args)

    def test_missing_mapping_and_guarded_worker(self):
        authority.protect(self.state)
        authority.grant(self.state, 'project', 'team', 'developer')
        first = self.c.submit(*self.args)['task']
        with Runtime(self.state) as runtime:
            raw = runtime.submit('project', self.work, 'raw', ['/bin/echo','raw'])
            claimed = runtime.claim()
        with self.assertRaises(PermissionError): authority.check_start(self.state, raw['id'])
        raw_attempt = next(x['attempt'] for x in claimed if x['id'] == raw['id'])
        denied = subprocess.run([sys.executable, '-m', 'agentos.authority', '--data-dir', str(self.state), 'start', '--attempt', raw_attempt], cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(denied.returncode, 0)
        with Runtime(self.state) as runtime:
            self.assertEqual(runtime.status(raw['id'])['state'], 'claimed')
        attempt = next(x['attempt'] for x in claimed if x['id'] == first['id'])
        result = subprocess.run([sys.executable, '-m', 'agentos.authority', '--data-dir', str(self.state), 'start', '--attempt', attempt], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        with Runtime(self.state) as runtime:
            self.assertEqual(runtime.status(first['id'])['state'], 'completed')
            self.assertEqual(runtime.result(first['id'])['stdout'], 'ok\n')

    def test_missing_database_fails_closed(self):
        authority.protect(self.state)
        (self.state/'authority.sqlite3').unlink()
        with self.assertRaises(FileNotFoundError): authority.authorize(self.state, 'project', 'team', 'developer')

    def test_revocation_after_pid_receipt_before_grant_blocks_effect(self):
        import time
        authority.protect(self.state)
        authority.grant(self.state, 'project', 'team', 'developer')
        args = list(self.args)
        args[2] = 'revocation-gap'
        args[5] = [sys.executable, '-c', "from pathlib import Path; Path('forbidden-effect').touch()"]
        job = self.c.submit(*args)['task']
        with Runtime(self.state) as runtime:
            runtime.claim()
        marker, release = self.base/'pid-receipt', self.base/'release'
        wrapper = """import pathlib,sys,time
from agentos.runtime import Runtime,worker
original=Runtime.process_started
def pause(self,task,attempt,generation,pid):
    result=original(self,task,attempt,generation,pid)
    pathlib.Path(sys.argv[3]).touch()
    deadline=time.monotonic()+10
    while not pathlib.Path(sys.argv[4]).exists() and time.monotonic()<deadline: time.sleep(.025)
    return result
Runtime.process_started=pause
worker(sys.argv[1],sys.argv[2])
"""
        proc = subprocess.Popen([sys.executable,'-c',wrapper,str(self.state),job['attempt'],str(marker),str(release)],
                                cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            end = time.monotonic()+10
            while not marker.exists() and time.monotonic()<end: time.sleep(.025)
            self.assertTrue(marker.exists())
            self.assertFalse((self.work/'forbidden-effect').exists())
            authority.revoke(self.state,'project','team','developer')
            release.touch()
            proc.communicate(timeout=10)
            self.assertEqual(proc.returncode,0)
            with Runtime(self.state) as runtime:
                status = runtime.status(job['id'])
                self.assertEqual(status['state'],'failed')
                self.assertEqual(status['launch_gate'],2)
                self.assertFalse(any(e['kind']=='launch_authorized' for e in runtime.events('test')))
            self.assertFalse((self.work/'forbidden-effect').exists())
        finally:
            release.touch()
            if proc.poll() is None: proc.kill(); proc.communicate(timeout=10)

if __name__ == '__main__': unittest.main()
