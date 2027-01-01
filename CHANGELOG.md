# Changelog

## Unreleased

Consolidate GitHub and GitVerse CI into one workflow, select an explicit Python runtime, use isolated build output, and close test-owned database connections.

## v0.1.0-preview.1 (0.1.0rc1)

Initial local ledger and CLI preview, offline packaging, privacy checks and explicit SQLite connection ownership. Provider, hooks and hosted CI remain unverified.

## Unreleased

- Added a POSIX local supervisor and worker runtime with persisted launch receipts, result recovery, generation fencing and per-consumer ACK reconciliation; preview ledger commands remain unchanged.
- Gate execution on a committed process receipt; close the launch gap on parent death and reject linked or insecure runtime files.

- Add an optional operator-consented Codex CLI demo with two new synthetic sessions, durable receipt/ACK, and explicit resume of the newly created leader. Offline fixture tests do not contact a provider.

- Record durable launch authorization separately from the process receipt, so an ungranted orphan wrapper can be safely retried by explicit operator action even on non-reaping Linux container PID 1; retain conservative liveness checks after authorization.

- Integrate opt-in local role grants, guarded launch authorization, terminal-event delivery service with durable receipt and success-before-ACK recovery, and a dependency-free PEP 517 build backend. Include equivalent English and Russian onboarding.

- Add local participant sessions, explicit trusted worktree slots, direct message receipts, checkpoint/result associations, and an installed local-team command surface with an offline two-process demonstration.

- Add idempotent local task cancellation requests, worker-confirmed child exit receipts, preservation of persisted normal completion, and terminal cancellation delivery through the existing durable receipt service.

- Route accepted participant results to the existing manager inbox and add opt-in FIFO-driven team inbox delivery using stable LocalControl receipts, explicit receiver ACK and restart replay.
