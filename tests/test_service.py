import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from agentos.runtime import Runtime, supervise
from agentos import service


class ServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get('PAOS_OUTPUT'))
        self.base = Path(self.tmp.name)
        self.root = self.base / 'data'
        self.work = self.base / 'work'
        self.work.mkdir()
        self.log = self.base / 'calls'
        self.adapter = self.base / 'adapter.py'
        self.adapter.write_text('import sys\nwith open(sys.argv[1], "a") as f: f.write("|".join(sys.argv[2:])+"\\n")\n')

    def tearDown(self):
        service.notify(self.root, b's')
        for _ in range(100):
            if not service.status(self.root)['running']:
                break
            time.sleep(.02)
        self.tmp.cleanup()

    def cli(self, *args):
        p = subprocess.run([sys.executable, '-m', 'agentos', '--data-dir', str(self.root), *args], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def wait(self, pred):
        for _ in range(150):
            if pred(): return
            time.sleep(.02)
        self.fail('condition not reached')

    def submit(self, key):
        with Runtime(self.root) as rt:
            task = rt.submit('p', self.work, key, ['/usr/bin/true'])
        supervise(self.root)
        return task['id']

    def test_delivery_restart_and_replay(self):
        self.cli('service-configure', '--session', 'session-1', '--approve-local-binding', '--', sys.executable, str(self.adapter), str(self.log), '{session}', '{event}', '{task}')
        first = self.submit('first')  # catch up after offline commit
        self.cli('service-start')
        self.wait(lambda: self.log.exists() and len(self.log.read_text().splitlines()) == 1)
        self.wait(lambda: self.cli('service-status')['running'])
        second = self.submit('second')  # post-commit wake
        self.wait(lambda: len(self.log.read_text().splitlines()) == 2)
        rows = self.log.read_text().splitlines()
        self.assertTrue(rows[0].endswith(first)); self.assertTrue(rows[1].endswith(second))
        self.cli('service-resume')
        self.cli('service-stop')
        self.wait(lambda: not self.cli('service-status')['running'])
        self.cli('service-start')
        self.wait(lambda: self.cli('service-status')['running'])
        with Runtime(self.root) as rt:
            delivered = rt.db.execute("SELECT event FROM service_delivery WHERE state='success' ORDER BY rowid").fetchall()
            self.assertEqual(len(delivered), 2)
            rt.db.execute('UPDATE receipts SET acked=0 WHERE event=? AND consumer=?', (delivered[0][0], service.CONSUMER))
        self.cli('service-resume')
        def repaired():
            with Runtime(self.root) as rt:
                return rt.db.execute('SELECT acked FROM receipts WHERE event=? AND consumer=?', (delivered[0][0], service.CONSUMER)).fetchone()[0] == 1
        self.wait(repaired)
        self.assertEqual(len(self.log.read_text().splitlines()), 2)
        self.assertGreater(self.cli('service-status')['checkpoint'], 0)

    def test_team_inbox_event_wake_pending_receipt_and_replay(self):
        from agentos.localcontrol import LocalControl, WorkRef
        package = str(Path(__file__).resolve().parents[1])
        ready = self.base / "ready"
        self.adapter.write_text("""import json, sqlite3, sys
from pathlib import Path
package, root, log, ready, session, seq, receipt = sys.argv[1:]
sys.path.insert(0,package)
from agentos.localcontrol import LocalControl
with sqlite3.connect(log) as db:
    db.execute("CREATE TABLE IF NOT EXISTS received(receipt TEXT PRIMARY KEY, seq INTEGER)")
    db.execute("INSERT OR IGNORE INTO received VALUES(?,?)",(receipt,int(seq)))
if not Path(ready).exists():
    sys.exit(1)
with LocalControl(root) as c:
    c.ack(session,int(seq),receipt)
""")
        with LocalControl(self.root) as c:
            leader=c.open_session("p","team","lead","manager","example",trusted=True)
            worker=c.open_session("p","team","worker","worker","example",manager=leader["id"],trusted=True)
            lead=leader["id"]
            msg=c.send_message(lead,"reply","Done",sender=worker["id"])
        self.cli("service-configure","--session",lead,"--team-inbox","--approve-local-binding","--",
                 sys.executable,'-B',str(self.adapter),package,str(self.root),str(self.log),str(ready),
                 "{session}","{seq}","{receipt}")
        self.cli("service-start")
        def receipt():
            with LocalControl(self.root) as c:
                row=c.db.execute("SELECT * FROM lc_receipts WHERE event=?",(msg["seq"],)).fetchone()
                return dict(row) if row else None
        self.wait(lambda: self.log.exists() and receipt() is not None)
        first=receipt()
        self.assertEqual(first["acked"],0)
        with self.assertRaises(ValueError):
            service.configure(self.root,lead,["/usr/bin/true"],True)
        self.cli("service-stop")
        self.wait(lambda: not self.cli("service-status")["running"])
        ready.touch()
        self.cli("service-start")
        self.wait(lambda: receipt()["acked"]==1)
        self.assertEqual(first["receipt"],receipt()["receipt"])
        with LocalControl(self.root) as c:
            self.assertEqual(c.pending_messages(lead),[])
            second=c.send_message(lead,"next","Next",sender=worker["id"])
            other=c.send_message(worker["id"],"unaddressed","Keep separate",sender=lead)
        with Runtime(self.root) as rt:
            work=WorkRef.from_status(rt.submit("p",self.work,"participant-task",["/usr/bin/true"]))
        with LocalControl(self.root) as c:
            c.bind_task(worker["id"],"assigned",work)
        supervise(self.root)
        with LocalControl(self.root) as c:
            result=c.record_result(worker["id"],"accepted",work)
            c.record_result(worker["id"],"accepted",work)
            forwarded=next(e for e in c.events(lead) if e["kind"]=="participant_result")
            self.assertEqual(forwarded["payload"]["source_event"],result["seq"])
        def delivered():
            with LocalControl(self.root) as c:
                return not c.pending_messages(lead)
        self.wait(delivered)
        self.cli("service-resume")
        self.cli("service-stop")
        self.wait(lambda: not self.cli("service-status")["running"])
        import sqlite3
        with sqlite3.connect(self.log) as db:
            rows=db.execute("SELECT seq FROM received ORDER BY seq").fetchall()
        self.assertEqual(rows,[(msg["seq"],),(second["seq"],),(forwarded["seq"],)])
        with LocalControl(self.root) as c:
            self.assertEqual(c.pending_messages(worker["id"]),[other])

    def test_denial_and_unknown(self):
        self.submit('first')
        with Runtime(self.root) as rt:
            service.process(rt)
        self.assertEqual(self.cli('service-status')['deliveries'][0]['state'], 'denied')
        self.cli('service-configure', '--session', 's', '--approve-local-binding', '--', '/usr/bin/false')
        with Runtime(self.root) as rt: service.process(rt)
        delivery = self.cli('service-status')['deliveries'][0]
        self.assertEqual(delivery['state'], 'unknown')
        with Runtime(self.root) as rt:
            rt.reconcile()
            self.assertEqual(rt.db.execute('SELECT acked FROM receipts WHERE event=? AND consumer=?', (delivery['event'],service.CONSUMER)).fetchone()[0], 0)
            service.process(rt)
        self.cli('service-resolve', delivery['event'], '--outcome', 'succeeded')
        with Runtime(self.root) as rt:
            self.assertEqual(rt.db.execute('SELECT acked FROM receipts WHERE event=? AND consumer=?', (delivery['event'],service.CONSUMER)).fetchone()[0], 1)

    def test_protected_route_delivery_restart_and_revocation(self):
        import agentos
        package_root = Path(agentos.__file__).resolve().parents[1]
        repo = Path(__file__).resolve().parents[1]
        self.adapter.write_text("""import json,subprocess,sys
package,root,log,session,event,task,receipt,generation=sys.argv[1:]
cmd=[sys.executable,'-m','agentos','--data-dir',root]
status=json.loads(subprocess.check_output([*cmd,'task-status',task],cwd=package,text=True))
assert status['generation']==int(generation)
result=json.loads(subprocess.check_output([*cmd,'task-result',task],cwd=package,text=True))
assert result['generation']==int(generation)
with open(log,'a') as f: f.write(json.dumps({'session':session,'event':event,'task':task,'receipt':receipt,'stdout':result['stdout']})+'\\n')
""")
        self.cli('init')
        self.cli('user-add', 'operator')
        self.cli('team-add', 'team', '--owner', 'operator')
        self.cli('role-add', 'developer', '--team', 'team')
        self.cli('authority-protect')
        grant = ('--project','p','--team','team','--role','developer')
        self.cli('authority-grant', *grant)
        self.cli('service-configure','--session','approved-demo','--approve-local-binding','--',
                 sys.executable,str(self.adapter),str(package_root),str(self.root),str(self.log),
                 '{session}','{event}','{task}','{receipt}','{generation}')
        self.cli('service-start')
        self.wait(lambda: self.cli('service-status')['running'])
        def route(key, *argv):
            return self.cli('route-submit','p','--workspace',str(self.work),'--key',key,
                            '--catalog',str(repo/'examples/routing-catalog.json'),
                            '--request',str(repo/'examples/routing-request.json'),
                            '--team','team','--role','developer','--',*argv)['task']
        first = route('first','/bin/echo','protected-result')
        self.cli('supervise','--once')
        self.wait(lambda: self.log.exists() and len(self.log.read_text().splitlines()) == 1)
        self.wait(lambda: any(d['state']=='success' for d in self.cli('service-status')['deliveries']))
        call = json.loads(self.log.read_text())
        self.assertEqual(call['task'],first['id'])
        self.assertEqual(call['stdout'],'protected-result\n')
        self.assertEqual(call['session'],'approved-demo')
        with Runtime(self.root) as rt:
            receipt = rt.db.execute('SELECT receipt,acked FROM receipts WHERE event=? AND consumer=?',(call['event'],service.CONSUMER)).fetchone()
            self.assertEqual((receipt['receipt'],receipt['acked']),(call['receipt'],1))
        self.cli('service-stop')
        self.wait(lambda: not self.cli('service-status')['running'])
        # Simulate the result->ACK gap with a persisted success, then restart.
        with Runtime(self.root) as rt:
            rt.db.execute('UPDATE receipts SET acked=0 WHERE event=? AND consumer=?',(call['event'],service.CONSUMER))
        second = route('offline','/bin/echo','undelivered-result')
        self.cli('supervise','--once')
        pending = route('queued',sys.executable,'-c',"from pathlib import Path; Path('forbidden-effect').touch()")
        self.cli('authority-revoke',*grant)
        self.cli('service-start')
        self.wait(lambda: any(d['state']=='denied' for d in self.cli('service-status')['deliveries']))
        self.wait(lambda: len(self.log.read_text().splitlines()) == 1)
        with Runtime(self.root) as rt:
            repaired = rt.db.execute('SELECT receipt,acked FROM receipts WHERE event=? AND consumer=?',(call['event'],service.CONSUMER)).fetchone()
            self.assertEqual((repaired['receipt'],repaired['acked']),(call['receipt'],1))
            self.assertEqual(rt.status(second['id'])['state'],'completed')
            event = rt.db.execute("SELECT id FROM events WHERE task=? AND kind='completed'",(second['id'],)).fetchone()[0]
            denied = rt.db.execute('SELECT state FROM service_delivery WHERE event=?',(event,)).fetchone()[0]
            self.assertEqual(denied,'denied')
        result = self.cli('supervise','--once')
        self.assertIn(pending['id'],result['denied_tasks'])
        self.assertEqual(self.cli('task-status',pending['id'])['blocked_reason'],'local_approval_required')
        self.assertFalse((self.work/'forbidden-effect').exists())
        raw = subprocess.run([sys.executable,'-m','agentos','--data-dir',str(self.root),'submit','p','--workspace',str(self.work),'--key','raw','--','/bin/true'],capture_output=True,text=True)
        self.assertNotEqual(raw.returncode,0)
        revoked = subprocess.run([sys.executable,'-m','agentos','--data-dir',str(self.root),'route-submit','p','--workspace',str(self.work),'--key','new','--catalog',str(repo/'examples/routing-catalog.json'),'--request',str(repo/'examples/routing-request.json'),'--team','team','--role','developer','--','/bin/true'],capture_output=True,text=True)
        self.assertNotEqual(revoked.returncode,0)
        self.assertEqual(len(self.log.read_text().splitlines()),1)

if __name__ == '__main__': unittest.main()
