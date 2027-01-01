"""Local policy registry. Adapters are responsible for authenticating their inputs."""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
import hashlib
import json
import sqlite3
import time
import uuid


class Refused(ValueError):
    pass


class ProjectCatalog(Protocol):
    def contains(self, project: str) -> bool: ...


class SessionRegistry(Protocol):
    def valid(self, project: str, role: str, session: str) -> bool: ...


class ScopePolicy(Protocol):
    def permits(self, project: str, role: str, scope: str) -> bool: ...


@dataclass(frozen=True)
class StatePaths:
    database: Path


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode()).hexdigest()


def _need(condition, reason):
    if not condition:
        raise Refused(reason)


class Registry:
    def __init__(self, catalog: ProjectCatalog, sessions: SessionRegistry,
                 scopes: ScopePolicy, paths: StatePaths, *, clock=time.time):
        self.catalog, self.sessions, self.scopes, self.clock = catalog, sessions, scopes, clock
        self.db = sqlite3.connect(str(paths.database), timeout=5)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS roles(project TEXT, role TEXT, session TEXT NOT NULL,
            PRIMARY KEY(project,role));
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, project TEXT NOT NULL,
            request TEXT NOT NULL, contract TEXT NOT NULL, role TEXT NOT NULL,
            session TEXT NOT NULL, scope TEXT NOT NULL, status TEXT NOT NULL,
            attempt TEXT, generation INTEGER NOT NULL DEFAULT 0,
            UNIQUE(project,request));
        CREATE TABLE IF NOT EXISTS approvals(order_id TEXT PRIMARY KEY REFERENCES orders(id),
            scope TEXT NOT NULL, verifier TEXT NOT NULL, verifier_role TEXT NOT NULL, expires REAL NOT NULL, consumed INTEGER NOT NULL DEFAULT 0);
        ''')

    def close(self):
        self.db.close()

    def bind_role(self, project, role, session):
        _need(bool(project and role and session) and self.catalog.contains(project), 'project')
        _need(self.sessions.valid(project, role, session), 'identity')
        with self.db:
            existing = self.db.execute('SELECT session FROM roles WHERE project=? AND role=?', (project, role)).fetchone()
            _need(existing is None or existing['session'] == session, 'binding_conflict')
            self.db.execute('INSERT OR IGNORE INTO roles VALUES(?,?,?)', (project, role, session))

    def _binding(self, project, role):
        _need(self.catalog.contains(project), 'project')
        row = self.db.execute('SELECT session FROM roles WHERE project=? AND role=?', (project, role)).fetchone()
        _need(row is not None and self.sessions.valid(project, role, row['session']), 'binding')
        return row['session']

    def create(self, project, request, goal, role, scope):
        _need(all(isinstance(x, str) and x.strip() for x in (project, request, goal, role, scope)), 'input')
        session = self._binding(project, role)
        _need(self.scopes.permits(project, role, scope), 'scope')
        contract = _hash([project, request, goal, role, session, scope])
        with self.db:
            prior = self.db.execute('SELECT * FROM orders WHERE project=? AND request=?', (project, request)).fetchone()
            if prior:
                _need(prior['contract'] == contract, 'request_conflict')
                return dict(prior), True
            oid = 'MW-' + uuid.uuid4().hex
            self.db.execute('INSERT INTO orders(id,project,request,contract,role,session,scope,status) VALUES(?,?,?,?,?,?,?,?)',
                            (oid, project, request, contract, role, session, scope, 'queued'))
            return self.get(oid), False

    def get(self, order_id):
        row = self.db.execute('SELECT * FROM orders WHERE id=?', (order_id,)).fetchone()
        _need(row is not None, 'order')
        return dict(row)

    def approve(self, order_id, verifier_role, scope, expires):
        order = self.get(order_id)
        verifier = self._binding(order['project'], verifier_role)
        _need(verifier != order['session'] and verifier_role != order['role'], 'independence')
        _need(self.scopes.permits(order['project'], verifier_role, scope), 'scope')
        _need(scope == order['scope'] and isinstance(expires, (int, float)) and expires > self.clock(), 'approval')
        with self.db:
            _need(self.get(order_id)['status'] == 'queued', 'state')
            existing = self.db.execute('SELECT * FROM approvals WHERE order_id=?', (order_id,)).fetchone()
            if existing:
                _need((existing['scope'], existing['verifier'], existing['verifier_role'], existing['expires'], existing['consumed']) ==
                      (scope, verifier, verifier_role, expires, 0), 'approval_conflict')
                return False
            self.db.execute('INSERT INTO approvals(order_id,scope,verifier,verifier_role,expires) VALUES(?,?,?,?,?)',
                            (order_id, scope, verifier, verifier_role, expires))
            return True

    def start(self, order_id):
        with self.db:
            order = self.get(order_id)
            _need(order['status'] == 'queued', 'state')
            _need(self._binding(order['project'], order['role']) == order['session'], 'binding')
            _need(self.scopes.permits(order['project'], order['role'], order['scope']), 'scope')
            approval = self.db.execute('SELECT * FROM approvals WHERE order_id=?', (order_id,)).fetchone()
            _need(approval is not None and approval['scope'] == order['scope'] and not approval['consumed']
                  and approval['expires'] > self.clock(), 'approval')
            _need(self._binding(order['project'], approval['verifier_role']) == approval['verifier'] and
                  self.scopes.permits(order['project'], approval['verifier_role'], order['scope']), 'approval')
            attempt = uuid.uuid4().hex
            self.db.execute('UPDATE approvals SET consumed=1 WHERE order_id=?', (order_id,))
            self.db.execute("UPDATE orders SET status='running',attempt=?,generation=generation+1 WHERE id=?", (attempt, order_id))
            return self.get(order_id)

    def stop(self, order_id, attempt):
        with self.db:
            order = self.get(order_id)
            _need(order['status'] == 'running' and order['attempt'] == attempt, 'fenced')
            self.db.execute("UPDATE orders SET status='stopped' WHERE id=?", (order_id,))

    def recover(self, order_id, attempt, generation, *, confirmed_unstarted):
        with self.db:
            order = self.get(order_id)
            _need(confirmed_unstarted is True and order['status'] == 'stopped' and
                  order['attempt'] == attempt and order['generation'] == generation, 'fenced')
            _need(self._binding(order['project'], order['role']) == order['session'] and
                  self.scopes.permits(order['project'], order['role'], order['scope']), 'scope')
            self.db.execute('DELETE FROM approvals WHERE order_id=?', (order_id,))
            self.db.execute("UPDATE orders SET status='queued',attempt=NULL WHERE id=?", (order_id,))
            return self.get(order_id)
