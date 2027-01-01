# Offline installation and first local task

This guide applies to the 0.3.0.dev1 baseline on POSIX with Python 3.9 or later and pip available in a virtual environment. No network or provider account is needed. The local process runs with your OS permissions; use only commands and workspaces you trust.

From a clean source checkout, choose paths outside the checkout:

```sh
python3 -m venv /tmp/agentos-venv
/tmp/agentos-venv/bin/python -m pip --isolated install --no-index --no-deps .
/tmp/agentos-venv/bin/agentos --version
```

The PEP 517 backend uses only the Python standard library. Alternatively build the wheel and source candidate with `PAOS_OUTPUT=/tmp/agentos-dist python3 scripts/build.py`, then install `/tmp/agentos-dist/agentos_local-0.3.0.dev1-py3-none-any.whl` using `pip --isolated install --no-index --no-deps <wheel>`. These commands do not fetch dependencies. `candidate.tar.gz` is a deterministic source snapshot. The dependency-free PEP 517 backend also supports a standard source-distribution hook; a frontend can build the versioned sdist without fetching build requirements. The allowlisted source file modes are deterministic rather than inherited from the checkout. Source and wheel use a fixed explicit allowlist in `scripts/build.py`; a new module, guide, or test must be added to it deliberately and reviewed before it can appear in the distribution.

## First task

Create two distinct, private, disposable directories, neither inside the other. The example runs the local Python interpreter to print a fixed word; it does not call a model. Run from outside the source checkout:

```sh
mkdir -m 700 /tmp/agentos-state /tmp/agentos-work
/tmp/agentos-venv/bin/agentos --data-dir /tmp/agentos-state submit demo --workspace /tmp/agentos-work --key first -- /tmp/agentos-venv/bin/python -c 'print("hello")'
/tmp/agentos-venv/bin/agentos --data-dir /tmp/agentos-state supervise --once
```

Save the `id` from the submit JSON as `TASK_ID`; then run:

```sh
/tmp/agentos-venv/bin/agentos --data-dir /tmp/agentos-state task-status "$TASK_ID"
/tmp/agentos-venv/bin/agentos --data-dir /tmp/agentos-state task-result "$TASK_ID"
/tmp/agentos-venv/bin/agentos --data-dir /tmp/agentos-state runtime-events --consumer demo
```

Use a new key for a new task. A repeated key refers to the same task only when its input matches. The supervisor executes explicit argv locally, and result output can contain sensitive data. This example does not configure a provider or prove provider integration.

## Data and schemas

`--data-dir` selects the state root for every command; otherwise it is `$XDG_DATA_HOME/agentos`, or `~/.local/share/agentos` if `XDG_DATA_HOME` is unset. Use an absolute XDG path. Local SQLite files and runtime result files are not encrypted. Runtime creates a private state root, `results/`, `locks/`, and `runtime.sqlite3` (plus transient SQLite WAL/SHM files). It stores projects, tasks, attempts, events and per-consumer receipts; runtime `PRAGMA user_version` is 2. Ledger commands use `ledger.sqlite3`: projects, runs, attempts and events, also version 2. `init` and identity/routing commands additionally create `coordinator.sqlite3`, holding identities and routed inputs, with no explicit schema version in this baseline. The separate registry API uses the database path supplied by its caller. Protected profiles also contain the authority marker and authority database; the service's binding, deliveries and checkpoint are in runtime.sqlite3, with a private notification FIFO and lock. Do not mix these databases or treat JSON export as a full backup.

On open, empty version 0 databases are initialized. Ledger accepts version 1 only when its expected schema matches; runtime upgrades the supported version 1 attempts table with a launch gate. Both reject unsupported versions; no general migration framework or downgrade is provided. Coordinator tables are created if absent and have no documented upgrade protocol.

## Backup and rollback

Stop the service and supervisors and wait for workers to finish before changing versions or copying state. Back up the entire state directory, including results and databases, to a private location; a live filesystem copy of SQLite/WAL is not a consistent backup. Retain the previous wheel and its matching backup. Test restoration in a separate directory before upgrading. For rollback, stop processes, reinstall the previous wheel in the virtual environment and restore its matching full state backup; newer schemas may not open in older code. Preserve the newer state separately for investigation. The runtime can report uncertain subprocess effects after interruption; do not retry an uncertain task until you have checked its external effects.
