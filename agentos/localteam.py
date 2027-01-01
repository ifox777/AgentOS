"""One installed entry point for explicit local participant execution."""
from argparse import ArgumentParser
import json
from pathlib import Path
import subprocess
import sys

from .localcontrol import LocalControl, WorkRef
from .localrunner import LocalRunner
from .runtime import Runtime


def _work(control, task):
    return WorkRef.from_status(control.runtime.status(task))


def main(argv=None):
    p=ArgumentParser(prog="agentos-team", description=__doc__)
    p.add_argument("--data-dir",required=True)
    s=p.add_subparsers(dest="command",required=True)
    a=s.add_parser("open")
    for x in ("project","team","participant","role","profile"): a.add_argument(x)
    a.add_argument("--manager"); a.add_argument("--trust-profile",action="store_true")
    a=s.add_parser("session"); a.add_argument("session")
    a=s.add_parser("message")
    for x in ("session","key","text"): a.add_argument(x)
    a.add_argument("--sender")
    for verb in ("events","inbox","tasks","latest-checkpoint"):
        a=s.add_parser(verb); a.add_argument("session")
    for verb in ("consume","ack"):
        a=s.add_parser(verb); a.add_argument("session"); a.add_argument("seq",type=int)
        if verb=="ack": a.add_argument("receipt")
    a=s.add_parser("checkpoint")
    for x in ("session","key","summary","next_step"): a.add_argument(x)
    a.add_argument("--task"); a.add_argument("--through",type=int,default=0)
    a=s.add_parser("record-result"); a.add_argument("session"); a.add_argument("key"); a.add_argument("task")
    for verb in ("prepare","submit","run","cancel-pending","cancel","cleanup"):
        a=s.add_parser(verb); a.add_argument("--worktree-root",required=True); a.add_argument("--git",required=True)
        if verb in ("prepare","submit"):
            a.add_argument("session"); a.add_argument("slot"); a.add_argument("--trust-local",action="store_true")
        if verb=="prepare": a.add_argument("repo"); a.add_argument("revision")
        if verb=="submit":
            a.add_argument("key"); a.add_argument("--timeout",type=float,default=30)
        if verb in ("cancel-pending","cancel"): a.add_argument("task")
        if verb=="cleanup": a.add_argument("slot")
    raw=list(sys.argv[1:] if argv is None else argv)
    command_args=[]
    if "--" in raw:
        i=raw.index("--"); command_args=raw[i+1:]; raw=raw[:i]
    args=p.parse_args(raw)
    if command_args and args.command!="submit": p.error("command argv only accepted by submit")
    try:
        if args.command in ("run","cancel-pending","cancel","cleanup"):
            runner=LocalRunner(args.data_dir,args.worktree_root,git=args.git)
            if args.command=="run": result=runner.run_once()
            elif args.command=="cancel-pending": result=runner.cancel_pending(args.task)
            elif args.command=="cancel": result=runner.cancel(args.task)
            else: result=runner.cleanup(args.slot)
        else:
            with LocalControl(args.data_dir) as c:
                v=args.command
                if v=="open": result=c.open_session(args.project,args.team,args.participant,args.role,args.profile,manager=args.manager,trusted=args.trust_profile)
                elif v=="session": result=c.session(args.session)
                elif v=="message": result=c.send_message(args.session,args.key,args.text,sender=args.sender)
                elif v=="events": result=c.events(args.session)
                elif v=="inbox": result=c.pending_messages(args.session)
                elif v=="tasks": result=c.tasks(args.session)
                elif v=="latest-checkpoint": result=c.latest_checkpoint(args.session)
                elif v=="consume": result=c.consume(args.session,args.seq)
                elif v=="ack": result=c.ack(args.session,args.seq,args.receipt)
                elif v=="checkpoint": result=c.checkpoint(args.session,args.key,summary=args.summary,next_step=args.next_step,through=args.through,work=_work(c,args.task) if args.task else None)
                elif v=="record-result": result=c.record_result(args.session,args.key,_work(c,args.task))
                else:
                    session=c.session(args.session)
                    runner=LocalRunner(args.data_dir,args.worktree_root,git=args.git)
                    if v=="prepare":
                        c.register_slot(args.session,args.slot,trusted=args.trust_local)
                        result={"workspace":str(runner.prepare(args.slot,args.repo,args.revision,team=session["team"],role=session["role"],trusted=args.trust_local))}
                    else:
                        # Idempotent registration is deliberate; no implicit grant.
                        c.register_slot(args.session,args.slot,trusted=args.trust_local)
                        task=runner.submit(args.slot,args.key,command_args,timeout=args.timeout,team=session["team"],role=session["role"],trusted=args.trust_local)
                        ref=WorkRef.from_status(task)
                        association=c.bind_task(args.session,"task:"+ref.task+":"+str(ref.generation),ref)
                        result={"task":task,"association":association}
        print(json.dumps(result,sort_keys=True)); return 0
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        print("local team operation failed: "+str(exc),file=sys.stderr); return 1


if __name__=="__main__":
    sys.exit(main())
