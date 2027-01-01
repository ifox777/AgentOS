# Local team operation

Install the package from a clean checkout, then use the installed `agentos-team --help` command.
The offline example creates an independent disposable Git fixture, explicit local grants and two worker slots. It runs two harmless real processes, confirms a direct participant message using the recipient's durable receipt, links their results and checkpoints, reopens the participant session, and cancels one pending task before starting it. No provider, external account, or remote runner is needed.

```sh
"$scope/venv/bin/agentos-team" --help
"$scope/venv/bin/python" examples/local-team-demo.py --git /usr/bin/git
```

For actual trusted local work, use the existing `agentos` identity and authority commands to register a logical project and approved worker slots. Use `agentos-team --data-dir STATE open PROJECT TEAM PARTICIPANT ROLE PROFILE --trust-profile` to open a stable participant and optionally `--manager SESSION` to associate an existing leader. Approve both the logical project and each distinct `PROJECT/SLOT` with that participant's exact team/role. An explicit trusted slot binding is immutable: it does not create approvals or permit arbitrary project changes.

Use `prepare --worktree-root ROOT --git ABSOLUTE_GIT SESSION PROJECT/SLOT REPO FULL_SHA --trust-local`, then `submit --worktree-root ROOT --git ABSOLUTE_GIT SESSION PROJECT/SLOT KEY --trust-local -- ABSOLUTE_COMMAND ARG...`. Use `run` with the same runner flags to dispatch eligible tasks; use `agentos task-status` and `task-result`, and `agentos-team record-result SESSION KEY TASK` to link a verified result. An interrupted submission can be reconciled by repeating the identical submission key; until association is confirmed, do not launch work. Use `message`, `inbox`, `consume`, `ack`, `checkpoint`, and `latest-checkpoint` for explicitly delivered local context.

The runtime and local coordination retain independent durable receipts. The example's operator explicitly delivers the message as trusted command input and acknowledges only after the actual result is confirmed. Arbitrary incoming text is not an executable instruction. This is not an automatic model agent, remote execution, a process sandbox, automatic provider wake, or remote provider cancellation. `cancel-pending` stops only work that has not started; `cancel` also requests cancellation of an owned running local task. Check task status and the worker-confirmed result before treating execution as stopped. Do not invoke the supervisor from concurrent operator workflows before the associated submissions are complete. No extra fixed worker count is introduced. Use only a trusted local repository, executables and operator, and dispose of the isolated worktree only after output is retained.

An accepted participant result is also an atomic, idempotent inbox event
for its existing direct manager, carrying an exact result reference.
Use the explicit receipt-idempotent `--team-inbox` service binding
described in [delivery service](service.md) to wake an existing local
receiver without polling. Unavailable receivers leave events pending
until explicit ACK; ordinary direct messages use the same path.

See [local runner](localrunner.md), [local coordination](localcontrol.md), [identity](identity.md), and [delivery service](service.md).
