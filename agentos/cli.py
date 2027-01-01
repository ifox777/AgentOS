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

def main(argv=None):
    p=SafeParser(prog='agentos')
    p.add_argument('--version', action='version', version=__version__)
    p.add_argument('--data-dir', default=os.environ.get('XDG_DATA_HOME', str(Path.home()/'.local/share'))+'/agentos')
    s=p.add_subparsers(dest='command',required=True)
    a=s.add_parser('project'); a.add_argument('name'); a.add_argument('workspace')
    a=s.add_parser('dispatch'); a.add_argument('project'); a.add_argument('revision'); a.add_argument('assignment'); a.add_argument('--key',required=True)
    for name in ('checkpoint','complete','stop','approval'):
        a=s.add_parser(name); a.add_argument('run'); a.add_argument('attempt');
        if name in ('checkpoint','complete'): a.add_argument('value')
    a=s.add_parser('retry'); a.add_argument('run')
    s.add_parser('events'); a=s.add_parser('ack'); a.add_argument('event')
    s.add_parser('reconcile'); s.add_parser('diagnostics'); s.add_parser('export')
    args=p.parse_args(argv)
    store=None
    try:
        store=Store(Path(args.data_dir)/'ledger.sqlite3')
        if args.command=='project': store.project(args.name,args.workspace); result={'ok':True}
        elif args.command=='dispatch': result=store.dispatch(args.project,args.revision,args.assignment,args.key)
        elif args.command in ('checkpoint','complete','stop','approval'): store.transition(args.run,args.attempt,args.command,getattr(args,'value',None)); result={'ok':True}
        elif args.command=='retry': result={'attempt':store.retry(args.run)}
        elif args.command=='events': result=store.events()
        elif args.command=='ack': store.ack(args.event); result={'ok':True}
        elif args.command=='reconcile': store.reconcile(); result={'ok':True}
        elif args.command=='diagnostics': result={'schema':store.db.execute('PRAGMA user_version').fetchone()[0], 'external_checks':'unverified'}
        else: result={'schema':1,'projects':[{'id':r[0]} for r in store.db.execute('SELECT id FROM projects')], 'runs':[{'id':r[0], 'state':r[1]} for r in store.db.execute('SELECT id,state FROM runs')]}
        print(json.dumps(result,sort_keys=True)); return 0
    except (ValueError, sqlite3.Error, OSError):
        print('error: operation failed',file=sys.stderr); return 1
    finally:
        if store is not None: store.close()

if __name__=='__main__': sys.exit(main())
