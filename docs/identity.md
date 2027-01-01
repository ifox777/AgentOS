# Local authorization profile

The default profile is legacy and unprotected. Its identity labels are organizational metadata, not authentication or project membership. Opt in before submitting work:

```sh
agentos --data-dir "$scope/state" init
agentos --data-dir "$scope/state" user-add operator
agentos --data-dir "$scope/state" team-add local --owner operator
agentos --data-dir "$scope/state" role-add developer --team local
agentos --data-dir "$scope/state" authority-protect
agentos --data-dir "$scope/state" authority-grant --project example --team local --role developer
```

The operator approves the current POSIX UID for the exact project, team, and role. Repeating the same grant is idempotent. `authority-revoke` takes the same arguments and removes that approval. A later grant creates a new approval: work bound to the old approval stays denied. Create a new task key for newly approved work.

Protected routed submissions require a current grant before creating a runtime task. A separate durable task-to-grant binding is recorded. A crash between task creation and binding leaves an unstartable task until the same routed submission is retried while the original grant remains active. Direct CLI `submit` is refused in a protected profile; library callers can still register an unbound task but the supervisor and worker will not start it. A denied claimed task is visible with `blocked_reason: local_approval_required`, and the supervisor skips denied worker launches. Deleting the authority database while the protection marker exists fails closed. Retain the entire private data directory when backing up or restoring.

The ordinary supervisor and worker enforce the current bound approval, including a recheck at the durable launch authorization before the subprocess gate can release. Revocation and launch authorization serialize through the authority database. Revocation prevents new authorization, but does not stop actions that were already authorized. Explicit retries also require the original current bound grant. The local service separately checks the current terminal generation and its bound approval before recording delivery intent; that check cannot authorize task execution.

This mechanism trusts the local OS account and private filesystem. Processes using the same account can act as the same principal and modify approvals, and privileged users can bypass filesystem protections. It provides no remote identity, provider authentication, multi-user isolation, or cryptographic authorization. Use a separate data directory for each trust boundary. The standalone `python -m agentos.authority` commands remain available for compatibility.
