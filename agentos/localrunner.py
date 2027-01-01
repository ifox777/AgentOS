"""Opt-in local worktree provisioning over the existing task runtime.

A worker slot is an explicit Runtime project: one stable, nonoverlapping
workspace per slot. The operator, local filesystem and supplied Git repo
are trusted. This is checkout separation, not a process sandbox.
"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from . import authority
from .runtime import Runtime, directory, private_open, supervise


class LocalRunner:
    def __init__(self, data_dir, worktree_root, *, git):
        git = Path(git)
        if not git.is_absolute() or not git.is_file() or not os.access(git, os.X_OK):
            raise ValueError('explicit trusted absolute Git executable required')
        self.git = str(git)
        with Runtime(data_dir) as rt:
            self.data_dir = rt.root
        supplied = Path(worktree_root).absolute()
        self.root = supplied.parent.resolve(strict=True) / supplied.name
        if self.root == self.data_dir or self.root in self.data_dir.parents or self.data_dir in self.root.parents:
            raise ValueError('state and worktree root must be separate')
        directory(self.root)

    def _git(self, repo, *argv):
        return subprocess.run(
            [self.git, '-c', 'core.hooksPath=/dev/null', '-C', str(repo), *argv],
            env={'PATH': os.defpath, 'LANG': 'C.UTF-8', 'GIT_CONFIG_NOSYSTEM': '1',
                 'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0'},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, timeout=30, check=True,
        ).stdout

    def _paths(self, project):
        if not isinstance(project, str) or not project.strip():
            raise ValueError('explicit worker slot project required')
        name = hashlib.sha256(project.encode('utf-8')).hexdigest()
        return (self.root / (name + '.lock'), self.root / (name + '.json'),
                self.root / name)

    @contextlib.contextmanager
    def _slot(self, project):
        lock, marker, path = self._paths(project)
        fd = private_open(lock, os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield marker, path
        finally:
            os.close(fd)

    def _read(self, marker):
        fd = private_open(marker, os.O_RDONLY)
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            value = json.load(stream)
        if not isinstance(value, dict) or set(value) != {'project', 'repo', 'revision', 'workspace'}:
            raise ValueError('invalid worktree ownership receipt')
        return value

    def _check(self, marker, path, project):
        data = self._read(marker)
        if data['project'] != project or data['workspace'] != str(path):
            raise ValueError('worktree receipt mismatch')
        repo = Path(data['repo'])
        if not path.is_dir() or path.resolve(strict=True) != path:
            raise ValueError('owned worktree is missing or changed; investigate manually')
        if self._git(path, 'rev-parse', '--show-toplevel').strip() != str(path):
            raise ValueError('unexpected worktree checkout')
        if self._git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip() != self._git(
                repo, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip():
            raise ValueError('worktree belongs to another repository')
        registered = self._git(repo, 'worktree', 'list', '--porcelain', '-z').split('\0')
        if 'worktree ' + str(path) not in registered:
            raise ValueError('worktree no longer registered')
        return data

    def _approval(self, project, team, role):
        if authority.is_protected(self.data_dir) and (not team or not role):
            raise PermissionError('protected slot requires exact team and role')
        return authority.authorize(self.data_dir, project, team, role)

    def prepare(self, project, repo, revision, *, team=None, role=None, trusted=False):
        if not trusted:
            raise ValueError('explicit trust in local Git repo required')
        self._approval(project, team, role)
        repo = Path(repo).resolve(strict=True)
        if not repo.is_dir() or repo == self.root or self.root in repo.parents or repo in self.root.parents:
            raise ValueError('source repo and checkout root must be separate')
        if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', revision):
            raise ValueError('explicit full Git commit hash required')
        if self._git(repo, 'rev-parse', '--show-toplevel').strip() != str(repo):
            raise ValueError('source must be a Git checkout root')
        if self._git(repo, 'rev-parse', '--verify', revision + '^{commit}').strip() != revision:
            raise ValueError('revision is not the exact commit')
        with self._slot(project) as (marker, path):
            value = {'project': project, 'repo': str(repo), 'revision': revision, 'workspace': str(path)}
            if marker.exists():
                if self._check(marker, path, project) != value:
                    raise ValueError('worker slot already provisioned with different inputs')
                return path
            if path.exists() or path.is_symlink():
                raise ValueError('unowned checkout path already exists')
            # Record the provisioning intent first; interruption is conservative.
            # Do not silently adopt or delete a mismatched/incomplete checkout.
            fd = private_open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(value, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            self._git(repo, 'worktree', 'add', '--detach', str(path), revision)
            self._check(marker, path, project)
            return path

    def submit(self, project, key, argv, *, timeout=30, team=None, role=None, trusted=False):
        if not trusted:
            raise ValueError('explicit trust in local executable required')
        if not argv or not all(isinstance(item, str) for item in argv) or not Path(argv[0]).is_absolute():
            raise ValueError('explicit absolute executable and argument vector required')
        command = Path(argv[0])
        if not command.is_file() or not os.access(command, os.X_OK):
            raise ValueError('executable not found')
        grant_id = self._approval(project, team, role)
        with self._slot(project) as (marker, path):
            self._check(marker, path, project)
            with Runtime(self.data_dir) as rt:
                task = rt.submit(project, path, key, argv, timeout)
                authority.bind_work(rt.root, task['id'], project, team, role, grant_id)
                return task

    def run_once(self):
        # The existing runtime owns process spawning, attempt fencing, timeouts,
        # result hashing, reconciliation and delivery receipts.
        return supervise(self.data_dir)

    def cancel_pending(self, task_id):
        """Cancel an unstarted owned task, preserving generation and receipt.

        The operator may stop queued work even when its grant was revoked.
        A running attempt is not signalled by an unverified recorded PID.
        """
        with Runtime(self.data_dir) as rt:
            old = rt.status(task_id)
            with self._slot(old['project']) as (marker, path):
                self._check(marker, path, old['project'])
                registered = rt.db.execute('SELECT workspace FROM projects WHERE id=?', (old['project'],)).fetchone()
                if registered is None or registered['workspace'] != str(path):
                    raise ValueError('runtime workspace mismatch')
                with rt.attempt_lock(old['attempt']) as acquired:
                    if not acquired:
                        raise ValueError('worker owns attempt; cancellation not confirmed')
                    with rt.transaction():
                        current = rt.status(task_id)
                        if current['attempt'] != old['attempt']:
                            raise ValueError('attempt changed')
                        if current['state'] == 'cancelled':
                            return current
                        if current['state'] not in ('queued', 'claimed'):
                            raise ValueError('only unstarted attempts may be cancelled')
                        rt.db.execute("UPDATE attempts SET state='cancelled' WHERE id=?",
                                      (current['attempt'],))
                        rt.db.execute("UPDATE tasks SET state='cancelled' WHERE id=?", (task_id,))
                        rt.event(task_id, current['generation'], 'cancelled',
                                 {'attempt': current['attempt'], 'reason': 'operator_cancelled_before_start'})
                    return rt.status(task_id)

    def cleanup(self, project):
        """Remove only an owned, clean checkout with no unresolved tasks."""
        with self._slot(project) as (marker, path):
            receipt = self._check(marker, path, project)
            with Runtime(self.data_dir) as rt:
                registered = rt.db.execute('SELECT workspace FROM projects WHERE id=?', (project,)).fetchone()
                if registered and registered['workspace'] != str(path):
                    raise ValueError('runtime workspace mismatch')
                if rt.db.execute("SELECT 1 FROM tasks WHERE project=? AND state NOT IN ('completed','cancelled')",
                                 (project,)).fetchone():
                    raise ValueError('unresolved or retryable task remains')
            if self._git(path, 'rev-parse', 'HEAD').strip() != receipt['revision']:
                raise ValueError('checkout has new commits; preserve them explicitly')
            if self._git(path, 'status', '--porcelain', '--untracked-files=all', '--ignored'):
                raise ValueError('checkout contains changes or generated files')
            # No --force: Git independently refuses dirty or locked worktrees.
            self._git(receipt['repo'], 'worktree', 'remove', str(path))
            # Persist the original receipt instead of releasing this retired slot
            # identity for reuse; Runtime retains project, task and result history.
