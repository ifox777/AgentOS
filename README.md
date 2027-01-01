# AgentOS local kernel

Version 0.1.0rc1 (preview tag v0.1.0-preview.1) is a local task ledger preview for explicit orchestration through a trusted local CLI. Python 3.9 or later; standard library only. This candidate is not yet a production release.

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

## Boundaries

Each project has a unique canonical workspace path. This ledger records assignments but does not create or enforce worktrees, start agents, kill processes, or enforce operating-system isolation. A retry fences writes to the ledger; it cannot stop an already running external process. Dispatch does not launch a process. Event ACK is explicit; reconciliation restores missing initial dispatch events only. An ACK is not proof of execution or human approval. A blocked run can be retried only by an explicit operator action, which is not an approval record. No global worker cap is applied.

The subprocess adapter requires explicit argv, cwd and environment. Codex requires an absolute binary and explicit trust; hooks are not supported. The adapter retains at most one MiB per output stream, raises `subprocess.TimeoutExpired` at the deadline, kills its isolated process group and reaps its direct child. Descendants that create a new session can escape that group. Abrupt parent death can leave descendants running; there is no automatic crash recovery. External provider functionality and hook integration are unverified. Diagnostics reports this rather than claiming success. Do not provide credentials to the adapter unless separately authorized.

## Configuration and data

`--data-dir` overrides the state directory; otherwise `XDG_DATA_HOME/agentos` or `~/.local/share/agentos` is used. SQLite uses schema version 2. A version 1 database is upgraded atomically only if its tables, columns, foreign keys and unique indexes match the supported layout; incompatible, unversioned nonempty and newer databases are rejected. Back up before upgrading. Inputs and results may be sensitive: protect the data directory. Export includes only project IDs and run IDs/states, not assignment content or paths. It is not a backup. The release scanner requires caller-supplied markers and cannot establish the absence of unknown secrets.

## Threat model and rollback

The ledger is not a sandbox and assumes a trusted local user and filesystem. It does not defend against a malicious local user, compromised subprocess, symlink races or direct database modification. Make a consistent SQLite backup before upgrading; stop all writers before restoring it. To roll back, stop workers, restore the backup and previous software together. Remove a disposable data directory only after verifying ownership and retention needs.

## Release status

No external service, provider, CI run, security audit, or publication has been verified. The owner granted MIT distribution rights; separate publication approval is required. Hosted CI remains untested.

Library callers own each `Store` connection: use `with Store(path) as store:` or call `store.close()` when finished. Closing twice is safe.

## Proposed release procedure

After independent checks, sign off a manifest with the reviewed commit, tree, public refs and artifact digests. Check the exact refs, tree, privacy and provenance before separately approving publication. For dogfooding, GitVerse is the single contribution and PR queue; use an ordinary GitVerse repository for CI because imported mirror CI is unavailable (https://gitverse.ru/docs/cicd/faq/). Publish the same reviewed commit, tree, public ref and artifact digests to GitVerse and GitHub only after approval. Update only the approved main branch by fast-forward; the v0.1.0-preview.1 tag must be new or identical and immutable. Verify both destinations after an authorized release. No mirror, force, deletion or all-ref synchronization is proposed.
