**[English](README.md) | [Русский](README.ru.md)**

# AgentOS — local agent coordination

**Version: 0.3.0.dev1 (development).** AgentOS is a local, CLI-agnostic control plane for explicit task execution. It records work, routes requests to an available model configuration, starts independent worker processes, persists their results, and delivers terminal events through an approved local adapter. Optional local role grants bind a task to its project and authorize execution and delivery. It is not a production remote-agent platform or an authentication service.

## 1. Install (offline)

Get the source from [GitHub](https://github.com/ifox777/AgentOS) or [GitVerse](https://gitverse.ru/ifox777/AgentOS). From a clean checkout of this development candidate (not a stable release), use Python 3.9+ on macOS or Linux:

```sh
scope=$(mktemp -d)
python3 -m venv "$scope/venv"
"$scope/venv/bin/python" -m pip --isolated install --no-index --no-deps .
A="$scope/venv/bin/agentos"
"$A" --version
```

The version should be `0.3.0.dev1`. The PEP 517 backend uses the standard library only. You can also install the wheel built by `PAOS_OUTPUT="$scope/dist" python3 scripts/build.py` using the same offline pip options. See [installation and backup](docs/installation.md) for the source snapshot, standard sdist hook, fixed public file allowlist, and rollback.

## 2. First task — no model or account needed

Continue in the same shell session as step 1: the commands below use the `scope` and `A` variables defined during installation.

```sh
mkdir "$scope/workspace"
task=$("$A" --data-dir "$scope/state" submit demo --workspace "$scope/workspace" \
  --key first -- /bin/echo "Hello from AgentOS" | "$scope/venv/bin/python" -c 'import json,sys; print(json.load(sys.stdin)["id"])')
"$A" --data-dir "$scope/state" supervise --once
"$A" --data-dir "$scope/state" task-status "$task"
"$A" --data-dir "$scope/state" task-result "$task"
"$A" --data-dir "$scope/state" runtime-events --consumer operator
```

Expected: a completed task with return code 0 and `stdout` containing “Hello from AgentOS”. Each task has a durable attempt and generation. Reusing an identical project/key is idempotent; use a new key for new work. This basic example uses an unprotected disposable state directory.

## 3. Optional live Codex demonstration

Use the installed Python environment and an already authenticated official Codex CLI. The example refuses to contact a real provider unless you explicitly add `--use-existing-auth`. It can consume the applicable account quota (three synthetic turns).

```sh
"$scope/venv/bin/python" examples/codex-live-demo.py --codex "$(command -v codex)" --use-existing-auth
# If the Codex JavaScript entrypoint requires Node:
"$scope/venv/bin/python" examples/codex-live-demo.py --codex /absolute/path/to/codex.js \
  --node "$(command -v node)" --use-existing-auth
```

The demo uses separate empty leader and specialist workspaces, synthetic prompts, read-only sandbox, ignored user configuration, disabled memory reads and JSON events. It validates separate newly created session IDs, records and replays the specialist's durable consumer receipt, ACKs it once, and explicitly resumes only the original leader session created by this run. Failures stop without blanket retry. Local temporary state is cleaned after success and preserved on failure; Codex may keep its own new session history. No credentials or user files are supplied by the script; read-only does not guarantee filesystem read isolation. This is explicit script-driven coordination, not automatic Desktop wake or autonomous agent assignment.

## 4. Protected project and event delivery

Follow the [protected end-to-end quickstart](docs/service.md#protected-end-to-end-quickstart): register a local operator/team/role, protect the state, approve exact project scope, configure an explicit session and local adapter, submit a routed task, execute it and deliver its actual result. Restart the service without repeating a recorded success, and revoke the grant to block new work. No provider is needed for this example.

- [Local role grants and authorization](docs/identity.md): the ordinary supervisor/worker checks the active bound grant before execution, and the gate rechecks it before durably authorizing launch. Revocation blocks new authorization, not effects already authorized.
- [Model routing](docs/model-routing.md): stores the catalog, request, first-choice plan and result. Selection is local/offline; the chosen trusted executable can call a provider.
- [Local event service](docs/service.md): the private FIFO is a best-effort wake signal, not the outbox. The service records its receipt before adapter invocation, success before ACK, and reconciles successful delivery after restart without repeating it. Unknown adapter effects require explicit resolution.
- [Team inbox mode](docs/service.md): explicitly bind an existing local session to a receipt-idempotent receiver. Accepted participant results and direct messages wake the same FIFO service; an unavailable receiver leaves the stable receipt unacknowledged for restart or explicit resume.

## 5. Local team: separate worktrees

After installing, run the offline [local team example](docs/localteam.md) from the source checkout:

```sh
"$scope/venv/bin/agentos-team" --help
"$scope/venv/bin/python" examples/local-team-demo.py --git /usr/bin/git
```

This demonstration uses two real harmless local CLI processes in separate Git worktrees, stable participant sessions, an explicitly delivered direct message, receipts, result association and checkpoints. It reopens the participant and cancels pending work before launch. No provider or remote runner is needed. See [local runner](docs/localrunner.md) and [local coordination](docs/localcontrol.md). This is an explicit operator interface, not autonomous delegation or live termination of a running provider.

## Runtime guarantees and important limits

- A worker receives explicit argv, a registered nonoverlapping canonical workspace, minimal ambient environment and a bounded timeout. A persisted process receipt and launch authorization are required before the wrapper releases execution. Lost ungranted wrappers cannot execute; after a grant, potentially active process groups conservatively block retry.
- Results are persisted before finalization and hashed. Reconciliation adopts a valid persisted result, or marks lost work uncertain; it never automatically repeats an external action. A retry is an explicit decision accepting possible duplicate effects and requires a current bound grant in protected state.
- Per-consumer receipts are idempotent. Ordinary consumer ACK reconciliation restores durable receipt acknowledgments; the reserved service consumer requires durable successful delivery before ACK. Neither receipt nor adapter exit proves a remote party read a message.
- The state uses private local SQLite databases, locks and result artifacts under `--data-dir`. Treat inputs and outputs as sensitive. Legacy ledger commands remain distinct from runtime tasks and retain their prior semantics. Backup/restore the full state only with an appropriate consistency procedure.
- Local role labels and UID approval are not remote authentication or a sandbox. The operator and filesystem are trusted. A subprocess can access OS-account resources. Explicit local Git worktree provisioning is supported by LocalRunner; automatic cross-environment provisioning, stronger OS sandboxing and remote runners are not provided. An external provider session is not claimed to recover automatically after a crash.

## Development evidence and roadmap

The previous public development commit [312be767](https://github.com/ifox777/AgentOS/commit/312be7674cc627450810997923dd13384ebecfba) passed hosted CI on [GitHub run 53129407758](https://github.com/ifox777/AgentOS/actions/runs/53129407758) and [GitVerse run 5](https://gitverse.ru/ifox777/AgentOS/cicd/5). This refers to that exact predecessor, not an unverified new candidate. The earlier manually exercised local Codex proof at [00afc744](https://github.com/ifox777/AgentOS/commit/00afc744ea9aab70df44bcad1ed65c5fcaac3860) used CLI 0.180.0 with existing authentication: two distinct read-only synthetic sessions completed, the original leader explicitly resumed, and the delivery receipt stayed stable. The checked-in demo adds reproducibility; its automated tests use an offline fixture, not a provider.

The integrated main commit [d54aa62](https://github.com/ifox777/AgentOS/commit/d54aa629ef1de10f90e5e711ac78e4ac2d0fe5f3) subsequently passed hosted CI on [GitHub run 53136204517](https://github.com/ifox777/AgentOS/actions/runs/53136204517) and [GitVerse run 9](https://gitverse.ru/ifox777/AgentOS/cicd/9). A separate manual test of that installed version used Codex CLI 0.180.0 to review public documentation in two newly created independent read-only sessions. An explicitly configured local adapter received the specialist completion event from the integrated service and resumed the same new leader session. The leader summarized the finding; the durable receipt remained stable, ACK was recorded, and restarting the service did not repeat delivery. There were no pending terminal events after the test. This verifies one local, explicitly bound Codex adapter, not automatic Desktop wake, autonomous delegation, or arbitrary provider switching.

Independent local verification of the v0.3 development candidate `7bab6a5` on Linux passed all 79 tests (Python 3.13.5). Both wheel and source installed offline and ran the local team demonstration outside the checkout (Python 3.12.16). A separate measured run executed 100 actual local tasks across two worktrees in 10 batches of ten, with 100 distinct task IDs, process IDs and receipts, and no lost or duplicate results. Dispatch-to-payload-start latency was p95 1.154 s, maximum 1.315 s in that run. Reopening the state preserved receipt replay and started no fresh processes. This is a staged local test, not 100 simultaneous workers or a distributed throughput benchmark. Python 3.9 grammar was checked, but the interpreter was unavailable for a runtime test. The public main commit [94ab30a](https://github.com/ifox777/AgentOS/commit/94ab30ae32d4f441e549f32ee58b2c5251fce414) passed hosted CI on [GitHub run 53139331197](https://github.com/ifox777/AgentOS/actions/runs/53139331197) and [GitVerse run 12](https://gitverse.ru/ifox777/AgentOS/cicd/12). The verified v0.3 wheel also installed offline on Apple Silicon (arm64, macOS 27.3.1, Python 3.14.5) and passed the two-process local team demonstration outside the source checkout. This Mac test did not repeat the Linux 100-task measurement and made no provider calls. The earlier real Codex proof applies to its exact v0.2 commit.

Run the suite and build locally:

```sh
export PAOS_OUTPUT="$(mktemp -d)"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s tests
python3 scripts/build.py
```

Use Python 3.14 for the development suite (the SQLite leak canary requires 3.13+). Verify the exact candidate independently before publication. Remaining work: durable provider adapters and authenticated external session binding; cross-project autonomous delegation and resource budgets; automatic cross-environment provisioning, remote runners and stronger execution isolation; independent acceptance, remote operations, and provider crash-resume/automatic wake where a real supported facility exists. No feature or release is claimed before its evidence.

MIT licensed. See [contribution guidance](CONTRIBUTING.md) and [security](SECURITY.md).
