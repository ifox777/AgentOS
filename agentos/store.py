"""Transactional task ledger. All state belongs to one explicitly chosen data root."""
import hashlib
import json
import os
import sqlite3
import uuid
from pathlib import Path


class Store:
    def __init__(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(path.parent, 0o700)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        os.chmod(path, 0o600)
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA busy_timeout=10000')
            self.migrate()
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def migrate(self):
        schema = [
            "CREATE TABLE projects(id TEXT PRIMARY KEY, workspace TEXT NOT NULL UNIQUE)",
            "CREATE TABLE runs(id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), revision TEXT NOT NULL, assignment TEXT NOT NULL, idem TEXT NOT NULL, state TEXT NOT NULL, current_attempt TEXT, UNIQUE(project,idem))",
            "CREATE TABLE attempts(id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id), number INTEGER NOT NULL, state TEXT NOT NULL, checkpoint TEXT, result_hash TEXT, UNIQUE(run,number))",
            "CREATE TABLE events(id TEXT PRIMARY KEY, run TEXT NOT NULL REFERENCES runs(id), kind TEXT NOT NULL, payload TEXT NOT NULL, dedup TEXT NOT NULL UNIQUE, ack INTEGER NOT NULL DEFAULT 0)",
        ]
        self.db.execute('BEGIN IMMEDIATE')
        try:
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2):
                raise ValueError('unsupported schema version: %s' % version)
            names = {row[0] for row in self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if version == 0:
                if names: raise ValueError('unversioned database is not empty')
                for sql in schema: self.db.execute(sql)
            else:
                expected = sqlite3.connect(':memory:')
                try:
                    for sql in schema: expected.execute(sql)
                    if names != {'projects', 'runs', 'attempts', 'events'}: raise ValueError('incompatible schema tables')
                    for name in sorted(names):
                        def signature(db):
                            cols = [tuple(row) for row in db.execute('PRAGMA table_info('+name+')')]
                            fks = [tuple(row) for row in db.execute('PRAGMA foreign_key_list('+name+')')]
                            unique = sorted(tuple(r[2] for r in db.execute('PRAGMA index_info('+row[1]+')')) for row in db.execute('PRAGMA index_list('+name+')') if row[2])
                            return cols, fks, unique
                        if signature(self.db) != signature(expected): raise ValueError('incompatible schema table: '+name)
                    if self.db.execute('PRAGMA foreign_key_check').fetchone(): raise ValueError('incompatible schema data')
                finally: expected.close()
            self.db.execute("CREATE TRIGGER IF NOT EXISTS immutable_assignment BEFORE UPDATE OF assignment, project, revision, idem ON runs BEGIN SELECT RAISE(ABORT, 'assignment is immutable'); END")
            self.db.execute('PRAGMA user_version=2')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def project(self, name, workspace):
        path = str(Path(workspace).resolve())
        candidate = Path(path)
        self.db.execute('BEGIN IMMEDIATE')
        try:
            for row in self.db.execute('SELECT workspace FROM projects'):
                other = Path(row[0])
                if candidate == other or candidate in other.parents or other in candidate.parents:
                    raise ValueError('overlapping workspaces')
            self.db.execute('INSERT INTO projects VALUES (?,?)', (name, path))
            self.db.commit()
        except BaseException:
            self.db.rollback(); raise

    def _event(self, run, kind, payload, dedup):
        self.db.execute('INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,0)', (uuid.uuid4().hex, run, kind, json.dumps(payload, sort_keys=True), dedup))

    def dispatch(self, project, revision, assignment, key):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            existing = self.db.execute('SELECT * FROM runs WHERE project=? AND idem=?', (project,key)).fetchone()
            if existing:
                if existing['revision'] != revision or existing['assignment'] != assignment:
                    raise ValueError('idempotency key already used with different assignment')
                self.db.commit(); return dict(existing)
            rid, aid = uuid.uuid4().hex, uuid.uuid4().hex
            self.db.execute('INSERT INTO runs VALUES (?,?,?,?,?,?,?)', (rid,project,revision,assignment,key,'running',aid))
            self.db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?)', (aid,rid,1,'running',None,None))
            self._event(rid,'dispatched',{'attempt':aid},'dispatch:'+rid)
            self.db.commit()
            return dict(self.db.execute('SELECT * FROM runs WHERE id=?',(rid,)).fetchone())
        except BaseException:
            self.db.rollback(); raise

    def transition(self, run, attempt, action, value=None):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.db.execute('SELECT * FROM runs WHERE id=?',(run,)).fetchone()
            if row and row['current_attempt'] == attempt and row['state'] == 'stopped' and action == 'stop':
                self.db.commit(); return
            if not row or row['current_attempt'] != attempt or row['state'] != 'running':
                raise ValueError('stale attempt or run is not running')
            if action == 'checkpoint':
                previous = self.db.execute('SELECT checkpoint FROM attempts WHERE id=?',(attempt,)).fetchone()[0]
                if previous == value:
                    self.db.commit(); return
                self.db.execute('UPDATE attempts SET checkpoint=? WHERE id=?',(value,attempt))
            elif action in ('complete','stop','approval'):
                state={'complete':'completed','stop':'stopped','approval':'blocked'}[action]
                digest=hashlib.sha256(value.encode()).hexdigest() if action == 'complete' and value is not None else None
                if action == 'complete' and value is None: raise ValueError('result required')
                self.db.execute('UPDATE attempts SET state=?, result_hash=? WHERE id=?',(state,digest,attempt))
                self.db.execute('UPDATE runs SET state=? WHERE id=?',(state,run))
            else: raise ValueError('unknown transition')
            self._event(run,action,{'attempt':attempt},uuid.uuid4().hex)
            self.db.commit()
        except BaseException:
            self.db.rollback(); raise

    def retry(self, run):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row=self.db.execute('SELECT * FROM runs WHERE id=?',(run,)).fetchone()
            if not row or row['state'] != 'stopped': raise ValueError('run cannot be retried without approval or while active')
            number=self.db.execute('SELECT MAX(number)+1 FROM attempts WHERE run=?',(run,)).fetchone()[0]
            aid=uuid.uuid4().hex
            self.db.execute('INSERT INTO attempts VALUES (?,?,?,?,?,?)',(aid,run,number,'running',None,None))
            self.db.execute('UPDATE runs SET state=?, current_attempt=? WHERE id=?',('running',aid,run))
            self._event(run,'retried',{'attempt':aid},'retry:'+aid)
            self.db.commit(); return aid
        except BaseException:
            self.db.rollback(); raise

    def events(self):
        return [dict(r) for r in self.db.execute('SELECT * FROM events WHERE ack=0 ORDER BY rowid')]

    def ack(self, event):
        if not self.db.execute('UPDATE events SET ack=1 WHERE id=?',(event,)).rowcount: raise ValueError('event not found')

    def reconcile(self):
        """Restore missing dispatch events from durable run and attempt records."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            for row in self.db.execute('SELECT r.id, a.id AS attempt FROM runs r JOIN attempts a ON a.run=r.id AND a.number=1').fetchall():
                self._event(row['id'],'dispatched',{'attempt':row['attempt']},'dispatch:'+row['id'])
            self.db.commit()
        except BaseException:
            self.db.rollback(); raise
