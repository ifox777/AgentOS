"""Command line interface."""
import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from .store import Store
from . import __version__


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "error: invalid arguments\n")


def runtime_command(args, command_argv):
    # Keep POSIX-specific runtime imports out of the legacy ledger path.
    from .runtime import Runtime, supervise, worker
    if args.command == "supervise":
        return supervise(args.data_dir, args.watch)
    if args.command == "_runtime-worker":
        worker(args.data_dir, args.attempt)
        return {"ok": True}
    with Runtime(args.data_dir) as runtime:
        if args.command == "submit":
            if command_argv is None:
                raise ValueError("use -- before explicit argv")
            from .authority import is_protected
            if is_protected(runtime.root):
                raise PermissionError("protected profile requires route-submit")
            return runtime.submit(args.project, args.workspace, args.key, command_argv, args.timeout)
        if args.command == "task-status":
            return runtime.status(args.task)
        if args.command == "task-result":
            return runtime.result(args.task)
        if args.command == "runtime-events":
            return runtime.events(args.consumer)
        if args.command == "runtime-consume":
            return runtime.consume(args.event, args.consumer)
        if args.command == "runtime-ack":
            runtime.ack(args.event, args.consumer)
            return {"ok": True}
        if args.command == "runtime-reconcile":
            runtime.reconcile()
            return {"ok": True}
        if args.command == "runtime-retry":
            return runtime.retry(args.task, args.accept_possible_duplicate_effects)
        if args.command == "runtime-cancel":
            return runtime.request_cancel(args.task, args.attempt, args.generation)
        raise ValueError("invalid runtime command")


