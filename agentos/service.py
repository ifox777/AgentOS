"""Opt-in local event consumer; no provider integration is implied."""
import fcntl
import json
import os
import select
import stat
import subprocess
import sys
from pathlib import Path

from .runtime import Runtime, canonical, private_open, directory
from .authority import delivery_approval, check_terminal

CONSUMER = 'service:leader'


def schema(rt):
    with rt.transaction():
        rt.db.execute('CREATE TABLE IF NOT EXISTS service_config (id INTEGER PRIMARY KEY CHECK(id=1), uid INTEGER NOT NULL, session TEXT NOT NULL, argv TEXT NOT NULL, enabled INTEGER NOT NULL)')
        if 'mode' not in {r['name'] for r in rt.db.execute('PRAGMA table_info(service_config)')}:
            rt.db.execute("ALTER TABLE service_config ADD COLUMN mode TEXT NOT NULL DEFAULT 'runtime'")
        rt.db.execute('CREATE TABLE IF NOT EXISTS service_delivery (event TEXT PRIMARY KEY REFERENCES events(id), state TEXT NOT NULL, detail TEXT NOT NULL)')
        rt.db.execute('CREATE TABLE IF NOT EXISTS service_checkpoint (id INTEGER PRIMARY KEY CHECK(id=1), event_row INTEGER NOT NULL)')
        rt.db.execute('INSERT OR IGNORE INTO service_checkpoint VALUES(1,0)')


def configure(root, session, argv, approved, *, team_inbox=False):
    if not approved or not session or not argv or not Path(argv[0]).is_absolute() or any(not isinstance(x, str) or not x for x in argv):
        raise ValueError('explicit approval, session and absolute adapter argv required')
    if team_inbox:
        from .localcontrol import LocalControl
        if not {'{session}', '{seq}', '{receipt}'}.issubset(argv):
            raise ValueError('team adapter needs session, sequence and receipt')
        with LocalControl(root) as control:
            control._authorize_session(control.session(session))
    with Runtime(root) as rt:
        schema(rt)
        fd=None
        try:
            with rt.transaction():
                old=rt.db.execute('SELECT mode FROM service_config WHERE id=1').fetchone()
                if team_inbox or (old and old['mode']=='team'):
                    fd=private_open(rt.root/'service.lock',os.O_CREAT|os.O_RDWR)
                    try:
                        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise ValueError('stop the service before changing a team binding')
                if rt.db.execute("SELECT 1 FROM service_delivery WHERE state IN ('started','unknown')").fetchone():
                    raise ValueError('resolve unknown effects before changing binding')
                rt.db.execute('INSERT OR REPLACE INTO service_config(id,uid,session,argv,enabled,mode) VALUES(1,?,?,?,1,?)', (os.getuid(),session,canonical(argv),'team' if team_inbox else 'runtime'))
                rt.db.execute("DELETE FROM service_delivery WHERE state='denied'")
        finally:
            if fd is not None:
                os.close(fd)
    notify(root)
    return {'configured': True, 'uid': os.getuid(), 'session': session, 'mode': 'team' if team_inbox else 'runtime'}


def fifo(rt):
    path = rt.root / 'service.fifo'
    try:
        os.mkfifo(path, 0o600)
    except FileExistsError:
        pass
    info = path.lstat()
    if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe notification FIFO')
    return path


