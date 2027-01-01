# Local resume service

This opt-in POSIX service consumes terminal runtime events from the local SQLite outbox. It does not start a provider, identify a person, install a system daemon, or automatically reopen a chat. A local operator explicitly binds one session and an executable adapter; the adapter is responsible for performing the intended resume and returning zero only after its own successful handoff. Its arguments are passed directly without a shell. Only complete argument tokens `{session}`, `{event}`, `{task}`, `{generation}` and `{receipt}` are substituted. The receipt is the stable consumer receipt recorded before invocation; the generation is the terminal event's generation. The session value is a local recorded identifier, not authentication.


Terminal cancellation events also use the existing durable consumer receipt
and ACK path. An adapter must inspect the event generation, current
`task-status`, and `result_hash` before querying `task-result`: a
pending cancellation has no subprocess artifact. Active cancellation may
have a worker-confirmed direct child exit receipt, but neither a cancellation
event nor an adapter ACK proves that an external provider or service stopped.
The example below intentionally accepts successful completion only.

Example with a deliberately harmless local adapter:

```sh
agentos --data-dir /private/path/agentos service-configure --session synthetic-session --approve-local-binding -- /absolute/path/to/adapter '{session}' '{event}' '{task}'
agentos --data-dir /private/path/agentos service-start
agentos --data-dir /private/path/agentos service-status
agentos --data-dir /private/path/agentos service-resume
agentos --data-dir /private/path/agentos service-stop
```

## Existing team inbox binding

The same FIFO service can explicitly bind a LocalControl session instead of
the Runtime terminal stream. The operator chooses an existing session and
a trusted, **receipt-idempotent** local adapter:

```sh
agentos --data-dir STATE service-configure --session LEADER_SESSION --team-inbox --approve-local-binding -- /absolute/path/to/adapter '{session}' '{seq}' '{receipt}'
agentos --data-dir STATE service-start
```

The adapter receives only a session ID, sequence and stable receipt, not
executable message text. Read the corresponding event in
`agentos-team --data-dir STATE inbox LEADER_SESSION`. The receiver must
persist/deduplicate its logical effect using the supplied receipt first,
then explicitly acknowledge it:

```sh
agentos-team --data-dir STATE ack LEADER_SESSION SEQUENCE RECEIPT
```

Exit zero alone is not an ACK. Failure, timeout, or missing ACK leaves the
same event pending; subsequent events wait behind it. The next post-commit
FIFO notification, explicit `service-resume`, or service startup retries
the same receipt, not a new message. No polling loop or second journal is
introduced. A crash after a receiver effect but before ACK can invoke the
receiver again, so exactly-once logical processing depends on its durable
deduplication contract. Never configure a receiver that performs irreversible
effects on each invocation.

A participant's accepted `record-result` atomically writes a
`participant_result` inbox event addressed to its existing direct manager,
with the source event, sender, exact work generation/attempt, runtime event
and result hash; no copied result body or new session. Ordinary explicitly
addressed messages share the same inbox. The receiver can verify the exact
version before interpreting a historical result. No automatic replay of
old records occurs unless an identical result association is re-submitted.
A single service binding selects **either** Runtime terminal delivery or
one LocalControl inbox. Stop the service before changing a team binding. Reconfiguration is explicit; it does not process
other sessions, start a model, or grant roles. Existing session authority
still applies.

## Protected end-to-end quickstart

Use the Python environment from [installation](installation.md) and its installed CLI. From the source checkout, set the executable paths, choose the example routing inputs and create fresh state. The adapter below reads the actual completed result, verifies the event generation, and writes a local synthetic delivery record. It does not invoke a provider.

