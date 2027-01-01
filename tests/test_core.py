import os, pathlib, subprocess, sys, tempfile, unittest
from agentos.store import Store
from agentos.adapters import ProcessRequest, run, codex

class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')); self.addCleanup(self.tmp.cleanup)
        self.store=Store(pathlib.Path(self.tmp.name)/'db'); self.addCleanup(self.store.close); self.store.project('demo',self.tmp.name)
    def test_lifecycle_and_fencing(self):
        s=self.store; r=s.dispatch('demo','abc','task','key'); self.assertEqual(r,s.dispatch('demo','abc','task','key'))
        with self.assertRaises(ValueError): s.dispatch('demo','other','task','key')
        s.transition(r['id'],r['current_attempt'],'checkpoint','step'); s.transition(r['id'],r['current_attempt'],'stop')
        a=s.retry(r['id'])
        with self.assertRaises(ValueError): s.transition(r['id'],r['current_attempt'],'complete','old')
        s.transition(r['id'],a,'complete','ok'); self.assertEqual(len(s.events()),5)
        eid=s.events()[0]['id']; s.ack(eid); s.reconcile(); self.assertEqual(len(s.events()),4)
    def test_approval_and_immutable_assignment(self):
        s=self.store; r=s.dispatch('demo','abc','task','key'); s.transition(r['id'],r['current_attempt'],'approval')
        with self.assertRaises(ValueError): s.retry(r['id'])
        with self.assertRaises(Exception): s.db.execute('UPDATE runs SET assignment=? WHERE id=?',('new',r['id']))
    def test_adapter(self):
        result=run(ProcessRequest((sys.executable,'-c','print(42)'),self.tmp.name,{'PATH':os.defpath}))
        self.assertEqual((result.returncode,result.stdout.strip()),(0,'42'))
        with self.assertRaises(ValueError): codex('/bin/true',(),self.tmp.name,{},trusted=False)
        with self.assertRaises(ValueError): codex('/bin/true',(),self.tmp.name,{},trusted=True,hooks=True)
if __name__=='__main__': unittest.main()

class RegressionTest(unittest.TestCase):
    def test_fail_closed_and_dedup(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            p=pathlib.Path(tmp); s=Store(p/'db'); s.project('p',p/'ws')
            with self.assertRaises(ValueError): s.project('nested',p/'ws'/'child')
            r=s.dispatch('p','r','a','key'); aid=r['current_attempt']
            s.transition(r['id'],aid,'checkpoint','same'); s.transition(r['id'],aid,'checkpoint','same')
            self.assertEqual(sum(e['kind']=='checkpoint' for e in s.events()),1)
            s.transition(r['id'],aid,'approval')
            with self.assertRaises(ValueError): s.retry(r['id'])
            with self.assertRaises(ValueError): s.transition(r['id'],aid,'complete','bad')
            self.assertEqual((p/'db').stat().st_mode & 0o777,0o600)
            s.db.execute('PRAGMA user_version=999'); s.db.close()
            with self.assertRaises(ValueError): Store(p/'db')

class MigrationAndTimeoutTest(unittest.TestCase):
    def test_migration_preflight(self):
        import sqlite3
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            db=pathlib.Path(tmp)/'db'; s=Store(db); s.project('p',pathlib.Path(tmp)/'workspace'); s.db.execute('PRAGMA user_version=1'); s.db.close()
            s=Store(db); self.assertEqual(s.db.execute('PRAGMA user_version').fetchone()[0],2); self.assertEqual(s.db.execute('SELECT id FROM projects').fetchone()[0],'p'); s.db.close()
            c=sqlite3.connect(db); c.execute('DROP TABLE events'); c.execute('CREATE TABLE events(wrong TEXT)'); c.execute('PRAGMA user_version=1'); c.commit(); c.close()
            with self.assertRaises(ValueError): Store(db)
            c=sqlite3.connect(db); self.assertEqual(c.execute('PRAGMA user_version').fetchone()[0],1); self.assertEqual(c.execute('SELECT id FROM projects').fetchone()[0],'p'); c.close()
    def test_timeout_and_output_limit(self):
        with tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT')) as tmp:
            result=run(ProcessRequest((sys.executable,'-c','print("x"*2000000)'),tmp,{'PATH':os.defpath}))
            self.assertEqual(len(result.stdout),1048576)
            with self.assertRaises(subprocess.TimeoutExpired):
                run(ProcessRequest((sys.executable,'-c','import time; time.sleep(10)'),tmp,{'PATH':os.defpath},0.1))
