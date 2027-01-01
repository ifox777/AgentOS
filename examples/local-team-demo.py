#!/usr/bin/env python3
"""Offline local team: separate worktrees, actual CLI work and durable handoff."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def demonstrate(root, git):
    root=Path(root).resolve()
    repo=root/"fixture"; repo.mkdir()
    state=root/"state"; worktrees=root/"worktrees"
    env={"PATH":os.defpath,"LANG":"C.UTF-8","GIT_CONFIG_GLOBAL":"/dev/null","GIT_CONFIG_NOSYSTEM":"1"}
    def g(*args):
        return subprocess.check_output([git,"-c","core.hooksPath=/dev/null","-C",str(repo),*args],env=env,text=True,stderr=subprocess.PIPE,timeout=30).strip()
    g("init","-q")
    (repo/"README.md").write_text("AgentOS local team fixture\n",encoding="utf-8")
    g("add","README.md")
    g("-c","user.name=Demo","-c","user.email=demo@example.invalid","commit","-qm","fixture")
    revision=g("rev-parse","HEAD")
    def cli(module,*args):
        return json.loads(subprocess.check_output([sys.executable,"-m",module,"--data-dir",str(state),*map(str,args)],
                                                 text=True,cwd=root,timeout=60))
    def a(*args): return cli("agentos",*args)
    def t(*args): return cli("agentos.localteam",*args)
    def r(verb,*args): return t(verb,"--worktree-root",worktrees,"--git",git,*args)
    a("init"); a("user-add","operator"); a("team-add","builders","--owner","operator")
    for role in ("manager","reviewer"): a("role-add",role,"--team","builders")
    a("authority-protect")
    for project,role in (("demo","manager"),("demo","reviewer"),("demo/lead","manager"),("demo/review","reviewer")):
        a("authority-grant","--project",project,"--team","builders","--role",role)
    lead=t("open","demo","builders","lead","manager","lead:v1","--trust-profile")
    worker=t("open","demo","builders","reviewer","reviewer","review:v1","--manager",lead["id"],"--trust-profile")
    sessions=[lead["id"],worker["id"]]
    workspaces=[r("prepare",sid,slot,repo,revision,"--trust-local")["workspace"]
                for sid,slot in zip(sessions,("demo/lead","demo/review"))]
    assert len(set(workspaces))==2
    msg=t("message",worker["id"],"correction-1","Check README title directly","--sender",lead["id"])
    assert t("inbox",worker["id"])==[msg]
    receipt=t("consume",worker["id"],msg["seq"])
    assert t("consume",worker["id"],msg["seq"])==receipt
    command=[sys.executable,"-c","import json,os,sys,pathlib; print(json.dumps({'pid':os.getpid(),'cwd':os.getcwd(),'title':pathlib.Path('README.md').read_text().strip(),'instruction':sys.argv[1]}))"]
    tasks=[]
    for sid,slot,instruction in zip(sessions,("demo/lead","demo/review"),("Summarize fixture",msg["payload"]["text"])):
        args=("submit",sid,slot,"first","--trust-local","--",*command,instruction)
        result=r(*args)["task"]
        assert r(*args)["task"]["id"]==result["id"]
        tasks.append(result["id"])
    r("run")
    outputs=[]
    for sid,task,workspace in zip(sessions,tasks,workspaces):
        res=a("task-result",task); assert res["returncode"]==0 and res["state"]=="completed"
        out=json.loads(res["stdout"]); assert out["cwd"]==workspace
        outputs.append(out)
        linked=t("record-result",sid,"completed",task)
        assert t("record-result",sid,"completed",task)==linked
        check=t("checkpoint",sid,"checkpoint-1",out["title"],"Review complete","--task",task,"--through",linked["seq"])
        assert t("latest-checkpoint",sid)==check
        assert len(t("tasks",sid))==1
    assert outputs[0]["pid"]!=outputs[1]["pid"] and outputs[1]["instruction"]==msg["payload"]["text"]
    assert t("ack",worker["id"],msg["seq"],receipt["receipt"])["acked"]
    assert not t("inbox",worker["id"])
    events=[e for e in a("runtime-events","--consumer","operator") if e["kind"]=="completed"]
    assert len(events)==2
    for event in events:
        first=a("runtime-consume",event["id"],"--consumer","operator")
        assert a("runtime-consume",event["id"],"--consumer","operator")==first
        a("runtime-ack",event["id"],"--consumer","operator")
    # Explicit bounded cancellation only before launch. The task is never run.
    stopped=r("submit",worker["id"],"demo/review","pending-stop","--trust-local","--",*command,"must not execute")["task"]
    assert r("cancel-pending",stopped["id"])["state"]=="cancelled"
    r("run")
    assert a("task-status",stopped["id"])["state"]=="cancelled"
    assert not [e for e in a("runtime-events","--consumer","operator") if e["kind"]=="completed"]
    assert t("open","demo","builders","reviewer","reviewer","review:v1","--manager",lead["id"],"--trust-profile")==worker
    assert t("latest-checkpoint",worker["id"])["payload"]["work"]["task"]==tasks[1]
    assert g("rev-parse","HEAD")==revision
    assert not g("status","--porcelain")
    for slot in ("demo/lead","demo/review"): r("cleanup",slot)
    return {"sessions":2,"separate_worktrees":True,"separate_processes":True,"completed":2,"direct_message_delivered":True,
            "receipt_ack_stable":True,"checkpoint_reopened":True,"cancelled_before_launch":1,"duplicate_completed":0,
            "provider_calls":0,"source_checkout_unchanged":True}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--git",required=True,help="trusted absolute Git executable")
    args=parser.parse_args()
    git=Path(args.git)
    if not git.is_absolute() or not git.is_file() or not os.access(git,os.X_OK):
        parser.error("provide a trusted absolute Git executable")
    with tempfile.TemporaryDirectory(prefix="agentos-local-team-") as root:
        print(json.dumps(demonstrate(root,str(git)),sort_keys=True))


if __name__=="__main__":
    main()
