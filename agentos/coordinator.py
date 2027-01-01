"""Local first-use and durable route selection for explicit subprocesses."""
import json
import os
import sqlite3
from dataclasses import asdict
from pathlib import Path
from .routing import Catalog, Request, plan, next_route, _read_json
from .runtime import Runtime, private_open, check_private
from .authority import authorize, bind_work


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


class Coordinator:
    def __init__(self, data_dir):
        # Runtime owns validation of the state directory and its permissions.
        self.runtime = Runtime(data_dir)
        path = self.runtime.root / 'coordinator.sqlite3'
        try:
            fd = private_open(path, os.O_CREAT | os.O_RDWR)
            try:
                for suffix in ('-wal','-shm','-journal'):
                    try:
                        check_private(Path(str(path)+suffix).lstat(), single_link=True)
                    except FileNotFoundError:
                        pass
                self.db = sqlite3.connect(str(path))
            finally:
                os.close(fd)
        except BaseException:
            self.runtime.db.close()
            raise
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS identities(kind TEXT NOT NULL, name TEXT NOT NULL, parent TEXT NOT NULL, PRIMARY KEY(kind,name,parent));
        CREATE TABLE IF NOT EXISTS routed(project TEXT NOT NULL, key TEXT NOT NULL, catalog TEXT NOT NULL, request TEXT NOT NULL,
            plan TEXT NOT NULL, selection TEXT NOT NULL, argv TEXT NOT NULL, workspace TEXT NOT NULL, timeout REAL NOT NULL, team TEXT NOT NULL, role TEXT NOT NULL, task TEXT,
            PRIMARY KEY(project,key));
        ''')

    def close(self):
        self.db.close()
        self.runtime.db.close()

    def identity(self, kind, name, parent=''):
        if not name or not name.strip() or (kind != 'user' and not parent):
            raise ValueError('identity required')
        required = {'team': 'user', 'role': 'team'}.get(kind)
        if required and not self.db.execute('SELECT 1 FROM identities WHERE kind=? AND name=?', (required, parent)).fetchone():
            raise ValueError('unknown parent')
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO identities VALUES(?,?,?)', (kind,name,parent))
        return {'kind': kind, 'name': name, 'parent': parent}

    def submit(self, project, workspace, key, catalog_path, request_path, argv, timeout, team, role):
        if not argv:
            raise ValueError('argv required')
        if not self.db.execute("SELECT 1 FROM identities WHERE kind='role' AND name=? AND parent=?", (role,team)).fetchone():
            raise ValueError('unknown team role')
        grant_id = authorize(self.runtime.root, project, team, role)
        catalog_raw, request_raw = _read_json(catalog_path), _read_json(request_path)
        catalog_text = Path(catalog_path).read_text(encoding='utf-8')
        request_text = Path(request_path).read_text(encoding='utf-8')
        if json.loads(catalog_text) != catalog_raw or json.loads(request_text) != request_raw:
            raise ValueError('routing inputs changed')
        catalog, request = Catalog.from_dict(catalog_raw), Request.from_dict(request_raw)
        route_plan = plan(catalog, request)
        selected = next_route(route_plan, [])
        selection = asdict(selected)
        replacements = {'{provider}': selected.provider, '{model}': selected.model, '{effort}': selected.effort}
        resolved = [replacements.get(item,item) for item in argv]
        # Persist the original exact JSON values before creating any runtime attempt.
        values = (catalog_text, request_text, canonical(route_plan.to_dict()), canonical(selection),
                  canonical(resolved), str(Path(workspace).resolve(strict=True)), timeout, team, role)
        with self.db:
            row = self.db.execute('SELECT catalog,request,plan,selection,argv,workspace,timeout,team,role FROM routed WHERE project=? AND key=?', (project,key)).fetchone()
            if row is not None and row != values:
                raise ValueError('routing key conflict')
            if row is None:
                self.db.execute('INSERT INTO routed(project,key,catalog,request,plan,selection,argv,workspace,timeout,team,role) VALUES(?,?,?,?,?,?,?,?,?,?,?)', (project,key,*values))
        result = self.runtime.submit(project,workspace,key,resolved,timeout)
        bind_work(self.runtime.root, result['id'], project, team, role, grant_id)
        with self.db:
            self.db.execute('UPDATE routed SET task=? WHERE project=? AND key=?', (result['id'],project,key))
        return {'task': result, 'selected_route': selection, 'plan_digest': route_plan.digest}

    def route(self, project, key):
        row = self.db.execute('SELECT catalog,request,plan,selection,task,team,role FROM routed WHERE project=? AND key=?', (project,key)).fetchone()
        if row is None:
            raise ValueError('unknown route')
        return {'catalog':json.loads(row[0]), 'request':json.loads(row[1]), 'plan':json.loads(row[2]), 'selected_route':json.loads(row[3]), 'task':row[4], 'team':row[5], 'role':row[6]}
