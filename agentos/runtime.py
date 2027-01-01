"""Durable local execution runtime. POSIX only; trusted operator and filesystem."""
import contextlib
import fcntl
import hashlib
import json
import os
import signal
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from .adapters import ProcessCancelled, ProcessRequest, run


SCHEMA = """
CREATE TABLE projects(id TEXT PRIMARY KEY, workspace TEXT NOT NULL UNIQUE);
CREATE TABLE tasks(
 id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), key TEXT NOT NULL,
 argv TEXT NOT NULL, timeout REAL NOT NULL, generation INTEGER NOT NULL,
 state TEXT NOT NULL, UNIQUE(project,key)
);
CREATE TABLE attempts(
 id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), generation INTEGER NOT NULL,
 state TEXT NOT NULL, worker_pid INTEGER, process_pid INTEGER, result_hash TEXT,
 launch_gate INTEGER NOT NULL DEFAULT 0,
 UNIQUE(task,generation)
);
CREATE TABLE events(
 id TEXT PRIMARY KEY, task TEXT NOT NULL REFERENCES tasks(id), generation INTEGER NOT NULL,
 kind TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(task,generation,kind)
);
CREATE TABLE receipts(
 event TEXT NOT NULL REFERENCES events(id), consumer TEXT NOT NULL, receipt TEXT NOT NULL,
 acked INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(event,consumer)
);
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def check_private(info, is_directory=False, single_link=False):
    kind = stat.S_ISDIR if is_directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("runtime path must be private, owned and of the expected type")
    if single_link and info.st_nlink != 1:
        raise ValueError("runtime file has unexpected hard links")


def check_sqlite_sidecars(db_path):
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(db_path) + suffix)
        try:
            info = sidecar.lstat()
        except FileNotFoundError:
            continue
        check_private(info)
        # SQLite's last connection may unlink a sidecar concurrently with
        # lstat. A zero-link inode is a removed entry, not a hard-linked file.
        # Revalidate the pathname once; a replacement must pass all checks.
        if info.st_nlink == 0:
            try:
                info = sidecar.lstat()
            except FileNotFoundError:
                continue
        check_private(info, single_link=True)


_SQLITE_OPEN_LOCK = threading.Lock()


def connect_private_sqlite(path, *, create=False, exclusive=False, **kwargs):
    # Serialize only database creation/open within this process. No raw fd
    # may remain open while another local connection begins using a new file.
    with _SQLITE_OPEN_LOCK:
        return _connect_private_sqlite(path, create=create, exclusive=exclusive, **kwargs)


def _connect_private_sqlite(path, *, create=False, exclusive=False, **kwargs):
    # Do not open/close a raw descriptor on an existing SQLite inode:
    # POSIX close() can release SQLite's locks on every fd in this process.
    # See https://sqlite.org/howtocorrupt.html#_posix_advisory_locks_canceled_by_a_separate_thread_doing_close_
    path = Path(path).absolute()
    try:
        info = path.lstat()
    except FileNotFoundError:
        if not create:
            raise
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        except FileExistsError:
            if exclusive:
                raise
            # Another process created the database; validate without opening.
            info = path.lstat()
        else:
            try:
                created = os.fstat(fd)
                check_private(created, single_link=True)
            finally:
                # The file was newly created, before our SQLite connection.
                os.close(fd)
            info = path.lstat()
            if (info.st_dev, info.st_ino) != (created.st_dev, created.st_ino):
                raise ValueError("runtime database changed during creation")
    else:
        if exclusive:
            raise FileExistsError("runtime database already exists")
    check_private(info, single_link=True)
    check_sqlite_sidecars(path)
    # Never let SQLite create a replacement if the validated path disappears.
    db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, **kwargs)
    try:
        current = path.lstat()
        check_private(current, single_link=True)
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
            raise ValueError("runtime database changed during open")
        return db
    except BaseException:
        db.close()
        raise


def directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    check_private(path.lstat(), is_directory=True)
    return path


def private_open(path, flags, single_link=True):
    try:
        check_private(path.lstat(), single_link=single_link)
    except FileNotFoundError:
        if not flags & os.O_CREAT:
            raise
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        actual = os.fstat(fd)
        current = path.lstat()
        check_private(actual, single_link=single_link)
        check_private(current, single_link=single_link)
        if (actual.st_dev, actual.st_ino) != (current.st_dev, current.st_ino):
            raise ValueError("runtime path changed during open")
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_private_result(path):
    # Atomic publication briefly uses a second hard link in the same private
    # directory. Results are read-only and validated by identity and hash.
    fd = private_open(path, os.O_RDONLY, single_link=False)
    with os.fdopen(fd, "rb") as stream:
        limit = 16 * 1024 * 1024
        if os.fstat(stream.fileno()).st_size > limit:
            raise ValueError("oversized result")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("oversized result")
        return data


class Runtime:
    def __init__(self, path):
        supplied = Path(path).absolute()
        if not supplied.name:
            raise ValueError("runtime directory must be explicit")
        # Canonicalize the parent (e.g. /tmp on macOS), never the state leaf.
        # Reject static links for state, child directories, DB and SQLite sidecars.
        self.root = directory(supplied.parent.resolve() / supplied.name)
        self.results = directory(self.root / "results")
        self.locks = directory(self.root / "locks")
        db_path = self.root / "runtime.sqlite3"
        self.db = connect_private_sqlite(db_path, create=True, timeout=10, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            # Full durability for a local disk, not a network filesystem.
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            with self.transaction():
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                        raise ValueError("unversioned nonempty runtime database")
                    for statement in SCHEMA.split(";"):
                        if statement.strip():
                            self.db.execute(statement)
                    self.db.execute("PRAGMA user_version=2")
                elif version == 1:
                    names = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if names != {'projects', 'tasks', 'attempts', 'events', 'receipts'}:
                        raise ValueError("incompatible runtime schema")
                    # Old attempts have no proof of a launch gate. Keep
                    # their unknown-PID state conservatively blocked.
                    columns = [row[1] for row in self.db.execute("PRAGMA table_info(attempts)")]
                    if columns != ["id", "task", "generation", "state", "worker_pid", "process_pid", "result_hash"]:
                        raise ValueError("incompatible runtime schema")
                    self.db.execute("ALTER TABLE attempts ADD COLUMN launch_gate INTEGER NOT NULL DEFAULT 0")
                    self.db.execute("PRAGMA user_version=2")
                elif version != 2:
                    raise ValueError("unsupported runtime schema")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    @contextlib.contextmanager
    def transaction(self):
        self._event_pending = False
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
            # Best-effort notification follows commit; startup scans the durable outbox.
            try:
                if not self._event_pending:
                    return
                fd = os.open(self.root / "service.fifo", os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                        raise ValueError("unsafe notification FIFO")
                    os.write(fd, b"w")
                finally:
                    os.close(fd)
            except (OSError, ValueError):
                pass
        except BaseException:
            self.db.rollback()
            raise

    def event(self, task, generation, kind, payload):
        inserted = self.db.execute(
            "INSERT OR IGNORE INTO events VALUES(?,?,?,?,?)",
            (uuid.uuid4().hex, task, generation, kind, canonical(payload)),
        )
        self._event_pending = self._event_pending or inserted.rowcount == 1

    def submit(self, project, workspace, key, argv, timeout=30):
        workspace = Path(workspace).resolve(strict=True)
        if not workspace.is_dir() or workspace == self.root or self.root in workspace.parents or workspace in self.root.parents:
            raise ValueError("unsafe workspace")
        if not project or not key or not argv or not Path(argv[0]).is_absolute() or not 0 < timeout <= 300:
            raise ValueError("explicit project, key, absolute executable and bounded timeout required")
        encoded = canonical(list(argv))
        with self.transaction():
            existing = self.db.execute("SELECT workspace FROM projects WHERE id=?", (project,)).fetchone()
            if existing:
                if existing["workspace"] != str(workspace):
                    raise ValueError("project workspace changed")
            else:
                for row in self.db.execute("SELECT workspace FROM projects"):
                    other = Path(row["workspace"])
                    if other == workspace or other in workspace.parents or workspace in other.parents:
                        raise ValueError("overlapping workspaces")
                self.db.execute("INSERT INTO projects VALUES(?,?)", (project, str(workspace)))
            row = self.db.execute("SELECT * FROM tasks WHERE project=? AND key=?", (project, key)).fetchone()
            if row:
                if row["argv"] != encoded or row["timeout"] != timeout:
                    raise ValueError("idempotency key already used")
                task = row["id"]
            else:
                task, attempt = uuid.uuid4().hex, uuid.uuid4().hex
                self.db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,1,'queued')", (task, project, key, encoded, timeout))
                self.db.execute("INSERT INTO attempts VALUES(?,?,1,'queued',NULL,NULL,NULL,0)", (attempt, task))
                self.event(task, 1, "queued", {"attempt": attempt})
        return self.status(task)

    def status(self, task):
        row = self.db.execute(
            """SELECT t.id,t.project,t.generation,t.state,a.id AS attempt,a.worker_pid,a.process_pid,a.result_hash,a.launch_gate
               FROM tasks t JOIN attempts a ON a.task=t.id AND a.generation=t.generation WHERE t.id=?""",
            (task,),
        ).fetchone()
        if row is None:
            raise ValueError("unknown task")
        result = dict(row)
        if result["state"] == "claimed" and self.db.execute(
            "SELECT 1 FROM events WHERE task=? AND generation=? AND kind='start_denied'",
            (task, result["generation"]),
        ).fetchone():
            result["blocked_reason"] = "local_approval_required"
        if self.cancel_requested(task, result["attempt"], result["generation"]):
            result["cancel_requested"] = True
        return result

    def cancel_requested(self, task, attempt, generation):
        row = self.db.execute(
            "SELECT payload FROM events WHERE task=? AND generation=? AND kind='cancel_requested'",
            (task, generation),
        ).fetchone()
        if row is None:
            return False
        if json.loads(row["payload"]).get("attempt") != attempt:
            raise ValueError("cancellation identity mismatch")
        return True

    def request_cancel(self, task, attempt, generation, *, pending_only=False):
        """Request cancellation of an exact local attempt; never signal a recorded PID.

        The trusted local operator can stop owned work even after revocation.
        Only a worker controlling its actual child may confirm an active stop.
        """
        if type(generation) is not int or generation < 1:
            raise ValueError("invalid generation")
        with self.transaction():
            current = self.status(task)
            if (current["attempt"], current["generation"]) != (attempt, generation):
                raise ValueError("stale cancellation")
            state = current["state"]
            if state == "cancelled":
                return current
            if pending_only and state not in ("queued", "claimed"):
                raise ValueError("only unstarted attempts may be cancelled")
            if state in ("queued", "claimed"):
                if current["worker_pid"] is not None or current["process_pid"] is not None or current["launch_gate"]:
                    raise ValueError("unstarted cancellation not confirmed")
                self.db.execute("UPDATE attempts SET state='cancelled' WHERE id=?", (attempt,))
                self.db.execute("UPDATE tasks SET state='cancelled' WHERE id=?", (task,))
                self.event(task, generation, "cancelled",
                           {"attempt": attempt, "reason": "operator_cancelled_before_start",
                            "child_spawned": False, "child_exit_confirmed": False})
            elif state == "running":
                self.event(task, generation, "cancel_requested", {"attempt": attempt})
            elif state in ("completed", "failed"):
                # The actual finalized result wins, and nothing is overwritten.
                return current
            elif state == "uncertain" and current.get("cancel_requested"):
                # No worker exit evidence: preserve the unresolved intent.
                return current
            else:
                raise ValueError("cancellation cannot be confirmed for this state")
        return self.status(task)

    def start_denied(self, task, attempt):
        with self.transaction():
            row = self.status(task)
            if row["attempt"] == attempt and row["state"] == "claimed":
                self.event(task, row["generation"], "start_denied", {"attempt": attempt, "reason": "local_approval_required"})

    def claim(self):
        """A claim is durable; duplicate worker launches are fenced by the attempt lock/CAS."""
        with self.transaction():
            rows = self.db.execute(
                """SELECT t.id,t.generation,a.id AS attempt FROM tasks t
                   JOIN attempts a ON a.task=t.id AND a.generation=t.generation
                   WHERE t.state IN ('queued','claimed') ORDER BY t.rowid"""
            ).fetchall()
            for row in rows:
                self.db.execute("UPDATE tasks SET state='claimed' WHERE id=? AND state='queued'", (row["id"],))
                self.db.execute("UPDATE attempts SET state='claimed' WHERE id=? AND state='queued'", (row["attempt"],))
                self.event(row["id"], row["generation"], "claimed", {"attempt": row["attempt"]})
        return [dict(row) for row in rows]

    @contextlib.contextmanager
    def attempt_lock(self, attempt):
        # IDs originate from the ledger, never arbitrary caller path fragments.
        if len(attempt) != 32 or any(ch not in "0123456789abcdef" for ch in attempt):
            raise ValueError("invalid attempt")
        fd = private_open(self.locks / (attempt + ".lock"), os.O_CREAT | os.O_RDWR)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True
        finally:
            os.close(fd)

    def begin(self, attempt, *, gated=False):
        with self.transaction():
            row = self.db.execute(
                """SELECT t.id,t.argv,t.timeout,t.generation,p.workspace,a.id AS attempt FROM attempts a
                   JOIN tasks t ON t.id=a.task AND t.generation=a.generation
                   JOIN projects p ON p.id=t.project
                   WHERE a.id=? AND a.state='claimed' AND t.state='claimed'""",
                (attempt,),
            ).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE attempts SET state='running', worker_pid=?, launch_gate=? WHERE id=?", (os.getpid(), 2 if gated else 0, attempt))
            self.db.execute("UPDATE tasks SET state='running' WHERE id=? AND generation=?", (row["id"], row["generation"]))
            self.event(row["id"], row["generation"], "running", {"attempt": attempt, "worker_pid": os.getpid()})
            return dict(row)

    def process_started(self, task, attempt, generation, pid):
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError("invalid process receipt")
        with self.transaction():
            row = self.db.execute(
                """UPDATE attempts SET process_pid=? WHERE id=? AND task=? AND generation=? AND state='running' AND launch_gate IN (2,3) AND (process_pid IS NULL OR process_pid=?)
                   AND EXISTS(SELECT 1 FROM tasks WHERE id=? AND generation=? AND state='running')""",
                (pid, attempt, task, generation, pid, task, generation),
            )
            if row.rowcount != 1:
                raise ValueError("stale worker")
            self.event(task, generation, "process_started", {"attempt": attempt, "pid": pid, "launch_gate": 2})
        return True

    def authorize_launch(self, task, attempt, generation, pid):
        # Gate values: 0 legacy; 1 prior receipt-only protocol; 2 grant not
        # authorized; 3 grant authorization committed (may have executed).
        from .authority import bound_approval
        with bound_approval(self.root, task, self.status(task)["project"]), self.transaction():
            row = self.db.execute(
                """UPDATE attempts SET launch_gate=3 WHERE id=? AND task=? AND generation=? AND state='running'
                   AND launch_gate IN (2,3) AND process_pid=?
                   AND EXISTS(SELECT 1 FROM tasks WHERE id=? AND generation=? AND state='running')""",
                (attempt, task, generation, pid, task, generation),
            )
            if row.rowcount != 1:
                raise ValueError("stale or unbound launch authorization")
            self.event(task, generation, "launch_authorized", {"attempt": attempt, "pid": pid})
        # Adapter writes the pipe grant only after this transaction commits.
        return True

    def persist_result(self, attempt, payload):
        """Persist a result before finalizing its ledger row. A crash may leave this file only."""
        target = self.results / (attempt + ".json")
        content = canonical(payload).encode("ascii")
        try:
            previous = read_private_result(target)
        except FileNotFoundError:
            pass
        else:
            if previous != content:
                raise ValueError("conflicting result")
            return
        fd, scratch = tempfile.mkstemp(dir=self.results, prefix=".result-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            # No overwrite: another result for this attempt must compare exactly.
            try:
                os.link(scratch, target)
            except FileExistsError:
                if read_private_result(target) != content:
                    raise ValueError("conflicting result")
            dirfd = os.open(self.results, os.O_RDONLY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        finally:
            os.unlink(scratch)

    def read_result(self, attempt):
        data = read_private_result(self.results / (attempt + ".json"))
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise ValueError("invalid result payload")
        return payload, hashlib.sha256(data).hexdigest()

    def finalize(self, task, attempt, generation):
        payload, digest = self.read_result(attempt)
        if (payload.get("task"), payload.get("attempt"), payload.get("generation")) != (task, attempt, generation):
            raise ValueError("result identity mismatch")
        if payload.get("state") not in ("completed", "failed", "cancelled"):
            raise ValueError("invalid result status")
        with self.transaction():
            row = self.db.execute(
                "SELECT state,result_hash,process_pid,launch_gate FROM attempts WHERE id=? AND task=? AND generation=?",
                (attempt, task, generation),
            ).fetchone()
            current = self.db.execute("SELECT state,generation FROM tasks WHERE id=?", (task,)).fetchone()
            if not row or not current or current["generation"] != generation:
                raise ValueError("stale result")
            if row["state"] in ("completed", "failed", "cancelled") and row["result_hash"] == digest:
                return
            if row["state"] != "running" or current["state"] != "running":
                raise ValueError("stale result")
            event_payload = {"attempt": attempt, "result_hash": digest}
            if payload["state"] == "cancelled":
                if not self.cancel_requested(task, attempt, generation):
                    raise ValueError("cancelled result requires durable cancellation intent")
                spawned = payload.get("child_spawned")
                exited = payload.get("child_exit_confirmed")
                granted = payload.get("grant_sent")
                code = payload.get("returncode")
                if any(type(value) is not bool for value in (spawned, exited, granted)):
                    raise ValueError("invalid cancellation receipt")
                if spawned:
                    if row["process_pid"] is None or row["launch_gate"] not in (2,3) or not exited or type(code) is not int:
                        raise ValueError("cancelled child exit not confirmed")
                    if granted and (row["launch_gate"] != 3 or code != -signal.SIGKILL):
                        raise ValueError("cancelled granted child exit not confirmed")
                elif row["process_pid"] is not None or row["launch_gate"] != 2 or exited or granted or code is not None:
                    raise ValueError("cancelled unstarted result mismatch")
                event_payload.update(child_spawned=spawned, child_exit_confirmed=exited,
                                     reason="operator_cancelled")
            self.db.execute("UPDATE attempts SET state=?,result_hash=? WHERE id=?", (payload["state"], digest, attempt))
            self.db.execute("UPDATE tasks SET state=? WHERE id=? AND generation=?", (payload["state"], task, generation))
            self.event(task, generation, payload["state"], event_payload)

    def result(self, task):
        row = self.status(task)
        if row["state"] not in ("completed", "failed", "cancelled") or row["result_hash"] is None:
            raise ValueError("no finalized result")
        payload, digest = self.read_result(row["attempt"])
        if digest != row["result_hash"] or (payload.get("task"), payload.get("attempt"), payload.get("generation")) != (task, row["attempt"], row["generation"]):
            raise ValueError("result integrity failure")
        return payload

    def reconcile(self):
        """Complete persisted results and restore ACKs without re-executing a command."""
        rows = self.db.execute(
            """SELECT t.id,t.generation,a.id AS attempt FROM tasks t
               JOIN attempts a ON a.task=t.id AND a.generation=t.generation WHERE t.state='running'"""
        ).fetchall()
        for row in rows:
            task, generation, attempt = row["id"], row["generation"], row["attempt"]
            with self.attempt_lock(attempt) as acquired:
                if not acquired:
                    continue
                # A finishing worker might have released its lock since the query.
                state = self.status(task)
                if state["state"] != "running" or state["generation"] != generation:
                    continue
                if (self.results / (attempt + ".json")).is_file():
                    try:
                        self.finalize(task, attempt, generation)
                        continue
                    except (ValueError, OSError):
                        reason = "invalid_result"
                else:
                    reason = "worker_lost_without_result"
                # Never auto-repeat a command: an external effect may have happened.
                with self.transaction():
                    self.db.execute("UPDATE attempts SET state='uncertain' WHERE id=? AND state='running'", (attempt,))
                    self.db.execute("UPDATE tasks SET state='uncertain' WHERE id=? AND generation=? AND state='running'", (task, generation))
                    self.event(task, generation, "uncertain", {"attempt": attempt, "reason": reason})
        with self.transaction():
            self.db.execute("UPDATE receipts SET acked=1 WHERE acked=0 AND consumer NOT LIKE 'service:%'")

    def retry(self, task, accept_risk):
        if not accept_risk:
            raise ValueError("retry requires explicit confirmation of possible repeated external effects")
        # A terminal or uncertain task can be retried only by an explicit operator.
        from .authority import bound_approval
        with bound_approval(self.root, task, self.status(task)["project"]), self.transaction():
            row = self.status(task)
            if row["state"] not in ("failed", "uncertain"):
                raise ValueError("not retryable")
            if row["state"] == "uncertain" and row["launch_gate"] != 2:
                # A lost worker with gate=2 never durably authorized its
                # waiting wrapper. The pipe cannot have granted execution,
                # regardless of whether an orphan zombie has been reaped.
                # All other protocols/intents conservatively guard liveness.
                if row["process_pid"] is None:
                    # Only the new pipe protocol proves that a missing committed
                    # PID cannot have authorized execution. Legacy unknown-PID
                    # attempts require manual recovery outside this retry API.
                    if row["launch_gate"] != 1:
                        raise ValueError("legacy launch may be active without a receipt")
                else:
                    # Check the whole known process group, not just its leader.
                    # PID reuse may reject a retry conservatively.
                    for probe in (os.killpg, os.kill):
                        try:
                            probe(row["process_pid"], 0)
                        except ProcessLookupError:
                            pass
                        else:
                            raise ValueError("external process or process group may still be alive")
            generation, attempt = row["generation"] + 1, uuid.uuid4().hex
            self.db.execute("UPDATE tasks SET generation=?,state='queued' WHERE id=?", (generation, task))
            self.db.execute("INSERT INTO attempts VALUES(?,?,?,'queued',NULL,NULL,NULL,0)", (attempt, task, generation))
            self.event(task, generation, "queued", {"attempt": attempt})
        return self.status(task)

    def events(self, consumer):
        if not consumer:
            raise ValueError("consumer required")
        return [dict(row) for row in self.db.execute(
            """SELECT e.* FROM events e LEFT JOIN receipts r ON r.event=e.id AND r.consumer=?
               WHERE r.acked IS NULL OR r.acked=0 ORDER BY e.rowid""", (consumer,)
        )]

    def consume(self, event, consumer):
        if not consumer:
            raise ValueError("consumer required")
        with self.transaction():
            if not self.db.execute("SELECT 1 FROM events WHERE id=?", (event,)).fetchone():
                raise ValueError("unknown event")
            self.db.execute("INSERT OR IGNORE INTO receipts VALUES(?,?,?,0)", (event, consumer, uuid.uuid4().hex))
            receipt = self.db.execute("SELECT receipt FROM receipts WHERE event=? AND consumer=?", (event, consumer)).fetchone()[0]
        return {"event": event, "consumer": consumer, "receipt": receipt}

    def ack(self, event, consumer):
        with self.transaction():
            if consumer.lower().startswith("service:"):
                if consumer != "service:leader" or not self.db.execute(
                    "SELECT 1 FROM service_delivery WHERE event=? AND state='success'", (event,)
                ).fetchone():
                    raise ValueError("service ACK requires durable successful delivery")
            if not self.db.execute("UPDATE receipts SET acked=1 WHERE event=? AND consumer=?", (event, consumer)).rowcount:
                raise ValueError("ACK requires a durable consumer receipt")


def worker(data_dir, attempt):
    with Runtime(data_dir) as runtime, runtime.attempt_lock(attempt) as acquired:
        if not acquired:
            return
        from .authority import check_start
        pending = runtime.db.execute("SELECT task FROM attempts WHERE id=?", (attempt,)).fetchone()
        if pending is None:
            raise ValueError("unknown attempt")
        try:
            check_start(data_dir, pending["task"], runtime)
        except (OSError, ValueError, sqlite3.Error):
            runtime.start_denied(pending["task"], attempt)
            raise
        row = runtime.begin(attempt, gated=True)
        if row is None:
            return
        task, generation = row["id"], row["generation"]
        payload = {"task": task, "attempt": attempt, "generation": generation}
        try:
            workspace = Path(row["workspace"])
            if workspace.resolve(strict=True) != workspace or not workspace.is_dir():
                raise ValueError("workspace changed")
            env = {"PATH": os.defpath, "LANG": "C.UTF-8"}
            result = run(
                ProcessRequest(tuple(json.loads(row["argv"])), str(workspace), env, row["timeout"]),
                on_spawn=lambda pid: runtime.process_started(task, attempt, generation, pid),
                on_grant=lambda pid: runtime.authorize_launch(task, attempt, generation, pid),
                should_cancel=lambda: runtime.cancel_requested(task, attempt, generation),
            )
            payload.update(state="completed" if result.returncode == 0 else "failed",
                           returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
        except ProcessCancelled as exc:
            # The adapter returns this receipt only before spawning or after
            # waiting for the actual owned subprocess; it is not PID inference.
            result = exc.result
            payload.update(state="cancelled", reason="operator_cancelled",
                           child_spawned=result is not None, child_exit_confirmed=result is not None,
                           grant_sent=exc.grant_sent, returncode=result.returncode if result else None,
                           stdout=result.stdout if result else "", stderr=result.stderr if result else "")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            payload.update(state="failed", returncode=None, stdout="", stderr="", error=type(exc).__name__)
        runtime.persist_result(attempt, payload)
        runtime.finalize(task, attempt, generation)


def supervise(data_dir, watch=False):
    """Run independently owned workers. Supervisor loss cannot terminate or duplicate them."""
    children = {}
    launched = 0
    denied = set()
    from .authority import check_start
    # Worker receives no ambient provider secrets and does not inherit caller streams.
    env = {"PATH": os.defpath, "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8"}
    package_root = Path(__file__).resolve().parents[1]
    while True:
        for attempt, proc in list(children.items()):
            if proc.poll() is not None:
                children.pop(attempt)
        with Runtime(data_dir) as runtime:
            runtime.reconcile()
            for row in runtime.claim():
                attempt = row["attempt"]
                if attempt in children:
                    continue
                try:
                    check_start(data_dir, row["id"], runtime)
                except (OSError, ValueError, sqlite3.Error):
                    runtime.start_denied(row["id"], attempt)
                    denied.add(row["id"])
                    continue
                children[attempt] = subprocess.Popen(
                    [sys.executable, "-m", "agentos", "--data-dir", str(runtime.root), "_runtime-worker", attempt],
                    cwd=package_root, env=env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                )
                launched += 1
        if not watch:
            for proc in children.values():
                proc.wait()
            # Recover a result if a worker died before finalization.
            with Runtime(data_dir) as runtime:
                runtime.reconcile()
            return {"workers_launched": launched, "denied_tasks": sorted(denied)}
        time.sleep(.25)
