**[English](README.md) | [Русский](README.ru.md)**

# AgentOS — local agent coordination

**Version 0.2.0.dev1 (development).** AgentOS is a local, CLI-agnostic control plane for explicit task execution. It records work, selects a model configuration, starts independent worker processes, persists their results and records per-consumer event receipts. It is not a production distributed agent platform.

## 1. Install

Clone or download the source from [GitHub](https://github.com/ifox777/AgentOS) or [GitVerse](https://gitverse.ru/ifox777/AgentOS). From a clean checkout, use Python 3.9+ on macOS or Linux:

```sh
scope=$(mktemp -d)
export PAOS_OUTPUT="$scope/dist"
export PYTHONDONTWRITEBYTECODE=1
python3 scripts/build.py
python3 -m venv "$scope/venv"
"$scope/venv/bin/python" -m pip --isolated install --no-index --no-deps "$PAOS_OUTPUT/agentos_local-0.2.0.dev1-py3-none-any.whl"
A="$scope/venv/bin/agentos"
"$A" --version
```

Expected version: `0.2.0.dev1`. Build and installation use the standard library and existing pip; no dependency download or provider account is required. This version installs from a wheel, not directly from the checkout using pip. The source snapshot has an explicit fixed allowlist; the Russian README is available in the repository.

## 2. First task — no model or account needed

```sh
mkdir "$scope/workspace"
task=$("$A" --data-dir "$scope/state" submit demo --workspace "$scope/workspace" \
  --key first -- /bin/echo "Hello from AgentOS" | "$scope/venv/bin/python" -c 'import json,sys; print(json.load(sys.stdin)["id"])')
"$A" --data-dir "$scope/state" supervise --once
"$A" --data-dir "$scope/state" task-status "$task"
"$A" --data-dir "$scope/state" task-result "$task"
"$A" --data-dir "$scope/state" runtime-events --consumer operator
```

Expected: a completed task, return code zero and stdout containing “Hello from AgentOS”. Each task has a durable attempt and generation. Reusing the same project/key with identical input is idempotent; use a different key for new work.

## 3. Routed local execution

Use the installed CLI from the same checkout:

```sh
"$A" --data-dir "$scope/state" init
"$A" --data-dir "$scope/state" user-add operator
"$A" --data-dir "$scope/state" team-add demo --owner operator
"$A" --data-dir "$scope/state" role-add developer --team demo
"$A" --data-dir "$scope/state" route-submit demo --workspace "$scope/workspace" \
  --key routed --team demo --role developer --catalog examples/routing-catalog.json \
  --request examples/routing-request.json -- /bin/echo '{provider}' '{model}' '{effort}'
"$A" --data-dir "$scope/state" route-show demo --key routed
"$A" --data-dir "$scope/state" supervise --once
```

Use the task ID from the route submission with `task-result TASK_ID`. List events using `runtime-events --consumer operator`; for a returned event ID, use `runtime-consume EVENT_ID --consumer operator` and `runtime-ack EVENT_ID --consumer operator`. These subcommands take the same state directory.

The router stores the catalog, request, deterministic plan and selected labels. This is offline first-choice routing, not autonomous provider retry. User/team/role entries are organizational labels, not authenticated identities or authorization grants. See [model routing](docs/model-routing.md).

## 4. Optional live Codex demonstration

Use the installed Python environment and an already authenticated official Codex CLI. The example refuses real execution unless you explicitly add `--use-existing-auth`. Three synthetic turns can consume your account quota.

```sh
"$scope/venv/bin/python" examples/codex-live-demo.py --codex "$(command -v codex)" --use-existing-auth
# If the JavaScript entrypoint requires Node:
"$scope/venv/bin/python" examples/codex-live-demo.py --codex /absolute/path/to/codex.js \
  --node "$(command -v node)" --use-existing-auth
```

The example creates disposable separate leader and specialist workspaces, uses synthetic prompts, read-only sandbox, ignored user configuration, disabled memory reads and JSON events. It verifies distinct new session IDs, stable specialist event receipt replay and a single ACK, then explicitly resumes only the original leader created by this run. Failures stop without blanket retry. Local temporary state is cleaned after success and preserved on failure; Codex may retain its own new session history. No credentials or user files are supplied; read-only does not guarantee filesystem read isolation. This is script-driven coordination, not automatic Desktop wake or autonomous agent assignment.

## Runtime guarantees and important limits

- A worker receives explicit argv, a registered nonoverlapping canonical workspace, minimal ambient environment and a bounded timeout. A persisted process receipt and launch authorization are required before the wrapper releases execution. Lost ungranted wrappers cannot execute; after a grant, potentially active process groups conservatively block retry.
- Results are persisted before finalization and hashed. `runtime-reconcile` adopts a valid persisted result or marks lost work uncertain. `runtime-retry TASK_ID --accept-possible-duplicate-effects` is an explicit decision; never retry uncertain effects blindly.
- Per-consumer receipts are idempotent; reconciliation restores missing ACKs from stored receipts. ACK is acknowledgement of receipt, not proof of external execution or human approval.
- The state uses private local SQLite databases, locks and result artifacts under `--data-dir` (default: `$XDG_DATA_HOME/agentos` or `~/.local/share/agentos`). Treat inputs and outputs as sensitive. Legacy ledger commands remain distinct from runtime tasks and retain their prior semantics. Stop writers and back up the full state consistently before upgrades; restore the corresponding software version and backup together.
- The registry labels, workspace checks and local process wrapper are not remote authentication or a sandbox. The operator and filesystem are trusted. A subprocess has the OS account's resources, and stronger isolation and worktree provisioning are not provided. Automatic external provider crash-resume is not demonstrated.

## Evidence and roadmap

The development commit [312be767](https://github.com/ifox777/AgentOS/commit/312be7674cc627450810997923dd13384ebecfba) passed hosted CI on [GitHub run 53129407758](https://github.com/ifox777/AgentOS/actions/runs/53129407758) and [GitVerse run 5](https://gitverse.ru/ifox777/AgentOS/cicd/5). These results apply to the exact tested commit. Earlier manual Codex proof at [00afc744](https://github.com/ifox777/AgentOS/commit/00afc744ea9aab70df44bcad1ed65c5fcaac3860) used CLI 0.180.0 with existing authentication: two separate read-only synthetic sessions completed, the original leader explicitly resumed, and the delivery receipt stayed stable. The checked-in demo adds reproducibility; its automated tests use an offline fixture.

Run the suite and build locally:

```sh
export PAOS_OUTPUT="$(mktemp -d)"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s tests
python3 scripts/build.py
```

Use Python 3.14 for the development suite (the SQLite leak canary requires 3.13+). Both hosts use the same CI workflow. Remaining work includes authenticated identities and role grants, durable event-driven provider adapters and session binding, autonomous cross-project delegation and resource budgets, worktree/remote-runner provisioning, stronger isolation and independent acceptance. No production release is claimed.

MIT licensed. See [contribution guidance](CONTRIBUTING.md) and [security](SECURITY.md).