```sh
scope=$(mktemp -d)
mkdir "$scope/workspace"
A=/tmp/agentos-venv/bin/agentos
PY=/tmp/agentos-venv/bin/python
catalog="$PWD/examples/routing-catalog.json"
request="$PWD/examples/routing-request.json"
cat > "$scope/adapter.py" <<'PY'
import json, subprocess, sys
cli, state, log, session, event, task, receipt, generation = sys.argv[1:]
status = json.loads(subprocess.check_output([cli, "--data-dir", state, "task-status", task]))
if status["generation"] != int(generation) or status["state"] != "completed":
    raise SystemExit(1)
result = json.loads(subprocess.check_output([cli, "--data-dir", state, "task-result", task]))
if result["generation"] != int(generation):
    raise SystemExit(1)
with open(log, "a") as out:
    out.write(json.dumps({"session": session, "event": event, "receipt": receipt,
                          "task": task, "stdout": result["stdout"]}) + "\n")
PY
"$A" --data-dir "$scope/state" init
"$A" --data-dir "$scope/state" user-add operator
"$A" --data-dir "$scope/state" team-add local --owner operator
"$A" --data-dir "$scope/state" role-add developer --team local
"$A" --data-dir "$scope/state" authority-protect
"$A" --data-dir "$scope/state" authority-grant --project demo --team local --role developer
"$A" --data-dir "$scope/state" service-configure --session synthetic-leader --approve-local-binding -- \
  "$PY" "$scope/adapter.py" "$A" "$scope/state" "$scope/delivery.jsonl" \
  '{session}' '{event}' '{task}' '{receipt}' '{generation}'
"$A" --data-dir "$scope/state" service-start
"$A" --data-dir "$scope/state" route-submit demo --workspace "$scope/workspace" --key first \
  --catalog "$catalog" --request "$request" --team local --role developer -- /bin/echo "hello from an approved worker"
"$A" --data-dir "$scope/state" supervise --once
"$A" --data-dir "$scope/state" service-status
```

Wait until the terminal delivery has state `success`; then inspect `cat "$scope/delivery.jsonl"`. The recorded output and receipt identify the delivered result, without a model call. Stop the service and verify it stopped; start it again to recover pending delivery state without repeating successful adapter work:

```sh
"$A" --data-dir "$scope/state" service-stop
"$A" --data-dir "$scope/state" service-status
# After status reports running=false:
"$A" --data-dir "$scope/state" service-start
"$A" --data-dir "$scope/state" authority-revoke --project demo --team local --role developer
# A new route-submit with key second and this old role grant is denied.
"$A" --data-dir "$scope/state" service-stop
"$A" --data-dir "$scope/state" service-status
```

The example intentionally returns nonzero for failed or uncertain task events, which the service records as an unknown adapter outcome. A zero exit is only an acknowledged local adapter effect. Do not retry unknown outcomes until independently resolving whether the adapter already acted.

The runtime invokes the notification hook only after an event transaction commits. The private FIFO is a best-effort wakeup, not the queue: every startup scans the durable outbox. Stop sends a local signal and may finish an in-flight adapter before exiting; verify stopped with status. Resume wakes an already running service for another scan. Startup and resume do not launch task workers; use the existing supervisor for that. A service lock prevents concurrent consumers.

The service records a consumer receipt before invoking the adapter. A zero exit is recorded before ACK. Startup repairs a missing ACK for a recorded success without calling the adapter again. Nonzero exit, timeout, lost service process or an invocation error is treated as an unknown effect and is never automatically repeated. Inspect `service-status` and independently determine what happened, then explicitly record `service-resolve EVENT --outcome succeeded` or `--outcome retry`. Retry can duplicate an effect; use only after resolving that risk. A missing binding or approval is visible as denied; configuring an approved binding permits a fresh scan. In a protected profile, service delivery independently checks that the terminal event generation is still current, the task's bound role grant is active and the local binding is approved. Revocation blocks new delivery authorization; it does not cancel already authorized adapter effects. The general runtime reconciliation cannot ACK a service receipt before recorded success. A locally bound UID is a same-account trust boundary and cannot protect against another process with the same account privileges.

Checkpoint is the highest successful terminal event row and is informational; correctness comes from per-event receipts and delivery state. Uncertain task events are reported as terminal signals and do not authorize a task retry. Database and FIFO belong to the explicit data directory. This relies on a local filesystem, private ownership and normal SQLite durability; no network filesystem guarantees are made. Adapter success means its process returned zero, not that any remote party read or acknowledged a message. The adapter runs in a private local `service-work/` directory and does not inherit ambient credentials; it can receive an explicit state path and read results through `agentos task-result TASK_ID`. Check the task generation against the supplied event generation before using a result; an uncertain task may not have a finalized result.

To roll back, stop the service and verify status, remove the opt-in configuration and service tables only from a backed-up disposable data directory, and restore the previous application version. Do not remove pending receipts or state while an external effect is unresolved. Existing runtime event and receipt tables remain the outbox; no automatic deletion is performed.
