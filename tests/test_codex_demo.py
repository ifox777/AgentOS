"""Offline fixture for the opt-in live example; no real provider calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "codex-live-demo.py"
FIXTURE = r"""
import json, os, pathlib, sys, uuid
args=sys.argv[1:]
assert args[0]=='exec'
resume=len(args)>1 and args[1]=='resume'
for flag in ('--ignore-user-config','--skip-git-repo-check','--json','--effort'):
    assert flag in args, flag
assert args[args.index('--effort')+1]=='low'
prompt=args[-1]
base=pathlib.Path(__file__).resolve().parent
cwd=pathlib.Path.cwd()
assert not list(cwd.iterdir()), 'expected empty synthetic workspace'
if resume:
    sid=args[-2]
    uuid.UUID(sid)
    assert 'AGENTOS_SPECIALIST_RESULT_42' in prompt
    marker='AGENTOS_LEADER_ACK'
else:
    assert '--no-read-memories' in args
    assert args[args.index('--sandbox')+1]=='read-only'
    sid=str(uuid.uuid4())
    marker='AGENTOS_LEADER_READY' if 'AGENTOS_LEADER_READY' in prompt else 'AGENTOS_SPECIALIST_RESULT_42'
    if (base/'fail-specialist').exists() and marker=='AGENTOS_SPECIALIST_RESULT_42':
        marker='unexpected'
log=json.dumps({'resume':resume,'sid':sid,'marker':marker,'cwd':str(cwd)})+'\n'
fd=os.open(base/'calls.jsonl',os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600)
try: os.write(fd,log.encode())
finally: os.close(fd)
print(json.dumps({'type':'thread.started','thread_id':sid}))
if (base/'tool-item').exists() and marker=='AGENTOS_SPECIALIST_RESULT_42':
    print(json.dumps({'type':'item.started','item':{'type':'command_execution'}}))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':marker}}))
print(json.dumps({'type':'turn.completed','usage':{}}))
"""


class DemoTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=os.environ.get("PAOS_OUTPUT"))
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.fixture = self.base / "fixture.py"
        self.fixture.write_text("#!" + sys.executable + "\n" + FIXTURE)
        self.fixture.chmod(0o700)
        self.env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1", TMPDIR=str(self.base))

    def call(self, *args):
        return subprocess.run([sys.executable, str(DEMO), "--codex", str(self.fixture), *args],
                              cwd=self.base, env=self.env, capture_output=True, text=True, timeout=30)

    def calls(self):
        return [json.loads(row) for row in (self.base/"calls.jsonl").read_text().splitlines()]

    def test_refuses_without_opt_in(self):
        p = self.call()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("--use-existing-auth", p.stderr)
        self.assertFalse((self.base/"calls.jsonl").exists())

    def test_success_uses_separate_sessions_and_resumes_only_new_leader(self):
        p = self.call("--use-existing-auth", "--node", sys.executable, "--timeout", "8")
        self.assertEqual(p.returncode, 0, p.stderr)
        summary = json.loads(p.stdout)
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        leader = next(c for c in calls if c["marker"] == "AGENTOS_LEADER_READY")
        specialist = next(c for c in calls if c["marker"] == "AGENTOS_SPECIALIST_RESULT_42")
        resumed = next(c for c in calls if c["resume"])
        self.assertNotEqual(leader["sid"], specialist["sid"])
        self.assertNotEqual(leader["cwd"], specialist["cwd"])
        self.assertEqual(resumed["cwd"], leader["cwd"])
        self.assertEqual(resumed["sid"], leader["sid"])
        self.assertEqual(summary["leader_session"], leader["sid"])
        self.assertEqual(summary["specialist_session"], specialist["sid"])
        self.assertEqual(summary["resumed_session"], leader["sid"])
        self.assertTrue(summary["receipt_replay_stable"])
        self.assertTrue(summary["specialist_event_acknowledged"])
        self.assertEqual(summary["completed_tasks"], 3)

    def test_bad_specialist_result_stops_without_resume_or_retry(self):
        (self.base/"fail-specialist").touch()
        p = self.call("--use-existing-auth", "--timeout", "8")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("specialist", p.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertFalse(any(c["resume"] for c in calls))

    def test_tool_activity_in_specialist_stops_demo(self):
        (self.base/"tool-item").touch()
        p = self.call("--use-existing-auth", "--timeout", "8")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("specialist", p.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertFalse(any(c["resume"] for c in calls))