def main(argv=None):
    p=SafeParser(prog='agentos')
    p.add_argument('--version', action='version', version=__version__)
    p.add_argument('--data-dir', default=os.environ.get('XDG_DATA_HOME', str(Path.home()/'.local/share'))+'/agentos')
    s=p.add_subparsers(dest='command',required=True)
    s.add_parser('authority-protect')
    for name in ('authority-grant','authority-revoke'):
        a=s.add_parser(name); a.add_argument('--project',required=True); a.add_argument('--team',required=True); a.add_argument('--role',required=True)
    a=s.add_parser('service-configure'); a.add_argument('--session', required=True); a.add_argument('--approve-local-binding', action='store_true'); a.add_argument('--team-inbox', action='store_true'); a.add_argument('adapter', nargs=argparse.REMAINDER)
    for name in ('service-start','service-status','service-stop','service-resume','_service-run'):
        s.add_parser(name)
    a=s.add_parser('service-resolve'); a.add_argument('event'); a.add_argument('--outcome', choices=('succeeded','retry'), required=True)
    s.add_parser('init')
    a=s.add_parser('user-add'); a.add_argument('name')
    a=s.add_parser('team-add'); a.add_argument('name'); a.add_argument('--owner',required=True)
    a=s.add_parser('role-add'); a.add_argument('name'); a.add_argument('--team',required=True)
    a=s.add_parser('route-show'); a.add_argument('project'); a.add_argument('--key',required=True)
    a=s.add_parser('route-submit'); a.add_argument('project'); a.add_argument('--workspace',required=True); a.add_argument('--key',required=True); a.add_argument('--catalog',required=True); a.add_argument('--request',required=True); a.add_argument('--team',required=True); a.add_argument('--role',required=True); a.add_argument('--timeout',type=float,default=30)
    a=s.add_parser('project'); a.add_argument('name'); a.add_argument('workspace')
    a=s.add_parser('dispatch'); a.add_argument('project'); a.add_argument('revision'); a.add_argument('assignment'); a.add_argument('--key',required=True)
    for name in ('checkpoint','complete','stop','approval'):
        a=s.add_parser(name); a.add_argument('run'); a.add_argument('attempt')
        if name in ('checkpoint','complete'): a.add_argument('value')
    a=s.add_parser('retry'); a.add_argument('run')
    s.add_parser('events'); a=s.add_parser('ack'); a.add_argument('event')
    s.add_parser('reconcile'); s.add_parser('diagnostics'); s.add_parser('export')
    a=s.add_parser('submit', help='queue explicit local argv after --')
    a.add_argument('project'); a.add_argument('--workspace',required=True); a.add_argument('--key',required=True); a.add_argument('--timeout',type=float,default=30)
    a=s.add_parser('supervise', help='launch claimed local workers and reconcile durable state')
    group=a.add_mutually_exclusive_group(); group.add_argument('--once',action='store_true'); group.add_argument('--watch',action='store_true')
    a=s.add_parser('task-status'); a.add_argument('task')
    a=s.add_parser('task-result'); a.add_argument('task')
    a=s.add_parser('runtime-events'); a.add_argument('--consumer',required=True)
    for name in ('runtime-consume','runtime-ack'):
        a=s.add_parser(name); a.add_argument('event'); a.add_argument('--consumer',required=True)
    s.add_parser('runtime-reconcile')
    a=s.add_parser('runtime-retry'); a.add_argument('task'); a.add_argument('--accept-possible-duplicate-effects',action='store_true')
    a=s.add_parser('runtime-cancel'); a.add_argument('task'); a.add_argument('--attempt',required=True); a.add_argument('--generation',type=int,required=True)
    a=s.add_parser('_runtime-worker'); a.add_argument('attempt')
    raw=list(sys.argv[1:] if argv is None else argv)
    command_argv=None
    command_index=0
    while command_index < len(raw):
        item=raw[command_index]
        if item=='--data-dir':
            command_index+=2
        elif item.startswith('--data-dir='):
            command_index+=1
        else:
            break
    if command_index < len(raw) and raw[command_index] in ('submit','route-submit') and '--' in raw[command_index+1:]:
        sep=raw.index('--',command_index+1)
        args=p.parse_args(raw[:sep])
        command_argv=raw[sep+1:]
    else:
        args=p.parse_args(raw)
    store=None
    try:
        if args.command.startswith('authority-'):
            from . import authority
            if args.command == 'authority-protect':
                authority.protect(args.data_dir)
            elif args.command == 'authority-grant':
                authority.grant(args.data_dir, args.project, args.team, args.role)
            else:
                authority.revoke(args.data_dir, args.project, args.team, args.role)
            result={'ok': True}
        elif args.command.startswith('service-') or args.command == '_service-run':
            from . import service
            if args.command == 'service-configure':
                adapter = args.adapter[1:] if args.adapter and args.adapter[0] == '--' else args.adapter
                result = service.configure(args.data_dir, args.session, adapter, args.approve_local_binding, team_inbox=args.team_inbox)
            elif args.command == 'service-start': result = service.start(args.data_dir)
            elif args.command == 'service-status': result = service.status(args.data_dir)
            elif args.command == 'service-stop': result = {'signalled': service.notify(args.data_dir, b's')}
            elif args.command == 'service-resume': result = {'signalled': service.notify(args.data_dir)}
            elif args.command == 'service-resolve': result = service.resolve(args.data_dir, args.event, args.outcome)
            else: service.serve(args.data_dir); result = {'ok': True}
        elif args.command in ('init','user-add','team-add','role-add','route-show','route-submit'):
            from .coordinator import Coordinator
            coordinator=Coordinator(args.data_dir)
            try:
                if args.command=='init': result={'ok': True}
                elif args.command=='user-add': result=coordinator.identity('user',args.name)
                elif args.command=='team-add': result=coordinator.identity('team',args.name,args.owner)
                elif args.command=='role-add': result=coordinator.identity('role',args.name,args.team)
                elif args.command=='route-show': result=coordinator.route(args.project,args.key)
                else: result=coordinator.submit(args.project,args.workspace,args.key,args.catalog,args.request,command_argv,args.timeout,args.team,args.role)
            finally: coordinator.close()
        elif args.command in ('submit','supervise','task-status','task-result','runtime-events','runtime-consume','runtime-ack','runtime-reconcile','runtime-retry','runtime-cancel','_runtime-worker'):
            result=runtime_command(args,command_argv)
        else:
            store=Store(Path(args.data_dir)/'ledger.sqlite3')
            if args.command=='project': store.project(args.name,args.workspace); result={'ok':True}
            elif args.command=='dispatch': result=store.dispatch(args.project,args.revision,args.assignment,args.key)
            elif args.command in ('checkpoint','complete','stop','approval'): store.transition(args.run,args.attempt,args.command,getattr(args,'value',None)); result={'ok':True}
            elif args.command=='retry': result={'attempt':store.retry(args.run)}
            elif args.command=='events': result=store.events()
            elif args.command=='ack': store.ack(args.event); result={'ok':True}
            elif args.command=='reconcile': store.reconcile(); result={'ok':True}
            elif args.command=='diagnostics': result={'schema':store.db.execute('PRAGMA user_version').fetchone()[0], 'external_checks':'unverified'}
            else: result={'schema':1,'projects':[{'id':r[0]} for r in store.db.execute('SELECT id FROM projects')], 'runs':[{'id':r[0],'state':r[1]} for r in store.db.execute('SELECT id,state FROM runs')]}
        print(json.dumps(result,sort_keys=True)); return 0
    except (ValueError, sqlite3.Error, OSError, ImportError):
        print('error: operation failed',file=sys.stderr); return 1
    finally:
        if store is not None: store.close()


if __name__=='__main__': sys.exit(main())
