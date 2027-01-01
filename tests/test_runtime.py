"""Real subprocess and crash-boundary tests for the local runtime."""
import json
import os
import pathlib
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("PAOS_OUTPUT"))
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.data = self.base / "state"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        self.procs = []
        self.addCleanup(self.cleanup_processes)

    def cleanup_processes(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=10)

    def command(self, *args):
        return [sys.executable, "-m", "agentos", "--data-dir", str(self.data), *args]

    def call(self, *args):
        p = subprocess.run(self.command(*args), cwd=ROOT, env=self.env,
                           capture_output=True, text=True, timeout=15)
        self.assertEqual(p.returncode, 0, (args, p.stderr))
        return json.loads(p.stdout)

    def start(self, *args):
        p = subprocess.Popen(self.command(*args), cwd=ROOT, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        return p

    def wait_for(self, pred, message):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            value = pred()
            if value:
                return value
            time.sleep(.025)
        self.fail(message)

    def submit(self, code, key="job"):
        return self.call("submit", "demo", "--workspace", str(self.workspace),
                         "--key", key, "--", sys.executable, "-c", code)

    def status(self, task):
        return self.call("task-status", task)

    def run_effect(self):
        return ("from pathlib import Path; import time; "
                "p=Path('effects'); p.write_text(p.read_text()+'1' if p.exists() else '1')\n"
                "while not Path('go').exists(): time.sleep(.025)\nprint('done')")

    def test_submit_execute_and_consume_idempotently(self):
        code = "from pathlib import Path; p=Path('effects'); p.write_text(p.read_text()+'1' if p.exists() else '1'); print('result')"
        job = self.submit(code)
        self.assertEqual(job["id"], self.submit(code)["id"])
        a, b = self.start("supervise", "--once"), self.start("supervise", "--once")
        self.assertEqual(a.communicate(timeout=15)[0] != "", True)
        self.assertEqual(b.communicate(timeout=15)[0] != "", True)
        self.assertEqual((a.returncode, b.returncode), (0, 0))
        result = self.call("task-result", job["id"])
        self.assertEqual(result["stdout"].strip(), "result")
        self.assertEqual(self.status(job["id"])["state"], "completed")
        self.assertEqual((self.workspace/'effects').read_text(), '1')
        events = self.call("runtime-events", "--consumer", "director")
        completed = [e for e in events if e["kind"] == "completed"]
        self.assertEqual(len(completed), 1)
        eid = completed[0]["id"]
        receipt = self.call("runtime-consume", eid, "--consumer", "director")
        self.assertEqual(receipt, self.call("runtime-consume", eid, "--consumer", "director"))
        self.call("runtime-reconcile")
        self.assertNotIn(eid, [e["id"] for e in self.call("runtime-events", "--consumer", "director")])
        self.assertIn(eid, [e["id"] for e in self.call("runtime-events", "--consumer", "qa")])

    def cancel(self, job):
        return self.call("runtime-cancel", job["id"], "--attempt", job["attempt"],
                         "--generation", str(job["generation"]))

    def test_cancel_before_start_is_terminal_without_fabricated_result(self):
        job = self.submit("from pathlib import Path; Path('effect').touch()")
        first = self.cancel(job)
        self.assertEqual(first["state"], "cancelled")
        self.assertEqual(first, self.cancel(job))
        self.assertEqual(self.call("supervise", "--once")["workers_launched"], 0)
        self.assertFalse((self.workspace/"effect").exists())
        self.assertIsNone(self.status(job["id"])["result_hash"])
        events = self.call("runtime-events", "--consumer", "director")
        self.assertEqual(sum(e["kind"] == "cancelled" for e in events), 1)
        result = subprocess.run(self.command("task-result",job["id"]),cwd=ROOT,
                                env=self.env,capture_output=True,text=True)
        self.assertNotEqual(result.returncode,0)

    def test_active_cancel_waits_owned_child_and_delivers_once_after_reopen(self):
        from agentos.runtime import Runtime
        from agentos import service
        code = ("from pathlib import Path; import time; "
                "Path('begun').write_text('one'); time.sleep(6); Path('finished').touch()")
        job = self.submit(code)
        adapter = self.base/"adapter.py"
        log = self.base/"handoffs"
        adapter.write_text("import sys\nwith open(sys.argv[1],'a') as f:f.write(sys.argv[2]+'\\n')\n")
        service.configure(self.data,"demo",[sys.executable,str(adapter),str(log),"{event}"],True)
        supervisor = self.start("supervise","--once")
        self.wait_for(lambda:(self.workspace/"begun").exists(),"synthetic subprocess did not run")
        request = self.cancel(job)
        self.assertIn(request["state"],("running","cancelled"))
        self.assertTrue(request["cancel_requested"])
        self.assertTrue(self.cancel(job)["cancel_requested"])
        supervisor.communicate(timeout=10)
        self.assertEqual(supervisor.returncode,0)
        state=self.status(job["id"])
        self.assertEqual(state["state"],"cancelled")
        result=self.call("task-result",job["id"])
        self.assertTrue(result["child_spawned"])
        self.assertTrue(result["child_exit_confirmed"])
        self.assertTrue(result["grant_sent"])
        self.assertEqual(result["returncode"],-signal.SIGKILL)
        self.assertEqual((self.workspace/"begun").read_text(),"one")
        self.assertFalse((self.workspace/"finished").exists())
        self.assertEqual(self.cancel(job)["result_hash"],state["result_hash"])
        self.call("runtime-reconcile")
        self.assertEqual(self.call("supervise","--once")["workers_launched"],0)
        with Runtime(self.data) as runtime:
            events=[e for e in runtime.events("director") if e["task"]==job["id"]]
            self.assertEqual(sum(e["kind"]=="cancel_requested" for e in events),1)
            terminal=[e for e in events if e["kind"]=="cancelled"]
            self.assertEqual(len(terminal),1)
            event=terminal[0]["id"]
            self.assertEqual(runtime.result(job["id"]),result)
            service.process(runtime)
            self.assertEqual(log.read_text().splitlines(),[event])
            receipt=runtime.db.execute("SELECT receipt,acked FROM receipts WHERE event=? AND consumer=?",
                                       (event,service.CONSUMER)).fetchone()
            self.assertEqual(receipt["acked"],1)
            # Success was durable; a missing ACK must be repaired without replay.
            runtime.db.execute("UPDATE receipts SET acked=0 WHERE event=? AND consumer=?",
                               (event,service.CONSUMER))
        with Runtime(self.data) as runtime:
            runtime.reconcile()
            service.process(runtime)
            replay=runtime.db.execute("SELECT receipt,acked FROM receipts WHERE event=? AND consumer=?",
                                      (event,service.CONSUMER)).fetchone()
            self.assertEqual((replay["receipt"],replay["acked"]),(receipt["receipt"],1))
            self.assertEqual(log.read_text().splitlines(),[event])

    def test_cancel_after_begin_before_spawn_leaves_no_child(self):
        from agentos.runtime import Runtime,worker
        from unittest.mock import patch
        job=self.submit("from pathlib import Path; Path('not-allowed').touch()")
        with Runtime(self.data) as runtime:
            runtime.claim()
        original=Runtime.begin
        def begin_then_cancel(runtime,attempt,**kwargs):
            row=original(runtime,attempt,**kwargs)
            if row:
                runtime.request_cancel(row["id"],attempt,row["generation"])
            return row
        with patch.object(Runtime,"begin",begin_then_cancel):
            worker(self.data,job["attempt"])
        result=self.call("task-result",job["id"])
        self.assertEqual(result["state"],"cancelled")
        self.assertFalse(result["child_spawned"])
        self.assertFalse(result["child_exit_confirmed"])
        self.assertFalse(result["grant_sent"])
        self.assertIsNone(result["returncode"])
        self.assertFalse((self.workspace/"not-allowed").exists())

    def test_cancel_waiting_wrapper_never_grants_execution(self):
        from agentos.runtime import Runtime,worker
        from unittest.mock import patch
        job=self.submit("from pathlib import Path; Path('not-allowed').touch()")
        with Runtime(self.data) as runtime:
            runtime.claim()
        original=Runtime.process_started
        def receipt_then_cancel(runtime,task,attempt,generation,pid):
            result=original(runtime,task,attempt,generation,pid)
            runtime.request_cancel(task,attempt,generation)
            return result
        with patch.object(Runtime,"process_started",receipt_then_cancel):
            worker(self.data,job["attempt"])
        result=self.call("task-result",job["id"])
        self.assertEqual(result["state"],"cancelled")
        self.assertTrue(result["child_spawned"])
        self.assertTrue(result["child_exit_confirmed"])
        self.assertFalse(result["grant_sent"])
        self.assertFalse((self.workspace/"not-allowed").exists())
        self.assertFalse(any(e["kind"]=="launch_authorized" for e in self.call("runtime-events","--consumer","director")))

    def test_cancel_racing_durable_natural_result_never_overwrites_it(self):
        from agentos.runtime import Runtime,worker
        from unittest.mock import patch
        job=self.submit("print('completed naturally')")
        with Runtime(self.data) as runtime:
            runtime.claim()
        # Real finite subprocess completes and writes its artifact. Delay only finalization.
        with patch.object(Runtime,"finalize"):
            worker(self.data,job["attempt"])
        with Runtime(self.data) as runtime:
            payload,digest=runtime.read_result(job["attempt"])
            self.assertEqual(payload["state"],"completed")
            self.assertEqual(runtime.status(job["id"])["state"],"running")
            self.assertEqual(runtime.request_cancel(job["id"],job["attempt"],job["generation"])["state"],"running")
        with Runtime(self.data) as runtime:
            runtime.reconcile()
            state=runtime.status(job["id"])
            self.assertEqual((state["state"],state["result_hash"]),("completed",digest))
            self.assertEqual(runtime.result(job["id"]),payload)
            current=runtime.request_cancel(job["id"],job["attempt"],job["generation"])
            self.assertEqual(current,state)
            self.assertEqual(sum(e["kind"]=="completed" for e in runtime.events("director")),1)
            self.assertEqual(sum(e["kind"]=="cancelled" for e in runtime.events("director")),0)

    def test_lost_worker_with_cancel_intent_is_not_claimed_cancelled(self):
        from agentos.runtime import Runtime
        job=self.submit("print('never launched')")
        with Runtime(self.data) as runtime:
            runtime.claim()
            self.assertIsNotNone(runtime.begin(job["attempt"],gated=True))
            self.assertEqual(runtime.request_cancel(job["id"],job["attempt"],job["generation"])["state"],"running")
        # No worker lock or persisted exit evidence. Reopening must not invent a result.
        with Runtime(self.data) as runtime:
            runtime.reconcile()
            state=runtime.status(job["id"])
            self.assertEqual(state["state"],"uncertain")
            self.assertTrue(state["cancel_requested"])
            self.assertEqual(runtime.request_cancel(job["id"],job["attempt"],job["generation"]),state)
            self.assertFalse(any(e["kind"]=="cancelled" for e in runtime.events("director")))
        self.assertEqual(self.call("supervise","--once")["workers_launched"],0)

    def test_supervisor_death_does_not_repeat_worker(self):
        job = self.submit(self.run_effect())
        supervisor = self.start("supervise", "--once")
        self.wait_for(lambda: (self.workspace/"effects").exists(), "no actual effect")
        self.wait_for(lambda: self.status(job["id"]).get("process_pid"), "no process receipt")
        supervisor.kill()
        supervisor.communicate(timeout=10)
        self.call("supervise", "--once")
        (self.workspace/"go").touch()
        self.wait_for(lambda: self.status(job["id"])["state"] == "completed", "lost worker")
        self.assertEqual((self.workspace/"effects").read_text(), "1")
        self.assertEqual(self.call("task-result", job["id"])["stdout"].strip(), "done")

    def test_artifact_commit_gap_recovers_without_reexecution(self):
        job = self.submit(self.run_effect())
        supervisor = self.start("supervise", "--once")
        self.wait_for(lambda: (self.workspace/"effects").exists(), "no effect")
        state = self.wait_for(lambda: self.status(job["id"]) if self.status(job["id"]).get("process_pid") else None, "no process receipt")
        # Prevent DB finalization while allowing actual subprocess to finish and write its durable artifact.
        con = sqlite3.connect(self.data/"runtime.sqlite3", timeout=2, isolation_level=None)
        try:
            con.execute("BEGIN IMMEDIATE")
            (self.workspace/"go").touch()
            self.wait_for(lambda: list((self.data/"results").glob("*.json")), "no durable result")
            os.kill(state["worker_pid"], signal.SIGKILL)
            supervisor.kill()
            supervisor.communicate(timeout=10)
        finally:
            con.rollback()
            con.close()
        self.call("runtime-reconcile")
        self.assertEqual(self.status(job["id"])["state"], "completed")
        self.assertEqual(self.call("task-result", job["id"])["stdout"].strip(), "done")
        self.call("supervise", "--once")
        self.assertEqual((self.workspace/"effects").read_text(), "1")
        self.assertEqual(sum(e["kind"] == "completed" for e in self.call("runtime-events", "--consumer", "director")), 1)

    def test_worker_death_before_artifact_is_uncertain_not_retried(self):
        job = self.submit(self.run_effect())
        supervisor = self.start("supervise", "--once")
        self.wait_for(lambda: (self.workspace/"effects").exists(), "no effect")
        state = self.wait_for(lambda: self.status(job["id"]) if self.status(job["id"]).get("process_pid") else None, "no process receipt")
        os.kill(state["worker_pid"], signal.SIGKILL)
        # Its already-running external command may survive the worker. End only our test process group.
        try:
            os.killpg(state["process_pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
        supervisor.communicate(timeout=10)
        self.call("runtime-reconcile")
        self.assertEqual(self.status(job["id"])["state"], "uncertain")
        self.call("supervise", "--once")
        self.assertEqual((self.workspace/"effects").read_text(), "1")

    def test_explicit_retry_and_generation_fence(self):
        from agentos.runtime import Runtime
        code = ("from pathlib import Path; p=Path('effects'); "
                "p.write_text(p.read_text()+'1' if p.exists() else '1'); raise SystemExit(3)")
        job = self.submit(code)
        self.call("supervise", "--once")
        self.assertEqual(self.status(job["id"])["state"], "failed")
        rejected = subprocess.run(self.command("runtime-retry", job["id"]), cwd=ROOT, env=self.env,
                                  capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        new = self.call("runtime-retry", job["id"], "--accept-possible-duplicate-effects")
        self.assertEqual(new["generation"], 2)
        with Runtime(self.data) as runtime:
            with self.assertRaises(ValueError):
                runtime.finalize(job["id"], job["attempt"], 1)
            with self.assertRaises(ValueError):
                runtime.process_started(job["id"], job["attempt"], 1, os.getpid())
        self.call("_runtime-worker", job["attempt"])
        self.assertEqual(self.status(job["id"])["state"], "queued")
        self.call("supervise", "--once")
        self.assertEqual((self.workspace/"effects").read_text(), "11")
        self.assertEqual(self.status(job["id"])["generation"], 2)

    def test_rejects_conflict_and_ack_without_receipt_and_drops_environment(self):
        self.env["SYNTHETIC_RUNTIME_SECRET"] = "not_for_child"
        job = self.submit("import os; print('SYNTHETIC_RUNTIME_SECRET' in os.environ)")
        for args in (
            ("submit", "demo", "--workspace", str(self.workspace), "--key", "job", "--", sys.executable, "-c", "print(2)"),
            ("submit", "other", "--workspace", str(self.workspace), "--key", "job", "--", sys.executable, "-c", "print(2)"),
            ("submit", "demo", "--workspace", str(self.workspace), "--key", "other", "--", "python3", "-c", "print(2)"),
        ):
            p = subprocess.run(self.command(*args), cwd=ROOT, env=self.env, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
        event = self.call("runtime-events", "--consumer", "director")[0]["id"]
        p = subprocess.run(self.command("runtime-ack", event, "--consumer", "director"), cwd=ROOT,
                           env=self.env, capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.call("supervise", "--once")
        self.assertEqual(self.call("task-result", job["id"])["stdout"].strip(), "False")
        self.call("runtime-consume", event, "--consumer", "director")
        self.call("runtime-ack", event, "--consumer", "director")
        self.assertNotIn(event, [e["id"] for e in self.call("runtime-events", "--consumer", "director")])

    def test_result_detects_artifact_tampering(self):
        job = self.submit("print('ok')")
        self.call("supervise", "--once")
        artifact = self.data/"results"/(job["attempt"]+".json")
        artifact.write_text(artifact.read_text().replace("ok", "tampered"))
        p = subprocess.run(self.command("task-result", job["id"]), cwd=ROOT, env=self.env,
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(p.stdout, "")

    def test_worker_crash_before_launch_receipt_cannot_execute(self):
        job = self.submit(self.run_effect())
        from agentos.runtime import Runtime
        with Runtime(self.data) as runtime:
            runtime.claim()
        marker = self.workspace/"spawned"
        wrapper = """import pathlib,sys,time
from agentos.runtime import Runtime,worker
def pause(self,task,attempt,generation,pid):
    pathlib.Path(sys.argv[3]).write_text(str(pid))
    time.sleep(20)
Runtime.process_started=pause
worker(sys.argv[1],sys.argv[2])
"""
        proc = subprocess.Popen([sys.executable, "-c", wrapper, str(self.data), job["attempt"], str(marker)],
                                cwd=ROOT, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        child = None
        try:
            self.wait_for(marker.exists, "worker did not spawn")
            child = int(marker.read_text())
            time.sleep(.2)
            self.assertFalse((self.workspace/"effects").exists(), "external effect before durable receipt")
            proc.kill()
            proc.communicate(timeout=10)
            self.call("runtime-reconcile")
            self.assertEqual(self.status(job["id"])["state"], "uncertain")
            self.assertIsNone(self.status(job["id"])["process_pid"])
            self.call("runtime-retry", job["id"], "--accept-possible-duplicate-effects")
            (self.workspace/"go").touch()
            self.call("supervise", "--once")
            self.assertEqual((self.workspace/"effects").read_text(), "1")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)
            if child is not None:
                try:
                    os.killpg(child, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_worker_crash_after_launch_receipt_before_grant_cannot_execute(self):
        job = self.submit(self.run_effect())
        from agentos.runtime import Runtime
        with Runtime(self.data) as runtime:
            runtime.claim()
        marker = self.workspace/"spawned"
        wrapper = """import pathlib,sys,time
from agentos.runtime import Runtime,worker
original=Runtime.process_started
def pause(self,task,attempt,generation,pid):
    result=original(self,task,attempt,generation,pid)
    pathlib.Path(sys.argv[3]).write_text(str(pid))
    time.sleep(20)
    return result
Runtime.process_started=pause
worker(sys.argv[1],sys.argv[2])
"""
        proc = subprocess.Popen([sys.executable, "-c", wrapper, str(self.data), job["attempt"], str(marker)],
                                cwd=ROOT, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        child = None
        try:
            self.wait_for(marker.exists, "worker did not persist spawn")
            child = int(marker.read_text())
            self.assertEqual(self.status(job["id"])["process_pid"], child)
            time.sleep(.2)
            self.assertFalse((self.workspace/"effects").exists(), "external effect before gate release")
            proc.kill()
            proc.communicate(timeout=10)
            self.call("runtime-reconcile")
            self.assertEqual(self.status(job["id"])["state"], "uncertain")
            def terminated():
                try:
                    os.killpg(child, 0)
                except ProcessLookupError:
                    return True
                if sys.platform.startswith("linux"):
                    # Container PID 1 may never reap an orphan. A zombie has
                    # exited; killpg(0) reports its group, not runnable work.
                    try:
                        tail = (pathlib.Path("/proc")/str(child)/"stat").read_text().rsplit(")", 1)[1]
                    except FileNotFoundError:
                        return True
                    return tail.split()[0] == "Z"
                return False
            self.wait_for(terminated, "closed grant pipe did not terminate wrapper")
            self.assertFalse((self.workspace/"effects").exists())
            events = self.call("runtime-events", "--consumer", "test")
            self.assertFalse(any(e["kind"] == "launch_authorized" for e in events))
            self.call("runtime-retry", job["id"], "--accept-possible-duplicate-effects")
            (self.workspace/"go").touch()
            self.call("supervise", "--once")
            self.assertEqual((self.workspace/"effects").read_text(), "1")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)
            if child is not None:
                try:
                    os.killpg(child, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_rejects_state_database_and_child_directory_symlinks(self):
        from agentos.runtime import Runtime
        self.data.mkdir(mode=0o700)
        outside = self.base/"outside.sqlite"
        outside.touch(mode=0o600)
        db = self.data/"runtime.sqlite3"
        db.symlink_to(outside)
        before = outside.read_bytes()
        with self.assertRaises((ValueError, OSError)):
            with Runtime(self.data):
                pass
        self.assertEqual(outside.read_bytes(), before)
        db.unlink()
        (self.data/"results").rmdir() if (self.data/"results").is_dir() else None
        external = self.base/"external"
        external.mkdir(mode=0o700)
        (self.data/"results").symlink_to(external, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            with Runtime(self.data):
                pass
        self.assertEqual(list(external.iterdir()), [])
        alternate = self.base/"state-link"
        alternate.symlink_to(external, target_is_directory=True)
        with self.assertRaises((ValueError, OSError)):
            with Runtime(alternate):
                pass
        self.assertEqual(list(external.iterdir()), [])

    def test_rejects_retry_when_legacy_launch_pid_is_unknown(self):
        from agentos.runtime import Runtime
        job = self.submit("print('ok')")
        with Runtime(self.data) as runtime:
            runtime.claim()
            runtime.begin(job["attempt"])
            # An old runtime did not gate its child and could lose the PID receipt.
            runtime.db.execute("UPDATE attempts SET launch_gate=0 WHERE id=?", (job["attempt"],))
            runtime.reconcile()
            with self.assertRaises(ValueError):
                runtime.retry(job["id"], True)

    def test_retry_rejects_still_live_process_group_after_worker_loss(self):
        job = self.submit(self.run_effect())
        supervisor = self.start("supervise", "--once")
        self.wait_for(lambda: (self.workspace/"effects").exists(), "no effect")
        state = self.wait_for(lambda: self.status(job["id"]) if self.status(job["id"]).get("process_pid") else None, "no process receipt")
        child = state["process_pid"]
        try:
            os.kill(state["worker_pid"], signal.SIGKILL)
            supervisor.communicate(timeout=10)
            self.call("runtime-reconcile")
            self.assertEqual(self.status(job["id"])["state"], "uncertain")
            events = self.call("runtime-events", "--consumer", "test")
            self.assertEqual(sum(e["kind"] == "launch_authorized" for e in events), 1)
            os.killpg(child, 0)
            p = subprocess.run(self.command("runtime-retry", job["id"], "--accept-possible-duplicate-effects"),
                               cwd=ROOT, env=self.env, capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(self.status(job["id"])["generation"], 1)
            self.assertEqual((self.workspace/"effects").read_text(), "1")
        finally:
            try: os.killpg(child, signal.SIGKILL)
            except ProcessLookupError: pass

    def test_database_hardlink_and_sidecar_links_fail_closed(self):
        from agentos.runtime import Runtime
        self.data.mkdir(mode=0o700)
        outside = self.base/"outside.sqlite"
        outside.touch(mode=0o600)
        db = self.data/"runtime.sqlite3"
        db.hardlink_to(outside)
        with self.assertRaises((ValueError, OSError)):
            with Runtime(self.data): pass
        self.assertEqual(outside.read_bytes(), b"")
        db.unlink()
        (self.data/"runtime.sqlite3-wal").symlink_to(outside)
        with self.assertRaises((ValueError, OSError)):
            with Runtime(self.data): pass
        self.assertEqual(outside.read_bytes(), b"")

    def test_lock_and_result_symlinks_fail_closed(self):
        job = self.submit("print('ok')")
        from agentos.runtime import Runtime
        victim = self.base/"outside"
        victim.write_bytes(b"untouched")
        victim.chmod(0o600)
        lock = self.data/"locks"/(job["attempt"]+".lock")
        lock.symlink_to(victim)
        with Runtime(self.data) as runtime:
            runtime.claim()
            with self.assertRaises((ValueError, OSError)):
                with runtime.attempt_lock(job["attempt"]):
                    pass
        self.assertEqual(victim.read_bytes(), b"untouched")
        lock.unlink()
        self.call("supervise", "--once")
        artifact = self.data/"results"/(job["attempt"]+".json")
        backup = self.base/"artifact"
        artifact.rename(backup)
        artifact.symlink_to(backup)
        p = subprocess.run(self.command("task-result", job["id"]), cwd=ROOT, env=self.env,
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)

    def test_migration_of_legacy_unknown_launch_remains_blocked(self):
        from agentos.runtime import Runtime, SCHEMA
        self.data.mkdir(mode=0o700)
        db = self.data/"runtime.sqlite3"
        db.touch(mode=0o600)
        con = sqlite3.connect(db)
        try:
            con.executescript(SCHEMA.replace(" launch_gate INTEGER NOT NULL DEFAULT 0,\n", ""))
            con.execute("PRAGMA user_version=1")
            con.execute("INSERT INTO projects VALUES(?,?)", ("demo", str(self.workspace)))
            con.execute("INSERT INTO tasks VALUES(?,?,?,?,?,1,'running')", ("oldtask", "demo", "key", "[]", 30))
            con.execute("INSERT INTO attempts VALUES(?,?,1,'running',NULL,NULL,NULL)", ("a"*32, "oldtask"))
            con.commit()
        finally:
            con.close()
        with Runtime(self.data) as runtime:
            self.assertEqual(runtime.db.execute("PRAGMA user_version").fetchone()[0], 2)
            runtime.reconcile()
            self.assertEqual(runtime.status("oldtask")["launch_gate"], 0)
            self.assertEqual(runtime.status("oldtask")["state"], "uncertain")
            with self.assertRaises(ValueError):
                runtime.retry("oldtask", True)

    def test_committed_process_receipt_cannot_be_replaced(self):
        from agentos.runtime import Runtime
        job = self.submit("print('ok')")
        with Runtime(self.data) as runtime:
            runtime.claim()
            runtime.begin(job["attempt"], gated=True)
            self.assertTrue(runtime.process_started(job["id"], job["attempt"], 1, os.getpid()))
            self.assertTrue(runtime.process_started(job["id"], job["attempt"], 1, os.getpid()))
            with self.assertRaises(ValueError):
                runtime.process_started(job["id"], job["attempt"], 1, os.getpid()+1)
            self.assertEqual(runtime.status(job["id"])["process_pid"], os.getpid())
            self.assertEqual(sum(e["kind"]=="process_started" for e in runtime.events("test")), 1)
            with self.assertRaises(ValueError):
                runtime.authorize_launch(job["id"], job["attempt"], 1, os.getpid()+1)
            self.assertTrue(runtime.authorize_launch(job["id"], job["attempt"], 1, os.getpid()))
            self.assertTrue(runtime.authorize_launch(job["id"], job["attempt"], 1, os.getpid()))
            self.assertEqual(sum(e["kind"]=="launch_authorized" for e in runtime.events("test")), 1)

    def test_worker_crash_after_authorization_before_pipe_byte_does_not_auto_retry(self):
        job = self.submit(self.run_effect())
        from agentos.runtime import Runtime
        with Runtime(self.data) as runtime:
            runtime.claim()
        marker = self.workspace/"authorized"
        wrapper = """import pathlib,sys,time
from agentos.runtime import Runtime,worker
original=Runtime.authorize_launch
def pause(self,task,attempt,generation,pid):
    result=original(self,task,attempt,generation,pid)
    pathlib.Path(sys.argv[3]).write_text(str(pid))
    time.sleep(20)
    return result
Runtime.authorize_launch=pause
worker(sys.argv[1],sys.argv[2])
"""
        proc = subprocess.Popen([sys.executable, "-c", wrapper, str(self.data), job["attempt"], str(marker)],
                                cwd=ROOT, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        child = None
        try:
            self.wait_for(marker.exists, "worker did not persist grant authorization")
            child = int(marker.read_text())
            self.assertEqual(self.status(job["id"])["launch_gate"], 3)
            self.assertFalse((self.workspace/"effects").exists())
            proc.kill()
            proc.communicate(timeout=10)
            self.call("runtime-reconcile")
            self.assertEqual(self.status(job["id"])["state"], "uncertain")
            self.assertEqual(self.status(job["id"])["generation"], 1)
            self.call("supervise", "--once")
            self.assertFalse((self.workspace/"effects").exists())
            self.assertEqual(self.status(job["id"])["state"], "uncertain")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)
            if child is not None:
                try: os.killpg(child, signal.SIGKILL)
                except ProcessLookupError: pass

    def test_sqlite_sidecar_unlinked_stat_snapshot_is_not_hardlink(self):
        from unittest.mock import patch
        from agentos.runtime import Runtime
        with Runtime(self.data):
            pass
        sidecar = self.data/"runtime.sqlite3-wal"
        sidecar.touch(mode=0o600)
        fd = os.open(sidecar, os.O_RDONLY)
        try:
            sidecar.unlink()
            stale = os.fstat(fd)
            self.assertEqual(stale.st_nlink, 0)
            original = pathlib.Path.lstat
            observed = []
            def raced(path, *args, **kwargs):
                if path == sidecar and not observed:
                    observed.append(True)
                    return stale
                return original(path, *args, **kwargs)
            with patch.object(pathlib.Path, "lstat", new=raced):
                with Runtime(self.data) as runtime:
                    self.assertEqual(runtime.db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(len(observed), 1)
        finally:
            os.close(fd)

    def test_sqlite_sidecar_replacement_after_unlinked_snapshot_is_validated(self):
        from unittest.mock import patch
        from agentos.runtime import Runtime
        with Runtime(self.data):
            pass
        sidecar = self.data/"runtime.sqlite3-wal"
        outside = self.base/"outside.sqlite"
        outside.write_bytes(b"untouched")
        outside.chmod(0o600)
        for link in ("symlink","hardlink"):
            with self.subTest(link=link):
                sidecar.touch(mode=0o600)
                fd = os.open(sidecar, os.O_RDONLY)
                try:
                    sidecar.unlink()
                    stale = os.fstat(fd)
                    self.assertEqual(stale.st_nlink, 0)
                    if link == "symlink":
                        sidecar.symlink_to(outside)
                    else:
                        sidecar.hardlink_to(outside)
                    original = pathlib.Path.lstat
                    observed = []
                    def raced(path, *args, **kwargs):
                        if path == sidecar and not observed:
                            observed.append(True)
                            return stale
                        return original(path, *args, **kwargs)
                    with patch.object(pathlib.Path, "lstat", new=raced):
                        with self.assertRaises((ValueError, OSError)):
                            with Runtime(self.data):
                                pass
                    self.assertEqual(outside.read_bytes(), b"untouched")
                finally:
                    sidecar.unlink()
                    os.close(fd)

    def test_live_sqlite_connection_retains_lock_through_second_runtime(self):
        # SQLite's POSIX shared database lock must remain held for the life
        # of a WAL connection. Closing a raw FD on that inode in the same
        # process can invalidate the locks used by SQLite's unix VFS.
        probe = """import errno,fcntl,os,sys
fd=os.open(sys.argv[1],os.O_RDWR)
try:
    try:
        fcntl.lockf(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        print('acquired')
    except OSError as exc:
        if exc.errno not in (errno.EACCES,errno.EAGAIN): raise
        print('blocked')
finally:
    os.close(fd)
"""
        def lock_result(path):
            result = subprocess.run([sys.executable,"-c",probe,str(path)],
                                    capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            return result.stdout.strip()
        # Establish the expected behavior of the platform's SQLite VFS,
        # rather than assuming every POSIX build uses the same lock style.
        plain = self.base/"plain.sqlite"
        connection = sqlite3.connect(plain)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("CREATE TABLE sample(v)")
            connection.commit()
            if lock_result(plain) != "blocked":
                self.skipTest("SQLite VFS does not expose a POSIX database lock")
        finally:
            connection.close()
        from agentos.runtime import Runtime
        db = self.data/"runtime.sqlite3"
        with Runtime(self.data) as observer:
            self.assertEqual(lock_result(db),"blocked")
            with Runtime(self.data) as peer:
                self.assertEqual(lock_result(db),"blocked")
            self.assertEqual(lock_result(db),"blocked")
            task = self.submit("print('visible')")
            self.assertEqual(observer.status(task["id"])["state"],"queued")
            self.call("supervise","--once")
            self.assertEqual(observer.result(task["id"])["stdout"].strip(),"visible")
            self.assertEqual(lock_result(db),"blocked")
