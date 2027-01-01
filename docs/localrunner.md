# Local runner: explicit worktree execution

The local runner is an opt-in Python interface to the existing Runtime,
Authority and event receipt APIs. It does not create another task journal.
This development interface requires POSIX, Git with worktree support
(including porcelain NUL-delimited listing), and a trusted local operator.

## Example

From a clean source checkout containing this module, create a trusted local
Git fixture or choose a repository you own. Use the full existing commit
hash, an absolute Git executable, and distinct private state and worktree
root directories outside the source checkout. The paths in this example
are placeholders; do not use a repository you do not own.

```python
import sys
from pathlib import Path
from agentos.localrunner import LocalRunner
from agentos.runtime import Runtime

root = Path("/absolute/private/disposable-area")
runner = LocalRunner(root / "state", root / "worktrees", git="/usr/bin/git")
repo = Path("/absolute/trusted/repository")
revision = "FULL_COMMIT_HASH"  # replace with the exact existing commit
for project in ("demo/developer", "demo/reviewer"):
    runner.prepare(project, repo, revision, trusted=True)
    runner.submit(project, "first", [sys.executable, "-c", "import os; print(os.getcwd())"],
                  timeout=30, trusted=True)
report = runner.run_once()
print(report)
with Runtime(root / "state") as rt:
    for event in rt.events("operator"):
        if event["kind"] == "completed":
            print(rt.result(event["task"]))
            print(rt.consume(event["id"], "operator"))
            rt.ack(event["id"], "operator")
runner.cleanup("demo/developer")
runner.cleanup("demo/reviewer")
```

A worker slot is an explicit Runtime project ID with one stable
nonoverlapping checkout. Use different slot IDs for independent workers.
The full commit hash is fixed at provisioning, and Git creates a detached
worktree rather than changing the source checkout or its branch. Provision
is idempotent for the same project, repository, revision and worktree root.
Reusing a project/key with identical arguments returns the same task.
A project/key reused with different task input is rejected by Runtime.
Multiple tasks submitted to a slot share its checkout; callers needing
isolation between simultaneous tasks must use separate slots.
The runner's private ownership receipts record provisioning only; task,
attempt, generation, result hash and delivery receipts remain in Runtime.

For a protected profile, explicitly register and approve each slot's exact
project/team/role using the existing Authority interface. Pass the approved
`team=...` and `role=...` to both `prepare` and `submit`. No grant is
created by LocalRunner. Runtime rechecks the bound grant before actual
launch. A revoked grant blocks new authorization. The private root,
repository, Git executable and supplied command must be trusted. Worktree
separation is not process sandboxing, remote execution, or authentication.
Git operations ignore global/system Git config and do not prompt for
credentials; untrusted repository-local config is not supported. The
runner uses existing local commits without fetching.

## Execution and cancellation

`run_once()` uses the ordinary state-wide Runtime supervisor: it launches
all eligible queued/claimed tasks in that state directory with independent
worker processes; it imposes no extra fixed global worker cap. Deduplication,
bounded timeout, durable launch authorization, results and explicit retry
remain Runtime behavior. Task output is available via `Runtime.result(id)`.
Use distinct state directories if state-wide dispatch is not desired.

`cancel_pending(id)` cancels an owned queued/claimed task only before an
attempt has started, under the existing attempt lock and transaction.
`cancel(id)` also records an idempotent request for the exact active
attempt and generation. A running task stays running with
`cancel_requested: true` until its worker observes the request. The
worker checks before spawning, around launch authorization, and during
execution. It signals only its own live child process group, confirms
the direct child's exit using its process handle, and persists the
result before terminal cancellation. The operator never signals a
recorded PID. Use `agentos runtime-cancel TASK --attempt ATTEMPT
--generation GENERATION` for explicitly identified Runtime work, or
`agentos-team --data-dir STATE cancel --worktree-root ROOT --git
ABSOLUTE_GIT TASK` for an owned local slot.

A pending cancellation has no fabricated subprocess result. For active
cancellations the artifact records whether a child spawned, whether its
exit was confirmed, whether execution was granted, and its return code.
An already persisted normal result takes precedence. If the worker is
lost without exit evidence, reconciliation leaves the outcome uncertain;
it does not automatically retry. Repeated cancellation preserves the
terminal result and event. Cancelled work is not retryable. Cancellation
does not roll back side effects or guarantee termination of escaped
descendants, external services, or provider execution. The operator may
cancel owned work after role revocation; terminal delivery still requires
the existing delivery approval. The service forwards terminal cancelled
events with the same receipt and ACK semantics, including pending
cancellations with no artifact.

## Cleanup

`cleanup(project)` checks the owned checkout against the specific Git
repository, registered worktree and original commit, and refuses while any
queued, claimed, running, uncertain or failed/retryable task remains.
Committed or uncommitted changes, untracked or ignored files are preserved:
publish or explicitly retain work first. Removal uses Git's normal
non-forced worktree removal, not recursive deletion. A retired slot ID
cannot be reused; its receipt, task records and results remain for audit.
An interrupted provision or inconsistent checkout requires manual
investigation; no unknown checkout is automatically adopted or deleted.
Do not manipulate the same checkout or state outside this API concurrently.
