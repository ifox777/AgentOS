"""Opt-in local authorization for routed work; not an OS sandbox."""
import argparse
import contextlib
import os
import sqlite3
import uuid
from pathlib import Path

from .runtime import Runtime, private_open, check_private

MARKER = 'authority.protected'
DB = 'authority.sqlite3'


def principal():
    return os.getuid()


def _profile(data_dir):
    supplied = Path(data_dir).absolute()
    root = supplied.parent.resolve() / supplied.name
    try:
        check_private(root.lstat(), is_directory=True)
    except FileNotFoundError:
        return None
    marker = root / MARKER
    try:
        fd = private_open(marker, os.O_RDONLY)
    except FileNotFoundError:
        # A partial protection setup must not silently reopen legacy mode.
        try:
            (root / DB).lstat()
        except FileNotFoundError:
            return None
        raise PermissionError('incomplete protected profile')
    else:
        os.close(fd)
    path = root / DB
    fd = private_open(path, os.O_RDWR)
    os.close(fd)
    db = sqlite3.connect(path, timeout=10)
    db.execute('PRAGMA foreign_keys=ON')
    return db


def protect(data_dir):
    with Runtime(data_dir) as runtime:
        root = runtime.root
        marker = root / MARKER
        if marker.exists():
            db = _profile(root)
            db.close()
            return
        path = root / DB
        fd = private_open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        os.close(fd)
        db = sqlite3.connect(path)
        try:
            with db:
                db.executescript('''
                CREATE TABLE grants(id TEXT PRIMARY KEY, uid INTEGER NOT NULL, project TEXT NOT NULL, team TEXT NOT NULL, role TEXT NOT NULL, active INTEGER NOT NULL);
                CREATE UNIQUE INDEX active_grant ON grants(uid,project,team,role) WHERE active=1;
                CREATE TABLE work(task TEXT PRIMARY KEY, project TEXT NOT NULL, team TEXT NOT NULL, role TEXT NOT NULL, uid INTEGER NOT NULL, grant_id TEXT NOT NULL REFERENCES grants(id));
                ''')
        finally:
            db.close()
        fd = private_open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)


def grant(data_dir, project, team, role):
    if not all(isinstance(x, str) and x.strip() for x in (project, team, role)):
        raise ValueError('project, team and role required')
    db = _profile(data_dir)
    if db is None:
        raise ValueError('profile is not protected')
    try:
        with db:
            db.execute('INSERT OR IGNORE INTO grants VALUES(?,?,?,?,?,1)', (uuid.uuid4().hex, principal(), project, team, role))
    finally:
        db.close()


def revoke(data_dir, project, team, role):
    db = _profile(data_dir)
    if db is None:
        raise ValueError('profile is not protected')
    try:
        with db:
            db.execute('UPDATE grants SET active=0 WHERE uid=? AND project=? AND team=? AND role=? AND active=1', (principal(), project, team, role))
    finally:
        db.close()


def authorize(data_dir, project, team, role):
    db = _profile(data_dir)
    if db is None:
        return None
    try:
        row = db.execute('SELECT id FROM grants WHERE uid=? AND project=? AND team=? AND role=? AND active=1', (principal(), project, team, role)).fetchone()
        if row is None:
            raise PermissionError('project role approval missing or revoked')
        return row[0]
    finally:
        db.close()


def bind_work(data_dir, task, project, team, role, grant_id):
    if grant_id is None:
        return
    db = _profile(data_dir)
    if db is None:
        raise PermissionError('protected profile missing')
    try:
        with db:
            current = db.execute('SELECT 1 FROM grants WHERE id=? AND uid=? AND project=? AND team=? AND role=? AND active=1', (grant_id, principal(), project, team, role)).fetchone()
            if not current:
                raise PermissionError('approval changed before work binding')
            values = (task, project, team, role, principal(), grant_id)
            db.execute('INSERT OR IGNORE INTO work VALUES(?,?,?,?,?,?)', values)
            if db.execute('SELECT * FROM work WHERE task=?', (task,)).fetchone() != values:
                raise PermissionError('stale or conflicting work binding')
    finally:
        db.close()


def is_protected(data_dir):
    db = _profile(data_dir)
    if db is None:
        return False
    db.close()
    return True


@contextlib.contextmanager
def bound_approval(data_dir, task_id, project):
    # Hold the authority write reservation while the caller persists its
    # execution or delivery authorization. Revoke and authorize serialize.
    db = _profile(data_dir)
    if db is None:
        yield
        return
    try:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('''SELECT w.project,w.uid,g.uid,g.project,g.team,g.role,g.active
            FROM work w JOIN grants g ON g.id=w.grant_id
            WHERE w.task=? AND w.team=g.team AND w.role=g.role''', (task_id,)).fetchone()
        if not row or row[0] != project or row[1] != principal() or row[2] != row[1] or row[3] != row[0] or row[6] != 1:
            raise PermissionError('protected task has no current bound approval')
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def check_start(data_dir, task_id, runtime=None):
    if runtime is None:
        with Runtime(data_dir) as current:
            project = current.status(task_id)['project']
    else:
        project = runtime.status(task_id)['project']
    with bound_approval(data_dir, task_id, project):
        pass


def check_terminal(runtime, event):
    task = runtime.status(event['task'])
    if task['generation'] != event['generation'] or task['state'] != event['kind'] or event['kind'] not in ('completed','failed','uncertain'):
        raise ValueError('terminal event is no longer current')
    return task


@contextlib.contextmanager
def delivery_approval(runtime, event):
    # Delivery is a separate action on an already-terminal current task,
    # not an authorization to start or retry that task.
    task = check_terminal(runtime, event)
    with bound_approval(runtime.root, event['task'], task['project']):
        check_terminal(runtime, event)
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', required=True)
    subs = parser.add_subparsers(dest='command', required=True)
    subs.add_parser('protect')
    for name in ('grant', 'revoke'):
        sub = subs.add_parser(name)
        sub.add_argument('--project', required=True)
        sub.add_argument('--team', required=True)
        sub.add_argument('--role', required=True)
    start = subs.add_parser('start')
    start.add_argument('--attempt', required=True)
    args = parser.parse_args()
    if args.command == 'protect':
        protect(args.data_dir)
    elif args.command in ('grant', 'revoke'):
        globals()[args.command](args.data_dir, args.project, args.team, args.role)
    else:
        from .runtime import worker
        with Runtime(args.data_dir) as runtime:
            row = runtime.db.execute('SELECT task FROM attempts WHERE id=?', (args.attempt,)).fetchone()
            if row is None:
                raise ValueError('unknown attempt')
            task = row['task']
        check_start(args.data_dir, task)
        worker(args.data_dir, args.attempt)


if __name__ == '__main__':
    main()
