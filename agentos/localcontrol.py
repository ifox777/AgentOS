"""Local session coordination over the existing runtime and authority.

The caller is a trusted local operator/adapter, not a remote principal.
This module owns only coordination metadata in the runtime SQLite database.
It never launches a provider, claims runtime work, or acknowledges its outbox.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import json
import re
import uuid

from . import authority
from .runtime import Runtime, canonical


_SCHEMA_VERSION = 1
_SCHEMA = (
    "CREATE TABLE lc_schema (version INTEGER PRIMARY KEY CHECK(version=1))",
    """CREATE TABLE lc_sessions (
        id TEXT PRIMARY KEY, project TEXT NOT NULL, team TEXT NOT NULL,
        participant TEXT NOT NULL, role TEXT NOT NULL, profile TEXT NOT NULL,
        manager TEXT REFERENCES lc_sessions(id), UNIQUE(project,team,participant)
    )""",
    """CREATE TABLE lc_events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL REFERENCES lc_sessions(id),
        kind TEXT NOT NULL, request_key TEXT NOT NULL, payload TEXT NOT NULL,
        UNIQUE(session,kind,request_key)
    )""",
    "CREATE INDEX lc_events_session_seq ON lc_events(session,seq)",
    """CREATE TABLE lc_receipts (
        event INTEGER PRIMARY KEY REFERENCES lc_events(seq), receipt TEXT NOT NULL UNIQUE,
        acked INTEGER NOT NULL DEFAULT 0 CHECK(acked IN (0,1))
    )""",
    """CREATE TABLE lc_provider_sessions (
        adapter TEXT NOT NULL, provider_session TEXT NOT NULL,
        session TEXT NOT NULL REFERENCES lc_sessions(id),
        event INTEGER NOT NULL UNIQUE REFERENCES lc_events(seq),
        PRIMARY KEY(adapter,provider_session)
    )""",
    """CREATE TABLE lc_task_owner (
        task TEXT PRIMARY KEY REFERENCES tasks(id), session TEXT NOT NULL REFERENCES lc_sessions(id)
    )""",
    """CREATE TABLE lc_assignments (
        task TEXT NOT NULL REFERENCES lc_task_owner(task), generation INTEGER NOT NULL,
        attempt TEXT NOT NULL UNIQUE REFERENCES attempts(id),
        event INTEGER NOT NULL UNIQUE REFERENCES lc_events(seq),
        PRIMARY KEY(task,generation)
    )""",
    """CREATE TABLE lc_results (
        task TEXT NOT NULL, generation INTEGER NOT NULL,
        runtime_event TEXT NOT NULL UNIQUE REFERENCES events(id),
        result_hash TEXT NOT NULL, event INTEGER NOT NULL UNIQUE REFERENCES lc_events(seq),
        PRIMARY KEY(task,generation), FOREIGN KEY(task,generation) REFERENCES lc_assignments(task,generation)
    )""",
)
_TABLES = frozenset(("lc_schema","lc_sessions","lc_events","lc_receipts","lc_provider_sessions",
                     "lc_task_owner","lc_assignments","lc_results"))


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _label(value, reason="invalid identifier"):
    _need(isinstance(value,str) and bool(value) and len(value)<=256
          and value.strip()==value and not any(ord(c)<32 or ord(c)==127 for c in value),reason)


def _text(value, limit, *, empty=False):
    _need(isinstance(value,str), "invalid text")
    _need((empty or bool(value.strip())) and len(value.encode("utf-8"))<=limit,"invalid text length")


def _number(value, minimum, maximum=2**63-1):
    _need(type(value) is int and minimum<=value<=maximum,"invalid sequence or generation")


@dataclass(frozen=True)
class WorkRef:
    """An exact current Runtime task/attempt/generation identity."""
    task: str
    attempt: str
    generation: int

    def __post_init__(self):
        _label(self.task)
        _label(self.attempt)
        _number(self.generation,1)

    @classmethod
    def from_status(cls, status):
        return cls(status["id"],status["attempt"],status["generation"])


class LocalControl:
    def __init__(self,data_dir):
        self.runtime=Runtime(data_dir)
        self.db=self.runtime.db
        self._closed=False
        try:
            self._schema()
        except BaseException:
            self.close()
            raise

    def _schema(self):
        # Keep Runtime user_version untouched; this is an independent additive
        # schema. Reject partial/unknown versions rather than silently repair.
        with self.runtime.transaction():
            names={r[0] for r in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'lc_*'")}
            if not names:
                for statement in _SCHEMA:
                    self.db.execute(statement)
                self.db.execute("INSERT INTO lc_schema VALUES(?)",(_SCHEMA_VERSION,))
            elif names!=_TABLES or [r[0] for r in self.db.execute(
                    "SELECT version FROM lc_schema")]!=[_SCHEMA_VERSION]:
                raise ValueError("unsupported local coordination schema")

    def close(self):
        if not self._closed:
            self.db.close()
            self._closed=True

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()

    def session(self,session_id):
        row=self.db.execute("SELECT * FROM lc_sessions WHERE id=?",(session_id,)).fetchone()
        _need(row is not None,"unknown session")
        return dict(row)

    def valid(self,project,role,session):
        """SessionRegistry protocol: check stored identity, not authenticate a caller."""
        row=self.db.execute("SELECT 1 FROM lc_sessions WHERE id=? AND project=? AND role=?",
                            (session,project,role)).fetchone()
        return row is not None

    def _authorize_session(self,session):
        authority.authorize(self.runtime.root,session["project"],session["team"],session["role"])

    def open_session(self,project,team,participant,role,profile,*,manager=None,trusted=False):
        """Create or reopen one participant in a team; profile and manager are immutable."""
        _need(trusted is True,"explicit trusted profile required")
        for value in (project,team,participant,role,profile):
            _label(value)
        if manager is not None:
            _label(manager)
        authority.authorize(self.runtime.root,project,team,role)
        with self.runtime.transaction():
            if manager is not None:
                parent=self.session(manager)
                _need((parent["project"],parent["team"])==(project,team),"manager outside team")
            row=self.db.execute("""SELECT * FROM lc_sessions
                WHERE project=? AND team=? AND participant=?""",(project,team,participant)).fetchone()
            if row is not None:
                _need((row["role"],row["profile"],row["manager"])==(role,profile,manager),
                      "participant identity conflict")
                return dict(row)
            session="session-"+uuid.uuid4().hex
            self.db.execute("INSERT INTO lc_sessions VALUES(?,?,?,?,?,?,?)",
                            (session,project,team,participant,role,profile,manager))
            result=self.session(session)
            self._emit(session,"session_opened",participant,result)
            return result

    @staticmethod
    def _event(row):
        result=dict(row)
        result["payload"]=json.loads(result["payload"])
        return result

    def _event_at(self,seq):
        row=self.db.execute("SELECT * FROM lc_events WHERE seq=?",(seq,)).fetchone()
        _need(row is not None,"unknown coordination event")
        return self._event(row)

    def _emit(self,session,kind,key,payload):
        # Called only from an already-held Runtime transaction.
        _label(key,"invalid idempotency key")
        encoded=canonical(payload)
        row=self.db.execute("SELECT * FROM lc_events WHERE session=? AND kind=? AND request_key=?",
                            (session,kind,key)).fetchone()
        if row is not None:
            _need(row["payload"]==encoded,"coordination idempotency key conflict")
            return self._event(row)
        cursor=self.db.execute("""INSERT INTO lc_events(session,kind,request_key,payload)
            VALUES(?,?,?,?)""",(session,kind,key,encoded))
        return self._event_at(cursor.lastrowid)

    def _repeat_association(self,seq,key,payload):
        event=self._event_at(seq)
        _need(event["request_key"]==key and event["payload"]==payload,
              "association already recorded with different key or data")
        return event

    def events(self,session_id,*,after=0,limit=100):
        """Ordered coordination event history; the cursor is exclusive."""
        self.session(session_id)
        _number(after,0)
        _number(limit,1,1000)
        return [self._event(r) for r in self.db.execute(
            "SELECT * FROM lc_events WHERE session=? AND seq>? ORDER BY seq LIMIT ?",
            (session_id,after,limit))]

    def _wake_delivery(self):
        # The event is already committed. A missing reader is normal:
        # service startup/resume reads pending receipts from SQLite.
        from .service import notify
        try:
            notify(self.runtime.root)
        except (OSError,ValueError):
            pass

    def send_message(self,session_id,key,text,*,sender=None):
        """Send to an existing participant, without creating or replacing its session."""
        _text(text,65536)
        recipient=self.session(session_id)
        self._authorize_session(recipient)
        if sender is not None:
            actor=self.session(sender)
            _need((actor["project"],actor["team"])==(recipient["project"],recipient["team"]),
                  "participant outside team")
            self._authorize_session(actor)
        with self.runtime.transaction():
            event=self._emit(session_id,"message",key,{"sender":sender,"text":text})
        self._wake_delivery()
        return event

    def pending_messages(self,session_id,*,after=0,limit=100):
        """Unacknowledged inbox. This does not claim, deliver or call a provider."""
        self.session(session_id)
        _number(after,0)
        _number(limit,1,1000)
        return [self._event(r) for r in self.db.execute("""
            SELECT e.* FROM lc_events e LEFT JOIN lc_receipts r ON r.event=e.seq
            WHERE e.session=? AND e.kind IN ('message','participant_result') AND e.seq>? AND COALESCE(r.acked,0)=0
            ORDER BY e.seq LIMIT ?""",(session_id,after,limit))]

    def _owned_event(self,session,seq):
        _number(seq,1)
        event=self._event_at(seq)
        _need(event["session"]==session,"event outside recipient session")
        return event

    def _receipt(self,seq):
        row=self.db.execute("SELECT * FROM lc_receipts WHERE event=?",(seq,)).fetchone()
        _need(row is not None,"durable receipt required")
        result=dict(row)
        result["acked"]=bool(result["acked"])
        return result

    def consume(self,session_id,seq):
        """Persist a receipt before delivery. A repeated consume returns the same receipt."""
        self._authorize_session(self.session(session_id))
        with self.runtime.transaction():
            self._owned_event(session_id,seq)
            self.db.execute("INSERT OR IGNORE INTO lc_receipts VALUES(?,?,0)",
                            (seq,"receipt-"+uuid.uuid4().hex))
            return self._receipt(seq)

    def ack(self,session_id,seq,receipt_id):
        """Acknowledge an existing receipt; allow repair after a successful handoff."""
        with self.runtime.transaction():
            self._owned_event(session_id,seq)
            receipt=self._receipt(seq)
            _need(receipt["receipt"]==receipt_id,"receipt mismatch")
            self.db.execute("UPDATE lc_receipts SET acked=1 WHERE event=?",(seq,))
            return self._receipt(seq)

    def link_provider(self,session_id,key,adapter,provider_session):
        """Record an explicitly observed provider session; not a claim of resumability."""
        for value in (adapter,provider_session,key):
            _label(value)
        self._authorize_session(self.session(session_id))
        payload={"adapter":adapter,"provider_session":provider_session}
        with self.runtime.transaction():
            row=self.db.execute("""SELECT * FROM lc_provider_sessions
                WHERE adapter=? AND provider_session=?""",(adapter,provider_session)).fetchone()
            if row is not None:
                _need(row["session"]==session_id,"provider session already associated")
                return self._repeat_association(row["event"],key,payload)
            event=self._emit(session_id,"provider_linked",key,payload)
            self.db.execute("INSERT INTO lc_provider_sessions VALUES(?,?,?,?)",
                            (adapter,provider_session,session_id,event["seq"]))
            return event

    def register_slot(self,session_id,slot,*,trusted=False):
        """Bind an explicitly approved runtime worker slot to one participant."""
        _need(trusted is True,"explicit trusted work slot required")
        _label(slot)
        session=self.session(session_id)
        _need(slot.startswith(session["project"]+"/") and slot!=session["project"]+"/",
              "slot outside logical project namespace")
        self._authorize_session(session)
        authority.authorize(self.runtime.root,slot,session["team"],session["role"])
        payload={"slot":slot}
        with self.runtime.transaction():
            prior=self.db.execute("SELECT session FROM lc_events WHERE kind='work_slot' AND payload=?",
                                  (canonical(payload),)).fetchone()
            _need(prior is None or prior["session"]==session_id,"slot belongs to another participant")
            return self._emit(session_id,"work_slot",slot,payload)

    def _work_project(self,session,row):
        project=row["project"]
        if project!=session["project"]:
            prior=self.db.execute("SELECT 1 FROM lc_events WHERE session=? AND kind='work_slot' AND payload=?",
                                  (session["id"],canonical({"slot":project}))).fetchone()
            _need(prior is not None,"task outside session project")
        return project

    def _current(self,work):
        _need(isinstance(work,WorkRef),"exact work reference required")
        row=self.runtime.status(work.task)
        _need(WorkRef.from_status(row)==work,"stale runtime work reference")
        return row

    @contextmanager
    def _authorized_work(self,session,work):
        # Same lock order as Runtime retry/delivery: authority before Runtime.
        # check_start refuses a protected task without an existing binding.
        # bind_work confirms the exact role/grant using the existing Authority;
        # it cannot assign a previously unapproved task because of that check.
        row=self._current(work)
        project=self._work_project(session,row)
        self._authorize_session(session)
        grant=authority.authorize(self.runtime.root,project,session["team"],session["role"])
        authority.check_start(self.runtime.root,work.task,self.runtime)
        authority.bind_work(self.runtime.root,work.task,project,session["team"],session["role"],grant)
        with authority.bound_approval(self.runtime.root,work.task,project):
            # Detect a legacy-to-protected transition after the initial check;
            # the authority reservation keeps an existing grant stable.
            _need(authority.authorize(self.runtime.root,project,session["team"],session["role"])==grant,
                  "authority profile or grant changed")
            with self.runtime.transaction():
                yield self._current(work)

    def _assignment(self,session,work):
        row=self.db.execute("""SELECT a.*,o.session FROM lc_assignments a
            JOIN lc_task_owner o ON o.task=a.task WHERE a.task=? AND a.generation=?""",
                            (work.task,work.generation)).fetchone()
        _need(row is not None and row["attempt"]==work.attempt and row["session"]==session,
              "work not associated with participant")
        return row

    def bind_task(self,session_id,key,work):
        """Associate exact existing work without submitting, claiming or starting it."""
        session=self.session(session_id)
        _label(key)
        with self._authorized_work(session,work):
            owner=self.db.execute("SELECT session FROM lc_task_owner WHERE task=?",(work.task,)).fetchone()
            _need(owner is None or owner["session"]==session_id,"task belongs to another participant")
            prior=self.db.execute("SELECT * FROM lc_assignments WHERE task=? AND generation=?",
                                  (work.task,work.generation)).fetchone()
            payload={"work":asdict(work)}
            if prior is not None:
                _need(prior["attempt"]==work.attempt,"assignment conflict")
                return self._repeat_association(prior["event"],key,payload)
            event=self._emit(session_id,"task_bound",key,payload)
            if owner is None:
                self.db.execute("INSERT INTO lc_task_owner VALUES(?,?)",(work.task,session_id))
            self.db.execute("INSERT INTO lc_assignments VALUES(?,?,?,?)",
                            (work.task,work.generation,work.attempt,event["seq"]))
            return event

    def tasks(self,session_id):
        """Return historical task versions; current indicates the Runtime's live generation."""
        self.session(session_id)
        return [dict(row) for row in self.db.execute("""
            SELECT a.task,a.attempt,a.generation,a.event,
                (a.generation=t.generation) AS current,r.result_hash,r.runtime_event
            FROM lc_assignments a JOIN lc_task_owner o ON a.task=o.task
            JOIN tasks t ON t.id=a.task LEFT JOIN lc_results r
                ON a.task=r.task AND a.generation=r.generation
            WHERE o.session=? ORDER BY a.event""",(session_id,))]

    def record_result(self,session_id,key,work):
        """Link an existing verified Runtime result; reject even replays of a stale version."""
        session=self.session(session_id)
        _label(key)
        with self._authorized_work(session,work) as row:
            self._assignment(session_id,work)
            # Runtime owns result storage and verifies its hash and exact IDs.
            self.runtime.result(work.task)
            terminal=self.db.execute("""SELECT * FROM events
                WHERE task=? AND generation=? AND kind=?""",
                (work.task,work.generation,row["state"])).fetchone()
            _need(terminal is not None,"missing terminal event")
            payload=json.loads(terminal["payload"])
            _need(payload.get("attempt")==work.attempt and payload.get("result_hash")==row["result_hash"],
                  "terminal result mismatch")
            data={"work":asdict(work),"runtime_event":terminal["id"],
                  "result_hash":row["result_hash"],"state":row["state"]}
            old=self.db.execute("SELECT * FROM lc_results WHERE task=? AND generation=?",
                                (work.task,work.generation)).fetchone()
            if old is not None:
                event=self._repeat_association(old["event"],key,data)
            else:
                event=self._emit(session_id,"result_recorded",key,data)
                self.db.execute("INSERT INTO lc_results VALUES(?,?,?,?,?)",
                                (work.task,work.generation,terminal["id"],row["result_hash"],event["seq"]))
            if session["manager"] is not None:
                self._emit(session["manager"],"participant_result","result:"+str(event["seq"]),
                           {"sender":session_id,"source_event":event["seq"],**data})
        self._wake_delivery()
        return event

    @staticmethod
    def _artifacts(artifacts):
        _need(isinstance(artifacts,(tuple,list)) and len(artifacts)<=64,"invalid artifact references")
        names=set()
        result=[]
        for item in artifacts:
            _need(isinstance(item,dict) and set(item)=={"name","sha256"},"invalid artifact reference")
            name,digest=item["name"],item["sha256"]
            _label(name)
            _need(name not in names,"duplicate artifact reference")
            _need(isinstance(digest,str) and bool(re.fullmatch(r"[a-f0-9]{64}",digest)),
                  "invalid artifact digest")
            names.add(name)
            result.append({"name":name,"sha256":digest})
        return result

    def checkpoint(self,session_id,key,*,summary,next_step,artifacts=(),through=0,work=None):
        """Append structured context metadata; optional exact work identity is fenced."""
        _text(summary,16384)
        _text(next_step,16384,empty=True)
        _number(through,0)
        session=self.session(session_id)
        data={"summary":summary,"next_step":next_step,"artifacts":self._artifacts(artifacts),
              "through":through,"work":None}

        def emit():
            if through:
                self._owned_event(session_id,through)
            return self._emit(session_id,"checkpoint",key,data)

        if work is not None:
            with self._authorized_work(session,work):
                self._assignment(session_id,work)
                data["work"]=asdict(work)
                return emit()
        self._authorize_session(session)
        with self.runtime.transaction():
            return emit()

    def latest_checkpoint(self,session_id):
        self.session(session_id)
        row=self.db.execute("""SELECT * FROM lc_events WHERE session=? AND kind='checkpoint'
            ORDER BY seq DESC LIMIT 1""",(session_id,)).fetchone()
        return self._event(row) if row is not None else None