def notify(root, value=b'w'):
    with Runtime(root) as rt:
        path = fifo(rt)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except OSError:
            return False
        try:
            info = os.fstat(fd)
            if not stat.S_ISFIFO(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError('unsafe notification FIFO')
            os.write(fd, value)
        finally:
            os.close(fd)
        return True


def process_team(rt, cfg):
    """Offer existing LocalControl receipts to an explicitly bound receiver.

    The receiver must deduplicate by receipt before any logical effect and
    explicitly ACK through LocalControl. A failed/missing ACK remains pending;
    only a FIFO notification, startup or explicit resume causes a replay.
    """
    from .localcontrol import LocalControl
    if not cfg['enabled'] or cfg['uid'] != os.getuid():
        return
    with LocalControl(rt.root) as control:
        session=cfg['session']
        try:
            control._authorize_session(control.session(session))
        except (ValueError,OSError):
            return
        high=control.db.execute('SELECT COALESCE(MAX(seq),0) FROM lc_events').fetchone()[0]
        after=0
        while after < high:
            events=control.pending_messages(session,after=after)
            if not events:
                break
            for event in events:
                after=event['seq']
                if after > high:
                    return
                current=rt.db.execute('SELECT * FROM service_config WHERE id=1').fetchone()
                if current is None or dict(current)!=dict(cfg):
                    return
                try:
                    receipt=control.consume(session,after)
                except (ValueError,OSError):
                    return
                if receipt['acked']:
                    continue
                replacements={'{session}':session,'{seq}':str(after),'{receipt}':receipt['receipt']}
                argv=[replacements.get(x,x) for x in json.loads(cfg['argv'])]
                try:
                    subprocess.run(argv,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL,cwd=directory(rt.root/'service-work'),
                                   env={'PATH':os.defpath,'LANG':'C.UTF-8'},timeout=30,check=False)
                except (OSError,subprocess.TimeoutExpired):
                    pass
                # ACK is the existing durable LocalControl receipt, not the
                # executable exit code. Stop on unavailability to preserve order.
                if not control._receipt(after)['acked']:
                    return


def process(rt):
    schema(rt)
    cfg=rt.db.execute('SELECT * FROM service_config WHERE id=1').fetchone()
    if cfg and cfg['mode']=='team':
        process_team(rt,cfg)
        return
    # On a restart, a launched adapter without a persisted result has an unknown effect.
    with rt.transaction():
        rt.db.execute("UPDATE service_delivery SET state='unknown', detail='adapter outcome unknown; explicit resolution required' WHERE state='started'")
    rows = rt.db.execute("SELECT rowid, * FROM events WHERE kind IN ('completed','failed','uncertain','cancelled') ORDER BY rowid").fetchall()
    for event in rows:
        prior = rt.db.execute('SELECT state FROM service_delivery WHERE event=?', (event['id'],)).fetchone()
        if prior and prior['state'] == 'success':
            rt.ack(event['id'], CONSUMER)
            continue
        if prior and prior['state'] in ('unknown','denied'):
            continue
        try:
            # Delivery authorization is separate from task execution. A
            # terminal generation and its bound grant must still be current.
            with delivery_approval(rt, event):
                receipt = rt.consume(event['id'], CONSUMER)
                with rt.transaction():
                    check_terminal(rt, event)
                    cfg = rt.db.execute('SELECT * FROM service_config WHERE id=1').fetchone()
                    if cfg and cfg['mode']!='runtime':
                        return
                    if not cfg or not cfg['enabled'] or cfg['uid'] != os.getuid() or not cfg['session']:
                        raise PermissionError('missing approved local binding')
                    # Persist the invocation intent before releasing approval.
                    rt.db.execute("INSERT OR REPLACE INTO service_delivery VALUES(?, 'started', 'adapter invocation pending')", (event['id'],))
        except (ValueError, OSError) as exc:
            with rt.transaction():
                rt.db.execute("INSERT OR REPLACE INTO service_delivery VALUES(?, 'denied', ?)", (event['id'], 'terminal event or local approval not current'))
            continue
        replacements = {'{session}': cfg['session'], '{event}': event['id'], '{task}': event['task'], '{receipt}': receipt['receipt'], '{generation}': str(event['generation'])}
        argv = [replacements.get(x, x) for x in json.loads(cfg['argv'])]
        try:
            result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    cwd=directory(rt.root / 'service-work'), env={'PATH': os.defpath, 'LANG': 'C.UTF-8'}, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            with rt.transaction():
                rt.db.execute("UPDATE service_delivery SET state='unknown', detail=? WHERE event=?", (type(exc).__name__, event['id']))
            continue
        if result.returncode != 0:
            with rt.transaction():
                rt.db.execute("UPDATE service_delivery SET state='unknown', detail=? WHERE event=?", ('adapter exited '+str(result.returncode), event['id']))
            continue
        with rt.transaction():
            rt.db.execute("UPDATE service_delivery SET state='success', detail='adapter exited zero' WHERE event=?", (event['id'],))
            rt.db.execute('UPDATE service_checkpoint SET event_row=MAX(event_row,?) WHERE id=1', (event['rowid'],))
        rt.ack(event['id'], CONSUMER)


def serve(root):
    with Runtime(root) as rt:
        fd = private_open(rt.root / 'service.lock', os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            pipe = os.open(fifo(rt), os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                process(rt)
                while True:
                    select.select([pipe], [], [])
                    data = os.read(pipe, 65536)
                    if b's' in data:
                        break
                    process(rt)
            finally:
                os.close(pipe)
        finally:
            os.close(fd)


def status(root):
    with Runtime(root) as rt:
        schema(rt)
        fd = private_open(rt.root / 'service.lock', os.O_CREAT | os.O_RDWR)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                running = False
            except BlockingIOError:
                running = True
        finally:
            os.close(fd)
        cfg = rt.db.execute('SELECT uid,session,enabled,mode FROM service_config WHERE id=1').fetchone()
        return {'running': running, 'binding': dict(cfg) if cfg else None,
                'checkpoint': rt.db.execute('SELECT event_row FROM service_checkpoint WHERE id=1').fetchone()[0],
                'deliveries': [dict(r) for r in rt.db.execute('SELECT * FROM service_delivery ORDER BY rowid')]}


def start(root):
    with Runtime(root) as rt:
        fifo(rt)
        root = str(rt.root)
    if status(root)['running']:
        return {'started': False, 'running': True}
    env = {'PATH': os.defpath, 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
    # The package's parent is used for both source checkout and installed CLI.
    env['PYTHONPATH'] = str(Path(__file__).resolve().parents[1])
    proc = subprocess.Popen([sys.executable, '-m', 'agentos', '--data-dir', root, '_service-run'], env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return {'started': True, 'pid': proc.pid}


def resolve(root, event, outcome):
    if outcome not in ('succeeded','retry'):
        raise ValueError('explicit outcome required')
    with Runtime(root) as rt:
        schema(rt)
        with rt.transaction():
            row = rt.db.execute('SELECT state FROM service_delivery WHERE event=?', (event,)).fetchone()
            if not row or row['state'] != 'unknown':
                raise ValueError('event is not unknown')
            if outcome == 'succeeded':
                rt.db.execute("UPDATE service_delivery SET state='success', detail='operator confirmed success' WHERE event=?", (event,))
                rt.db.execute('UPDATE service_checkpoint SET event_row=MAX(event_row,(SELECT rowid FROM events WHERE id=?)) WHERE id=1', (event,))
            else:
                rt.db.execute('DELETE FROM service_delivery WHERE event=?', (event,))
        if outcome == 'succeeded':
            rt.ack(event, CONSUMER)
    notify(root)
    return {'resolved': outcome}
