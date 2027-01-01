import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
import json

ROOT=Path(__file__).resolve().parents[1]

class InstalledSurfaceTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("git"),"Git required for worktree demo")
    def test_real_local_team_demo(self):
        env=dict(os.environ,PYTHONPATH=str(ROOT),PYTHONDONTWRITEBYTECODE="1")
        out=subprocess.check_output([sys.executable,str(ROOT/"examples/local-team-demo.py"),"--git",shutil.which("git")],
                                    env=env,cwd=ROOT,text=True,timeout=100)
        result=json.loads(out)
        self.assertEqual(result["completed"],2)
        self.assertEqual(result["duplicate_completed"],0)
        self.assertEqual(result["provider_calls"],0)
        self.assertTrue(result["separate_worktrees"])
        self.assertTrue(result["checkpoint_reopened"])
        self.assertTrue(result["direct_message_delivered"])
