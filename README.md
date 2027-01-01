# AgentOS local kernel

## First use and routed local execution

All commands below operate locally. User, team, and role entries are local labels, not authenticated identities or authorization grants. The registry library has separate explicit policy interfaces and is not an authentication service. No provider is contacted by the router; only a trusted explicitly supplied local executable runs.

```sh
scope=$(mktemp -d)
mkdir "$scope/workspace"
agentos --data-dir "$scope/state" init
agentos --data-dir "$scope/state" user-add operator
agentos --data-dir "$scope/state" team-add demo --owner operator
agentos --data-dir "$scope/state" role-add developer --team demo
agentos --data-dir "$scope/state" route-submit demo --workspace "$scope/workspace" --key example --team demo --role developer --catalog examples/routing-catalog.json --request examples/routing-request.json -- /bin/echo '{provider}' '{model}' '{effort}'
agentos --data-dir "$scope/state" route-show demo --key example
agentos --data-dir "$scope/state" supervise --once
# Use task, event and consumer IDs from the JSON responses:
agentos --data-dir "$scope/state" task-result TASK_ID
agentos --data-dir "$scope/state" runtime-events --consumer operator
agentos --data-dir "$scope/state" runtime-consume EVENT_ID --consumer operator
agentos --data-dir "$scope/state" runtime-ack EVENT_ID --consumer operator
```

Route submission stores the input catalog and request values, deterministic plan and selected route before creating a runtime attempt. Exact arguments `{provider}`, `{model}` and `{effort}` are replaced by the selected labels. Reusing the same project and key with different inputs fails. Runtime results and event receipts are stored separately. Routing is an offline first-choice decision; the router does not itself call providers or grant authenticated receipts. An explicitly supplied executable can invoke a provider, as demonstrated below. Automatic provider retry is not implemented. See [model routing](docs/model-routing.md) for policy and assumptions.


Version 0.2.0.dev1 is a local task ledger preview for explicit orchestration through a trusted local CLI. Python 3.9 or later; standard library only. This candidate is not yet a production release.

## Optional live Codex session demonstration

Install the wheel into the Python environment used below. The example runs only with explicit operator consent: it starts two new synthetic Codex sessions, records a specialist completion and its durable consumer receipt, then resumes **only the new leader session from this run**. It uses the official local CLI's existing authentication, not an API key copied by AgentOS. Three successful model turns may consume the applicable account quota. No real provider is contacted by the automated test suite.

```sh
# Refuses real execution unless --use-existing-auth is present.
python examples/codex-live-demo.py --codex "$(command -v codex)" --use-existing-auth
# If the Codex entrypoint requires Node, supply both trusted absolute paths:
python examples/codex-live-demo.py --codex /absolute/path/to/codex.js \
  --node "$(command -v node)" --use-existing-auth
```

The example creates disposable, nonoverlapping leader and specialist workspaces and its own AgentOS state. Initial Codex calls use read-only sandbox, ignore user configuration, disable reading memories and request JSON events at low effort. The resume inherits the leader's original read-only context. The deterministic demo sends synthetic markers only, validates the actual JSON responses, checks distinct session IDs and stable receipt replay, ACKs the specialist event exactly once, and checks that the resumed ID matches the original leader ID. A failure stops without a blanket retry. Local state is removed on success and retained for inspection if the demo fails; Codex itself may retain new session history according to its normal settings. Do not select an untrusted executable. No user files are supplied; read-only sandbox is not a guarantee of filesystem read isolation. The demo rejects model tool/item activity outside the synthetic exchange.

A successful run prints the three session IDs, completed task count, receipt replay and ACK checks. These are execution test identifiers, not authenticated user identities. A manual test of AgentOS 0.2.0.dev1 with Codex CLI 0.180.0 and existing CLI authentication completed two distinct read-only synthetic sessions and explicitly resumed the original leader session successfully. The automated test for this example uses a small offline CLI fixture, not a second live provider test. This is explicit, script-driven coordination; autonomous assignment, automatic Desktop wake, automatic provider crash-resume, other providers and their authentication are not demonstrated.

## Quickstart

