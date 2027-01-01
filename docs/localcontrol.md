# Local session and team coordination

`agentos.localcontrol` is an additive local SQLite coordination layer over
the existing `Runtime`, `Authority` and delivery service. It does not run
a separate supervisor, install hooks, call a model or automatically resume
a provider. It shares the Runtime database transaction for its metadata and
references existing task, attempt, terminal event and result identities.

## Trusted operator or adapter API

```python
from agentos.localcontrol import LocalControl, WorkRef

# data_dir: explicit private local AgentOS state directory.
with LocalControl(data_dir) as control:
    lead = control.open_session(
        "demo", "builders", "lead", "manager", "lead-profile:v1", trusted=True
    )
    worker = control.open_session(
        "demo", "builders", "worker-a", "developer", "developer-profile:v1",
        manager=lead["id"], trusted=True
    )
    message = control.send_message(worker["id"], "clarification-1", "Update the README")
    receipt = control.consume(worker["id"], message["seq"])
    # The caller delivers the text to that existing participant; only after
    # a confirmed handoff, acknowledge its durable receipt.
    control.ack(worker["id"], message["seq"], receipt["receipt"])

    # An existing approved Runtime status returned by Coordinator or LocalRunner:
    work = WorkRef.from_status(task_status)
    control.bind_task(worker["id"], "bind-task-1", work)
    # After the caller runs the task through the existing Runtime supervisor:
    finished = control.record_result(worker["id"], "result-task-1", work)
    control.checkpoint(
        worker["id"], "checkpoint-1", summary="README updated",
        next_step="Review the result", work=work, through=finished["seq"]
    )
```

Local session identity is stable across process restarts and distinct from
task, attempt and provider session identity. Participants are unique by
project, team and participant name. Their role, trusted profile reference
and manager relationship are immutable. Reopening the exact same participant
returns the same ID; conflicting metadata is rejected. Managers must already
exist in the same project/team. Profile references are approved by the local
operator; they are labels, not secrets, provider configurations or a separate
identity system. `valid(project, role, session)` implements the existing
registry's SessionRegistry protocol.

A logical team project can use a separate Runtime slot per participant. Register an explicit trusted slot with `register_slot(session_id, slot, trusted=True)`; the slot must be in the logical project namespace, uniquely assigned to that participant, and separately approved for the exact team and role. This binding is durable and never creates authority grants. Existing same-project tasks retain their semantics.

In protected mode the caller must first register the appropriate project/team/
role grants with the existing Authority. Bind work after the existing
Coordinator or runner has bound the exact approved Runtime task. LocalControl
uses that authority and does not create an approval for an unbound protected
task. It doesn't submit, start, retry, stop or cancel a task. Deployment
remains same-account local trust; neither a string identity nor the trusted
profile flag is remote authentication or process isolation.

## Event and result semantics

* `events(session_id, after=0, limit=100)` returns a stable, increasing local
  coordination sequence; `after` is exclusive. A cursor can skip sequences
  belonging to other sessions. `pending_messages` selects unacknowledged direct
  messages. Read access is for the local trusted operator/adapter.
* Each mutating event accepts a request key scoped to session and event kind.
  Repeating identical input yields the original event, changed input is a
  conflict. The caller should keep deterministic keys per task generation.
* `consume(session_id, seq)` creates a durable recipient receipt. `ack` requires
  that exact receipt, and replay is idempotent. Persisting the receipt is not
  proof of an external handoff; the caller must not ACK before the effect is
  known. The layer never automatically repeats an ambiguous delivery. It is
  separate from the existing runtime outbox and never ACKs runtime events.
* `link_provider(session_id, key, adapter, provider_session)` records an
  explicitly observed provider identifier as metadata. Scope adapter names
  to the relevant provider environment. This is not a provider process or
  session-resume guarantee.
* A Runtime task is owned by one participant, with one recorded association
  per exact attempt/generation; a participant can own multiple tasks. After
  an explicit Runtime retry, bind the newly returned version with a new key.
  Old versions remain inspectable via `tasks` but stale references cannot
  checkpoint or associate another result. No task or team concurrency cap
  is introduced.
* `record_result` verifies Runtime's current, finalized result and links its
  terminal event and content hash. It does not copy or replace result
  payloads. Read result bytes via the existing Runtime result API; historical
  associations remain metadata after a newer version is submitted.
* `checkpoint` stores a structured summary, next step, optional artifact
  names/digests, an observed session event cursor, and optionally the current
  work reference. `latest_checkpoint` reads the last checkpoint without
  erasing earlier checkpoints. Artifacts are references supplied by the
  trusted caller, not files verified by LocalControl.

LocalControl uses SQLite on a trusted local filesystem. It does not provide
a transport, distributed lease, provider discovery, cross-account isolation,
automatic Desktop wake, or distributed execution.

## Resource lifecycle boundary

A task/attempt lease describes only the execution of that task. It is not
the lifetime of a long-lived service, stand, or environment that an operator
explicitly requests. A completed task must not automatically imply a requested
service should be stopped. Future integration should model independently
owned resources, with explicit start, status, hand-off and stop, and a bounded
resource-specific policy and authorization. LocalControl does not provision
these resources or grant continuing permission by retaining a session.
