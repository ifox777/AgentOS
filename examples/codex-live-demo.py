#!/usr/bin/env python3
"""Explicit opt-in Codex CLI demonstration: two new sessions and one resume.

Uses a previously authenticated, trusted Codex executable. No credentials are
read, copied or passed by this script. Only synthetic prompts are submitted.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import uuid


class DemoError(RuntimeError):
    pass


LEADER = "AGENTOS_LEADER_READY"
SPECIALIST = "AGENTOS_SPECIALIST_RESULT_42"
ACK = "AGENTOS_LEADER_ACK"
CONSUMER = "demo-coordinator"


def checked_file(value, executable):
    path = Path(value).expanduser().resolve(strict=True)
    if not path.is_file() or (executable and not os.access(path, os.X_OK)):
        raise DemoError("provide a trusted absolute executable or script")
    return str(path)


class Demo:
    def __init__(self, base, prefix, timeout):
        self.base = base
        self.state = base / "state"
        self.prefix = prefix
        self.timeout = timeout
        self.leader = base / "leader"
        self.specialist = base / "specialist"
        self.leader.mkdir(mode=0o700)
        self.specialist.mkdir(mode=0o700)

    def cli(self, *args):
        # The current Python interpreter must have AgentOS installed (or be
        # running its source tree through PYTHONPATH). Provider argv is later
        # launched by the runtime, which strips ambient credentials/environment.
        p = subprocess.run(
            [sys.executable, "-m", "agentos", "--data-dir", str(self.state), *args],
            cwd=self.base, capture_output=True, text=True, timeout=self.timeout + 30,
        )
        if p.returncode:
            raise DemoError("AgentOS command failed: " + args[0])
        try:
            return json.loads(p.stdout)
        except (ValueError, TypeError):
            raise DemoError("invalid AgentOS command response") from None

    def submit(self, project, workspace, key, argv):
        result = self.cli("submit", project, "--workspace", str(workspace), "--key", key,
                          "--timeout", str(self.timeout), "--", *argv)
        if not isinstance(result, dict) or not isinstance(result.get("id"), str):
            raise DemoError("invalid task ID")
        return result["id"]

    def new_session(self, marker, role, instruction):
        prompt = (
            "Synthetic AgentOS demo. You are the " + role + ". " + instruction +
            " Do not access files, memories, tools or execute commands. "
            "Reply with exactly " + marker + " and nothing else."
        )
        return [
            *self.prefix, "exec", "--ignore-user-config", "--no-read-memories",
            "--sandbox", "read-only", "--skip-git-repo-check", "--json",
            "--effort", "low", prompt,
        ]

    def resume_session(self, session_id):
        # Only the leader session emitted by this very run can reach here.
        # Read-only sandbox is inherited from the original Codex session.
        prompt = (
            "Synthetic specialist delivered the verified marker " + SPECIALIST +
            ". Acknowledge it without tools, files or memory access. "
            "Reply with exactly " + ACK + " and nothing else."
        )
        return [
            *self.prefix, "exec", "resume", "--skip-git-repo-check",
            "--ignore-user-config", "--json", "--effort", "low", session_id, prompt,
        ]

    def checked_result(self, task, marker, role):
        status = self.cli("task-status", task)
        if status.get("state") != "completed":
            raise DemoError(role + " task did not complete; no retry attempted")
        result = self.cli("task-result", task)
        if result.get("state") != "completed" or result.get("returncode") != 0:
            raise DemoError(role + " command failed; no retry attempted")
        try:
            events = [json.loads(line) for line in result["stdout"].splitlines() if line.strip()]
        except (KeyError, AttributeError, ValueError, TypeError):
            raise DemoError(role + " did not return valid Codex JSON events") from None
        session_ids = []
        messages = []
        turns = 0
        for event in events:
            if not isinstance(event, dict):
                raise DemoError(role + " returned an invalid event")
            event_type = event.get("type")
            if event_type == "thread.started":
                session_ids.append(event.get("thread_id"))
            elif event_type == "turn.completed":
                turns += 1
            elif event_type in ("turn.failed", "error"):
                raise DemoError(role + " turn failed")
            elif event_type in ("item.started", "item.updated", "item.completed"):
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") not in ("reasoning", "agent_message"):
                    raise DemoError(role + " attempted a non-demo item; stopping")
                if event_type == "item.completed" and item["type"] == "agent_message":
                    messages.append(item.get("text"))
        if len(session_ids) != 1 or turns != 1 or messages != [marker]:
            raise DemoError(role + " response did not match the synthetic demo")
        session_id = session_ids[0]
        try:
            if not isinstance(session_id, str) or str(uuid.UUID(session_id)) != session_id:
                raise ValueError
        except (ValueError, AttributeError, TypeError):
            raise DemoError(role + " returned an invalid session ID") from None
        return session_id

    def run(self):
        leader = self.submit("leader", self.leader, "new-leader",
                             self.new_session(LEADER, "leader", "Get ready to receive one synthetic result."))
        specialist = self.submit("specialist", self.specialist, "new-specialist",
                                 self.new_session(SPECIALIST, "specialist", "Mentally compute six times seven."))
        self.cli("supervise", "--once")
        leader_id = self.checked_result(leader, LEADER, "leader")
        specialist_id = self.checked_result(specialist, SPECIALIST, "specialist")
        if leader_id == specialist_id:
            raise DemoError("expected separate new provider sessions")

        pending = self.cli("runtime-events", "--consumer", CONSUMER)
        completed = [event for event in pending if event.get("task") == specialist and event.get("kind") == "completed"]
        if len(completed) != 1:
            raise DemoError("expected one specialist completion event")
        event_id = completed[0]["id"]
        receipt = self.cli("runtime-consume", event_id, "--consumer", CONSUMER)
        replay = self.cli("runtime-consume", event_id, "--consumer", CONSUMER)
        if receipt != replay or not receipt.get("receipt"):
            raise DemoError("consumer receipt replay was not stable")
        # This is delivery ACK, not proof of the subsequent leader action.
        self.cli("runtime-ack", event_id, "--consumer", CONSUMER)
        if any(event.get("id") == event_id for event in self.cli("runtime-events", "--consumer", CONSUMER)):
            raise DemoError("specialist event remained pending after ACK")

        resumed = self.submit("leader", self.leader, "resume-leader",
                              self.resume_session(leader_id))
        self.cli("supervise", "--once")
        resumed_id = self.checked_result(resumed, ACK, "resumed leader")
        if resumed_id != leader_id:
            raise DemoError("leader resumed a different session")

        return {
            "leader_session": leader_id,
            "specialist_session": specialist_id,
            "resumed_session": resumed_id,
            "completed_tasks": 3,
            "receipt_replay_stable": True,
            "specialist_event_acknowledged": True,
            "mode": "explicit operator demo; no automatic Desktop wake",
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex", required=True, help="trusted Codex executable or script path")
    parser.add_argument("--node", help="optional trusted Node executable for a Codex JavaScript entrypoint")
    parser.add_argument("--use-existing-auth", action="store_true",
                        help="explicitly authorize three real synthetic CLI turns using existing authentication")
    parser.add_argument("--timeout", type=int, default=120, help="per-command timeout, 1-300 seconds")
    args = parser.parse_args(argv)
    if not args.use_existing_auth:
        parser.error("real provider execution requires explicit --use-existing-auth")
    if not 1 <= args.timeout <= 300:
        parser.error("--timeout must be between 1 and 300 seconds")
    base = None
    try:
        codex = checked_file(args.codex, executable=not args.node)
        prefix = [checked_file(args.node, executable=True), codex] if args.node else [codex]
        base = Path(tempfile.mkdtemp(prefix="agentos-codex-live-")).resolve()
        result = Demo(base, prefix, args.timeout).run()
        shutil.rmtree(base)
        base = None
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except DemoError as exc:
        print("Demo failed: " + str(exc), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired):
        print("Demo failed: local execution or response validation failed; no retry attempted", file=sys.stderr)
    if base is not None:
        print("Temporary demo state retained: " + str(base), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