Set `XDG_DATA_HOME` to an isolated directory. Run `python -m agentos project demo /tmp/demo`, then `python -m agentos dispatch demo revision-1 "example task" --key example-1`. The returned run and current attempt IDs are required for `checkpoint`, `complete`, `stop`, and `approval`. Use `events`, `ack EVENT`, `retry RUN`, and `reconcile` for the durable outbox. `python -m agentos --help` lists commands.

Run tests and build with Python 3.14 (the SQLite leak canary requires Python 3.13 or later):

```sh
export PAOS_OUTPUT="$(mktemp -d)"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s tests
python3 scripts/build.py
```

Install the wheel from `$PAOS_OUTPUT` with `pip install --no-index --no-deps <wheel>` into an isolated environment. No provider is contacted by these commands. The single `.github/workflows/ci.yml` is shared by GitHub and GitVerse (https://gitverse.ru/docs/cicd/docs/workflow/); it uses a disposable output directory outside the checkout.


## Local execution runtime (development branch)

The runtime commands below are a new POSIX-only execution path (macOS and Linux). They are separate from the preview ledger: legacy `dispatch`, `checkpoint`, `complete`, `retry` and `reconcile` retain their existing behavior and data in `ledger.sqlite3`. There is no implicit migration or replay of historical assignments. The runtime uses `runtime.sqlite3`, `results/` and `locks/` under the same explicitly selected private data directory. Back up these files using a consistent SQLite backup and retain the result artifacts. Runtime schema 2 upgrades schema 1 with a conservative launch-gate marker. State leaf, child directories, database, sidecars, locks and result files reject static symlinks; private ownership and permissions are checked. The canonical parent directory is resolved normally. This is not a defense against concurrent manipulation by a hostile OS user.

Run a harmless real subprocess locally:

```sh
scope=$(mktemp -d)
mkdir "$scope/workspace"
python -m agentos --data-dir "$scope/state" submit demo \
  --workspace "$scope/workspace" --key first -- /bin/echo "Hello from a worker"
python -m agentos --data-dir "$scope/state" supervise --once
# Paste the task ID returned by submit:
python -m agentos --data-dir "$scope/state" task-status TASK_ID
python -m agentos --data-dir "$scope/state" task-result TASK_ID
python -m agentos --data-dir "$scope/state" runtime-events --consumer coordinator
# Record the durable delivery receipt for one returned event ID:
python -m agentos --data-dir "$scope/state" runtime-consume EVENT_ID --consumer coordinator
python -m agentos --data-dir "$scope/state" runtime-ack EVENT_ID --consumer coordinator
```

`supervise --watch` is a foreground, local supervisor for submitted work. It checks the SQLite journal, not an LLM, and launches independent worker processes. Multiple supervisors may start candidate worker wrappers; only the attempt lock and current-generation transition permit a command to execute. The queue is explicit; there is no invented fixed global worker cap. Submit only the number of tasks the machine can safely run. A command cannot begin executing until its gated wrapper receives a byte after both the attempt-bound process receipt and launch authorization are durably committed. If the worker dies before the grant, the closed pipe makes the wrapper exit without executing the command. A command receives an explicit argument vector, a canonical nonoverlapping project directory, minimal environment and a positive timeout up to 300 seconds. No ambient provider credentials are inherited. Project-directory checks are not a system sandbox; a malicious executable can still access any resources available to its OS user. Use trusted commands only.

`runtime-reconcile` imports a durable result artifact if the worker died before committing the completion transaction. A lost worker with no validated result becomes `uncertain`: it is never automatically repeated because its external command might already have produced side effects. An operator may use `runtime-retry TASK_ID --accept-possible-duplicate-effects` only after independently establishing that retry is appropriate. An uncertain attempt whose durable launch authorization is absent is known never to have received a grant: an explicit retry can proceed even if a Linux container has not reaped the exited waiting wrapper. Once launch authorization was committed, or for the earlier receipt-only protocol with a known PID, the known process group and process must be gone before retrying. This is intentionally conservative, including unreaped process groups after authorization. Legacy unknown-PID attempts remain blocked; the earlier pipe protocol with a missing PID receipt is known not to have granted execution. It creates a new generation, preserving the old attempt and rejecting late writes. A process group may survive worker death; recorded process IDs are evidence, not proof of process identity or sandbox containment. An external process or provider session is not claimed to resume automatically.

Results are persisted atomically with bounded output, an attempt identity and a verified SHA-256. The transactional event outbox has one logical event per task generation and transition kind. Consumers record a stable receipt per event before ACK; reconciliation restores missing ACKs from stored receipts. ACK is acknowledgement of receipt only, not proof that business logic, human approval or an external action succeeded. Separate consumer identifiers have separate receipt state. External effects need their own idempotency contract; this runtime does not promise exactly-once physical side effects.

This is a local execution vertical slice, not yet the full AgentOS orchestration product: authenticated identities and authorization, delegated approval scope, provider session reattachment, worktree provisioning, isolated remote execution, event hooks and independent acceptance are still separate implementation and verification work.

## Preview ledger boundaries

Each project has a unique canonical workspace path. This ledger records assignments but does not create or enforce worktrees, start agents, kill processes, or enforce operating-system isolation. A retry fences writes to the ledger; it cannot stop an already running external process. Dispatch does not launch a process. Event ACK is explicit; reconciliation restores missing initial dispatch events only. An ACK is not proof of execution or human approval. A blocked run can be retried only by an explicit operator action, which is not an approval record. No global worker cap is applied.

The subprocess adapter requires explicit argv, cwd and environment. Codex requires an absolute binary and explicit trust; hooks are not supported. The adapter retains at most one MiB per output stream, raises `subprocess.TimeoutExpired` at the deadline, kills its isolated process group and reaps its direct child. Descendants that create a new session can escape that group. Abrupt parent death can leave descendants running; there is no automatic crash recovery. The legacy adapter is not a complete provider integration; see the separately demonstrated explicit CLI path above. Hook integration is unverified. Diagnostics reports this rather than claiming success. Do not provide credentials to the adapter unless separately authorized.

## Configuration and data

`--data-dir` overrides the state directory; otherwise `XDG_DATA_HOME/agentos` or `~/.local/share/agentos` is used. SQLite uses schema version 2. A version 1 database is upgraded atomically only if its tables, columns, foreign keys and unique indexes match the supported layout; incompatible, unversioned nonempty and newer databases are rejected. Back up before upgrading. Inputs and results may be sensitive: protect the data directory. Export includes only project IDs and run IDs/states, not assignment content or paths. It is not a backup. The release scanner requires caller-supplied markers and cannot establish the absence of unknown secrets.

## Threat model and rollback

The ledger is not a sandbox and assumes a trusted local user and filesystem. It does not defend against a malicious local user, compromised subprocess, symlink races or direct database modification. Make a consistent SQLite backup before upgrading; stop all writers before restoring it. To roll back, stop workers, restore the backup and previous software together. Remove a disposable data directory only after verifying ownership and retention needs.

## Release status

This development branch has a real local execution path; the preview ledger limitations above still apply to legacy commands. Explicit local Codex sessions and resume were demonstrated with existing CLI authentication; automatic provider recovery and hosted runtime behavior are not verified. The owner granted MIT distribution rights; separate publication approval is required. Hosted CI remains untested.

Library callers own each `Store` connection: use `with Store(path) as store:` or call `store.close()` when finished. Closing twice is safe.

## Proposed release procedure

After independent checks, sign off a manifest with the reviewed commit, tree, public refs and artifact digests. Check the exact refs, tree, privacy and provenance before separately approving publication. For dogfooding, GitVerse is the single contribution and PR queue; use an ordinary GitVerse repository for CI because imported mirror CI is unavailable (https://gitverse.ru/docs/cicd/faq/). Publish the same reviewed commit, tree, public ref and artifact digests to GitVerse and GitHub only after approval. Update only the approved main branch by fast-forward; the v0.1.0-preview.1 tag must be new or identical and immutable. Verify both destinations after an authorized release. No mirror, force, deletion or all-ref synchronization is proposed.
