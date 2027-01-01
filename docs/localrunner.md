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
attempt has started, under the existing attempt lock and transaction. The
existing generation and attempt are retained; the terminal `cancelled`
event is available for ordinary per-consumer receipt and ACK. No subprocess
result is fabricated. This state is not retryable, and the current service
does not forward cancellation events. The operator may cancel pending work
after role revocation. Running tasks are **not** forcibly cancelled by this
interface: it never signals a process based on a recorded PID, which may be
stale. Use the existing bounded execution timeout; running cancellation
needs a separate Runtime-owned process lifecycle change. Uncertain external
effects still require explicit reconciliation/retry decisions.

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
