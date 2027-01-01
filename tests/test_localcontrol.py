import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import unittest

from agentos import authority
from agentos.localcontrol import LocalControl, WorkRef
from agentos.runtime import Runtime, supervise


class LocalControlTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("PAOS_OUTPUT"))
        self.base = Path(self.temp.name)
        self.root = self.base / "state"
        self.work = self.base / "workspace"
        self.work.mkdir()
        self.control = LocalControl(self.root)

    def tearDown(self):
        self.control.close()
        self.temp.cleanup()

    def session(self, participant, *, manager=None, project="demo", team="builders",
                role="developer", profile="example-v1"):
        return self.control.open_session(project, team, participant, role, profile,
                                         manager=manager, trusted=True)

    def submit(self, key, command="/bin/true", project="demo"):
        with Runtime(self.root) as runtime:
            return WorkRef.from_status(runtime.submit(project, self.work, key, [command]))

    def reopen(self):
        self.control.close()
        self.control = LocalControl(self.root)

    def test_persistent_session_and_explicit_manager(self):
        leader = self.session("lead", role="manager")
        worker = self.session("worker", manager=leader["id"])
        self.assertNotEqual(leader["id"], worker["id"])
        self.assertTrue(self.control.valid("demo", "developer", worker["id"]))
        self.assertFalse(self.control.valid("demo", "manager", worker["id"]))
        self.assertFalse(self.control.valid("different", "developer", worker["id"]))
        self.reopen()
        self.assertEqual(self.session("worker", manager=leader["id"]), worker)
        self.assertEqual(self.control.session(worker["id"])["manager"], leader["id"])
        with self.assertRaises(ValueError):
            self.session("worker", manager=leader["id"], profile="another-v2")
        with self.assertRaises(ValueError):
            self.session("outsider", manager=leader["id"], team="other")
        with self.assertRaises(ValueError):
            self.control.open_session("demo","builders","unknown","developer","example-v1")
        self.assertEqual(len([self.session("worker-"+str(i),manager=leader["id"]) for i in range(8)]),8)

    def test_direct_message_idempotent_to_existing_participant(self):
        leader = self.session("lead", role="manager")
        worker = self.session("worker", manager=leader["id"])
        other = self.session("other", team="other")
        before = self.control.events(worker["id"])[-1]["seq"]
        sent = self.control.send_message(worker["id"],"correction-1","Use the revised README")
        self.assertEqual(sent, self.control.send_message(worker["id"],"correction-1","Use the revised README"))
        with self.assertRaises(ValueError):
            self.control.send_message(worker["id"],"correction-1","Different task")
        with self.assertRaises(ValueError):
            self.control.send_message(worker["id"],"cross","No",sender=other["id"])
        with self.assertRaises(ValueError):
            self.control.send_message("session-unknown","missing","No")
        reply = self.control.send_message(leader["id"],"reply-1","Received",sender=worker["id"])
        self.assertEqual(reply["payload"]["sender"],worker["id"])
        self.assertEqual(self.control.events(worker["id"],after=before),[sent])
        self.assertEqual([x["kind"] for x in self.control.events(leader["id"])],["session_opened","message"])
        self.reopen()
        self.assertEqual(self.control.pending_messages(worker["id"]),[sent])

    def test_manager_result_inbox_is_idempotent_and_reopened(self):
        leader = self.session("lead", role="manager")
        worker = self.session("worker", manager=leader["id"])
        work = self.submit("work")
        self.control.bind_task(worker["id"], "assigned", work)
        supervise(self.root)
        recorded = self.control.record_result(worker["id"], "accepted", work)
        self.assertEqual(self.control.record_result(worker["id"], "accepted", work), recorded)
        self.reopen()
        inbox = self.control.pending_messages(leader["id"])
        self.assertEqual(len(inbox), 1)
        self.assertEqual(inbox[0]["kind"], "participant_result")
        self.assertEqual(inbox[0]["payload"]["source_event"], recorded["seq"])
        receipt = self.control.consume(leader["id"], inbox[0]["seq"])
        self.control.ack(leader["id"], inbox[0]["seq"], receipt["receipt"])
        self.assertEqual(self.control.pending_messages(leader["id"]), [])

    def test_receipt_requires_intended_session_and_persists(self):
        leader = self.session("lead", role="manager")
        worker = self.session("worker", manager=leader["id"])
        msg = self.control.send_message(worker["id"],"message","hello")
        with self.assertRaises(ValueError):
            self.control.consume(leader["id"],msg["seq"])
        with self.assertRaises(ValueError):
            self.control.ack(worker["id"],msg["seq"],"receipt-none")
        receipt = self.control.consume(worker["id"],msg["seq"])
        self.assertEqual(receipt, self.control.consume(worker["id"],msg["seq"]))
        with self.assertRaises(ValueError):
            self.control.ack(worker["id"],msg["seq"],"receipt-other")
        self.reopen()
        self.assertEqual(self.control.pending_messages(worker["id"]),[msg])
        accepted = self.control.ack(worker["id"],msg["seq"],receipt["receipt"])
        self.assertTrue(accepted["acked"])
        self.assertEqual(accepted,self.control.ack(worker["id"],msg["seq"],receipt["receipt"]))
        self.assertEqual(self.control.pending_messages(worker["id"]),[])

    def test_checkpoint_and_provider_reference_are_distinct(self):
        worker = self.session("worker")
        msg = self.control.send_message(worker["id"],"msg","progress")
        provider = self.control.link_provider(worker["id"],"engine-1","adapter-v1","external-session")
        self.assertEqual(provider["payload"]["provider_session"],"external-session")
        self.assertNotEqual(worker["id"],"external-session")
        self.assertEqual(provider,self.control.link_provider(worker["id"],"engine-1","adapter-v1","external-session"))
        second = self.session("second")
        with self.assertRaises(ValueError):
            self.control.link_provider(second["id"],"engine-2","adapter-v1","external-session")
        artifact = {"name":"demo-result","sha256":"a"*64}
        cp = self.control.checkpoint(worker["id"],"progress-1",summary="Implemented",
                                     next_step="Verify",artifacts=[artifact],through=msg["seq"])
        self.control.checkpoint(worker["id"],"progress-2",summary="Verified",next_step="")
        self.reopen()
        self.assertEqual(self.control.events(worker["id"],after=msg["seq"],limit=2),[provider,cp])
        self.assertEqual(self.control.latest_checkpoint(worker["id"])["payload"]["summary"],"Verified")
        with self.assertRaises(ValueError):
            self.control.checkpoint(worker["id"],"bad",summary="Bad",next_step="",
                                    artifacts=[{"name":"bad","sha256":"no"}])
        with self.assertRaises(ValueError):
            self.control.checkpoint(second["id"],"cross",summary="Bad",next_step="",through=msg["seq"])

    def test_binding_and_durable_runtime_result(self):
        worker = self.session("worker")
        second = self.session("second")
        ref = self.submit("one")
        bound = self.control.bind_task(worker["id"],"bind-1",ref)
        self.assertEqual(ref.task,bound["payload"]["work"]["task"])
        self.assertEqual(bound,self.control.bind_task(worker["id"],"bind-1",ref))
        with self.assertRaises(ValueError):
            self.control.bind_task(second["id"],"wrong-owner",ref)
        with self.assertRaises(ValueError):
            self.control.record_result(worker["id"],"result",ref)
        ref2 = self.submit("two")
        self.control.bind_task(worker["id"],"bind-2",ref2)
        supervise(self.root)
        result = self.control.record_result(worker["id"],"result-1",ref)
        self.assertEqual(result["payload"]["state"],"completed")
        with Runtime(self.root) as runtime:
            self.assertEqual(result["payload"]["result_hash"],runtime.status(ref.task)["result_hash"])
            self.assertEqual(runtime.result(ref.task)["state"],"completed")
        self.assertEqual(result,self.control.record_result(worker["id"],"result-1",ref))
        self.control.record_result(worker["id"],"result-2",ref2)
        self.reopen()
        self.assertEqual(len(self.control.tasks(worker["id"])),2)

    def test_runtime_retry_rejects_stale_checkpoint_and_result(self):
        worker = self.session("worker")
        initial = self.submit("failure","/bin/false")
        self.control.bind_task(worker["id"],"bind-1",initial)
        supervise(self.root)
        previous = self.control.record_result(worker["id"],"result-1",initial)
        cp = self.control.checkpoint(worker["id"],"context-1",summary="Attempt failed",
                                     next_step="Operator review",work=initial)
        with Runtime(self.root) as runtime:
            new = WorkRef.from_status(runtime.retry(initial.task,True))
        self.assertEqual(new.generation,initial.generation+1)
        self.control.bind_task(worker["id"],"bind-2",new)
        for callback in (lambda:self.control.bind_task(worker["id"],"stale",initial),
                         lambda:self.control.record_result(worker["id"],"stale-result",initial),
                         lambda:self.control.record_result(worker["id"],"result-1",initial),
                         lambda:self.control.checkpoint(worker["id"],"stale-context",summary="No",next_step="",work=initial)):
            with self.assertRaises(ValueError):
                callback()
        supervise(self.root)
        result = self.control.record_result(worker["id"],"result-2",new)
        self.assertNotEqual(previous["seq"],result["seq"])
        self.assertEqual(result["payload"]["work"]["generation"],2)
        self.assertIn(cp,self.control.events(worker["id"]))

    def test_protected_role_binding_and_revocation(self):
        authority.protect(self.root)
        authority.grant(self.root,"demo","builders","developer")
        authority.grant(self.root,"demo","builders","reviewer")
        worker = self.session("worker")
        reviewer = self.session("reviewer",role="reviewer")
        ref = self.submit("approved")
        # Runtime submission alone is not authorized by LocalControl.
        with self.assertRaises(PermissionError):
            self.control.bind_task(worker["id"],"too-soon",ref)
        grant = authority.authorize(self.root,"demo","builders","developer")
        authority.bind_work(self.root,ref.task,"demo","builders","developer",grant)
        with self.assertRaises(PermissionError):
            self.control.bind_task(reviewer["id"],"wrong-role",ref)
        self.control.bind_task(worker["id"],"bind",ref)
        supervise(self.root)
        authority.revoke(self.root,"demo","builders","developer")
        with self.assertRaises(PermissionError):
            self.control.record_result(worker["id"],"revoked",ref)
        with self.assertRaises(PermissionError):
            self.control.send_message(worker["id"],"revoked-message","not delivered")

    def test_explicit_work_slot_requires_grant_and_unique_owner(self):
        authority.protect(self.root)
        authority.grant(self.root,"demo","builders","developer")
        first=self.session("worker")
        second=self.session("another")
        with self.assertRaises(PermissionError):
            self.control.register_slot(first["id"],"demo/slot",trusted=True)
        authority.grant(self.root,"demo/slot","builders","developer")
        with self.assertRaises(ValueError):
            self.control.register_slot(first["id"],"demo/slot")
        with self.assertRaises(ValueError):
            self.control.register_slot(first["id"],"different/slot",trusted=True)
        registered=self.control.register_slot(first["id"],"demo/slot",trusted=True)
        self.reopen()
        self.assertEqual(registered,self.control.register_slot(first["id"],"demo/slot",trusted=True))
        with self.assertRaises(ValueError):
            self.control.register_slot(second["id"],"demo/slot",trusted=True)
        work=self.submit("slot-work",project="demo/slot")
        grant=authority.authorize(self.root,"demo/slot","builders","developer")
        authority.bind_work(self.root,work.task,"demo/slot","builders","developer",grant)
        with self.assertRaises(ValueError):
            self.control.bind_task(second["id"],"wrong-owner",work)
        self.control.bind_task(first["id"],"bound",work)
        supervise(self.root)
        self.control.record_result(first["id"],"result",work)
        authority.revoke(self.root,"demo/slot","builders","developer")
        with self.assertRaises(PermissionError):
            self.control.record_result(first["id"],"result",work)

    def test_receipt_across_process_exit_and_reopen(self):
        worker=self.session("worker")
        message=self.control.send_message(worker["id"],"exit-check","hello")
        code="""import json,sys
from agentos.localcontrol import LocalControl
with LocalControl(sys.argv[1]) as control:
    print(json.dumps(control.consume(sys.argv[2],int(sys.argv[3]))))
"""
        receipt=json.loads(subprocess.check_output([sys.executable,"-c",code,str(self.root),
                            worker["id"],str(message["seq"])],text=True))
        self.reopen()
        self.assertEqual(receipt,self.control.consume(worker["id"],message["seq"]))
        self.assertTrue(self.control.ack(worker["id"],message["seq"],receipt["receipt"])["acked"])
        self.assertEqual(self.control.pending_messages(worker["id"]),[])

    def test_bind_rejects_different_project(self):
        outsider=self.session("worker",project="other")
        ref=self.submit("demo-task")
        with self.assertRaises(ValueError):
            self.control.bind_task(outsider["id"],"wrong-project",ref)
        self.assertEqual(self.control.tasks(outsider["id"]),[])

    def test_concurrent_idempotent_messages_separate_connections(self):
        worker = self.session("worker")
        threads=[]; results=[]; errors=[]; barrier=threading.Barrier(4)
        def work():
            try:
                with LocalControl(self.root) as independent:
                    barrier.wait(timeout=10)
                    results.append(independent.send_message(worker["id"],"same","once"))
            except Exception as exc:
                errors.append(exc)
        for _ in range(4):
            t=threading.Thread(target=work); threads.append(t); t.start()
        for t in threads:
            t.join(timeout=15)
        self.assertFalse(errors)
        self.assertEqual(len(results),4)
        self.assertTrue(all(row==results[0] for row in results))
        self.assertEqual(self.control.pending_messages(worker["id"]),[results[0]])


if __name__ == "__main__":
    unittest.main()
