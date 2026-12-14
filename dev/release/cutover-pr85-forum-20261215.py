#!/usr/bin/env python3
"""PR85 coordinated cutover; no schema migration, no wallet or DB rollback."""
import argparse
import fcntl
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

spec=importlib.util.spec_from_file_location("stage85",Path(__file__).with_name("stage-pr85-forum-20261215.py"))
stage=importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
prior,build=stage.prior,stage.build
require,dock,ins=prior.require,prior.dock,prior.ins
ORDER=("core","player","bot")
JOURNAL=stage.WORK/"cutover.json"
APPROVAL="DEPLOY_EXACT_PR85_THREE_SERVICES"
RESTORE="RESTORE_EXACT_PRE_PR85_THREE_SERVICES"

def load():
    raw=prior.private(stage.STAGED)
    m=json.loads(raw)
    require(m["phase"]=="STAGED" and m["source"]==stage.SOURCE and set(m["targets"])==set(ORDER),"staged release identity drift")
    prep=prior.private(build.MANIFEST)
    p=json.loads(prep)
    require(prior.digest(prep)==m["prepared_sha"] and p["source_ref"]==stage.SOURCE
            and p["status"]=="NON_DEPLOYED" and p["live"]==m["live"] and p["settings"]==m["settings"],"prepared release drift")
    require(prior.digest(prior.private(stage.PR77))==m["pr77_manifest_sha"],"reviewed PR77 manifest drift")
    require(set(m["live"])==set(stage.ROLES.values())|{"davarna-mysql","davarna-redis"},"unexpected service inventory")
    for role,r in m["targets"].items():
        name=stage.ROLES[role]
        candidate=p["candidates"][name]
        require(r["name"]==name and r["temporary"]==name+"-pr85-stage-"+stage.SOURCE[:8]
                and r["backup"]==name+"-rollback-pr85-"+r["old"][:12]
                and r["project"]=="davarna-pr85-"+role+"-"+stage.SOURCE[:8],"reserved names drift")
        require(all(re.fullmatch(r"[a-f0-9]{64}",r[k]) for k in ("old","new"))
                and r["old"]!=r["new"],"container ID drift")
        require([r["old"],r["old_image"],r["old_started"]]==m["live"][name]
                and r["old_image"]==candidate["old_image_id"]
                and r["image"]==candidate["candidate_image_id"] and r["tag"]==candidate["candidate_tag"]
                and r["hashes"]==candidate["asset_hashes"],"candidate manifest drift")
        require(prior.digest(prior.private(Path(r["override"])))==r["override_sha"],"stage override drift")
        prior.restart_arg(r["restart"])
    return m,prior.digest(raw)

def pair(r):
    old,new=ins(r["old"]),ins(r["new"])
    require((old["Id"],old["Image"])==(r["old"],r["old_image"])
            and (new["Id"],new["Image"])==(r["new"],r["image"]),"target identity drift: "+r["name"])
    require(old["Name"] in ("/"+r["name"],"/"+r["backup"])
            and new["Name"] in ("/"+r["name"],"/"+r["temporary"]),"target name drift")
    names=prior.names()
    for name in (r["name"],r["backup"],r["temporary"]):
        if name in names:
            require("/"+name in (old["Name"],new["Name"]),"unrelated container occupies reserved name")
    return old,new

def protected(m):
    for name in ("davarna-mysql","davarna-redis"):
        x=ins(name)
        require(prior.healthy(x) and [x["Id"],x["Image"],x["State"]["StartedAt"]]==m["live"][name],
                "protected DB/Redis service drift: "+name)

def quiet(m):
    prior.quiet()
    require(prior.settings()==m["settings"],"DB revision or Autopilot settings changed")
    rows=prior.sql_read("""
SELECT COUNT(*) FROM games WHERE status IN ('LOBBY','RUNNING');
SELECT COUNT(*) FROM game_autopilot_configs WHERE enabled=1;
SELECT COUNT(*) FROM app_settings WHERE k='game_autopilot_maintenance'
 AND JSON_UNQUOTE(JSON_EXTRACT(v_json,'$.paused'))='true';
""")
    require(rows==["0","0","1"],"close all lobbies; Autopilot must remain disabled and in maintenance")
    print("PASS: no open games and Autopilot maintenance enabled",flush=True)

def preflight(m,sha):
    require(not JOURNAL.exists(),"cutover journal exists; inspect before retry")
    effective=stage.reviewed_disabled_settings(m["settings"])
    p,prepared_sha=stage.prepared(allow_reviewed_disable=True)
    require(prepared_sha==m["prepared_sha"],"prepared manifest changed")
    for role in ORDER:
        r=m["targets"][role]
        old,new=pair(r)
        require(old["Name"]=="/"+r["name"] and new["Name"]=="/"+r["temporary"],"unexpected preflight names")
        require(prior.healthy(old) and old["State"]["StartedAt"]==r["old_started"]
                and old["HostConfig"]["RestartPolicy"]==r["restart"],"old runtime changed")
        stage.image_guard(r["name"],p["candidates"][r["name"]])
        stage.runtime_guard(old,new,r)
    protected(m)
    quiet(dict(m,settings=effective))
    old_hashes=prior.asset_hashes(stage.ROLES["player"])
    prior.served(old_hashes)
    new_hashes=dict(old_hashes)
    new_hashes.update(m["targets"]["player"]["hashes"])
    print("PASS: all three staged identities, hashes, runtime and protected services",flush=True)
    return {"stage_sha":sha,"source":stage.SOURCE,"old_hashes":old_hashes,"new_hashes":new_hashes,
            "staged_settings":m["settings"],"effective_settings":effective}

def effective_manifest(m,j):
    expected=stage.reviewed_disabled_settings(m["settings"])
    require(j["staged_settings"]==m["settings"] and j["effective_settings"]==expected,
            "reviewed settings transition journal drift")
    return dict(m,settings=expected)

def save(j,phase):
    record=dict(j,phase=phase)
    tmp=stage.WORK/"cutover.pending"
    require(not tmp.is_symlink(),"unsafe journal temporary path")
    with tmp.open("w") as stream:
        os.chmod(tmp,0o600)
        json.dump(record,stream,indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(tmp,JOURNAL)
    fd=os.open(stage.WORK,os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
    j["phase"]=phase
    print("PHASE="+phase,flush=True)

def stop(cid,role,clean):
    dock("update","--restart=no",cid)
    if ins(cid)["State"]["Running"]:
        dock("stop","--time","75" if role=="core" else "60",cid)
    s=ins(cid)["State"]
    require(not s["Running"] and not s.get("Restarting"),"service did not stop: "+role)
    if clean:
        require(not s.get("OOMKilled") and s["ExitCode"] in (0,143),"unclean service stop: "+role)

def ready(cid,r,image):
    deadline=time.monotonic()+150
    while time.monotonic()<deadline:
        x=ins(cid)
        require(x["Name"]=="/"+r["name"] and x["Image"]==image
                and x["State"]["Running"] and not x["State"].get("Restarting"),"unexpected process exit or identity drift: "+r["name"])
        if prior.healthy(x):
            net=x["NetworkSettings"]["Networks"]
            require(set(net)==set(r["aliases"]) and all(net[k]["IPAddress"] and set(v)<=set(net[k].get("Aliases") or [])
                    for k,v in r["aliases"].items()),"runtime network alias drift")
            return
        time.sleep(2)
    raise RuntimeError("health timeout: "+r["name"])

def bot_queue_ready(cid):
    code="import sqlite3; from pathlib import Path; p=Path('/app/storage/forum_outbox.sqlite3'); assert p.is_file(); db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True); assert {'jobs','announcement','live_state'} <= {r[0] for r in db.execute('SELECT name FROM sqlite_master')}; db.close()"
    deadline=time.monotonic()+90
    while time.monotonic()<deadline:
        require(prior.healthy(ins(cid)),"Bot stopped or became unhealthy")
        logs=subprocess.run(["docker","logs","--tail","250",cid],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=15)
        require(logs.returncode==0,"cannot inspect new Bot logs")
        require(b"notifier: loop iteration failed" not in logs.stdout,"new notifier reported loop failure; inspect logs privately")
        try:
            dock("exec",cid,"python","-c",code)
            print("PASS: persistent production outbox initialized; no test message sent",flush=True)
            return
        except RuntimeError:
            time.sleep(3)
    raise RuntimeError("Bot outbox initialization timeout")

def verify_all(m,j,new):
    for role in ORDER:
        r=m["targets"][role]
        old,candidate=pair(r)
        active,retained=(candidate,old) if new else (old,candidate)
        require(active["Name"]=="/"+r["name"] and prior.healthy(active),"active service unhealthy: "+role)
        require(not retained["State"]["Running"] and retained["HostConfig"]["RestartPolicy"]==prior.NO,"inactive service unexpectedly active")
        require(active["HostConfig"]["RestartPolicy"]==r["restart"],"active restart policy drift")
        if new:
            require({p:prior.asset_in(active["Id"],p) for p in r["hashes"]}==r["hashes"],"deployed file hash drift")
    prior.routes()
    prior.served(j["new_hashes"] if new else j["old_hashes"])
    require(prior.settings()==m["settings"],"database revision/settings drift")
    protected(m)

def rollback(m,j):
    # Restore the original app containers only. Never delete or rewind SQLite/MySQL.
    for role in ORDER: pair(m["targets"][role])
    save(j,"ROLLBACK")
    for role in reversed(ORDER):
        r=m["targets"][role]
        old,new=pair(r)
        stop(new["Id"],role,False)
        if new["Name"]=="/"+r["name"]:
            dock("rename",new["Id"],r["temporary"])
    for role in ORDER:
        r=m["targets"][role]
        old,new=pair(r)
        if old["Name"]!="/"+r["name"]:
            dock("rename",old["Id"],r["name"])
        if not ins(old["Id"])["State"]["Running"]:
            dock("start",old["Id"])
        ready(old["Id"],r,r["old_image"])
        dock("update","--restart="+prior.restart_arg(r["restart"]),old["Id"])
    verify_all(m,j,False)
    save(j,"ROLLED_BACK")

def switch(m,j):
    protected(m)
    quiet(m)
    save(j,"SWITCHING")
    try:
        # Stop ingress writers first, then Core. No concurrent Telegram polling.
        for role in reversed(ORDER):
            r=m["targets"][role]
            old,new=pair(r)
            stop(old["Id"],role,True)
            save(j,"STOPPED_"+role.upper())
        quiet(m)
        protected(m)
        for role in ORDER:
            r=m["targets"][role]
            old,new=pair(r)
            dock("rename",old["Id"],r["backup"])
            dock("rename",new["Id"],r["name"])
        for role in ORDER:
            r=m["targets"][role]
            if role=="bot":
                # Backend + Player must be healthy before enabling public notifier.
                prior.routes()
                prior.served(j["new_hashes"])
                quiet(m)
                protected(m)
            dock("start",r["new"])
            ready(r["new"],r,r["image"])
            if role=="bot":
                bot_queue_ready(r["new"])
            save(j,"STARTED_"+role.upper())
        for role in ORDER:
            r=m["targets"][role]
            dock("update","--restart="+prior.restart_arg(r["restart"]),r["new"])
        verify_all(m,j,True)
        save(j,"DEPLOYED")
    except BaseException:
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        try:
            rollback(m,j)
        except BaseException:
            save(j,"MANUAL_RECOVERY_REQUIRED")
        raise

def self_test():
    from unittest.mock import patch,Mock
    from contextlib import ExitStack
    g=sys.modules[__name__]
    targets={role:{"old":role+"-old","new":role+"-new","name":role,"temporary":role+"-temp",
                   "backup":role+"-backup","image":"image","restart":prior.NO} for role in ORDER}
    m={"targets":targets}
    for fail in (None,"core-new","player-new","bot-new","queue"):
        calls=[]
        j={"new_hashes":{}}
        def fake_dock(*args):
            calls.append(args)
            if args[0]=="start" and args[1]==fail: raise RuntimeError("fixture failure")
        def fake_pair(r):
            return {"Id":r["old"]},{"Id":r["new"]}
        def fake_queue(cid):
            if fail=="queue": raise RuntimeError("fixture queue failure")
        def fake_save(j,phase): j["phase"]=phase
        with ExitStack() as stack:
            mocks={}
            for name,fn in {"protected":Mock(),"quiet":Mock(),"save":fake_save,"pair":fake_pair,
                            "stop":Mock(),"dock":fake_dock,"ready":Mock(),"bot_queue_ready":fake_queue,
                            "verify_all":Mock(),"rollback":Mock()}.items():
                mocks[name]=stack.enter_context(patch.object(g,name,side_effect=fn))
            stack.enter_context(patch.object(prior,"routes"))
            stack.enter_context(patch.object(prior,"served"))
            stack.enter_context(patch.object(signal,"signal"))
            try: switch(m,j)
            except RuntimeError:
                require(fail is not None and mocks["rollback"].call_count==1,"failed switch did not rollback")
            else:
                require(fail is None and j["phase"]=="DEPLOYED","unexpected deployment outcome")
                require([x.args[1] for x in mocks["stop"].call_args_list]==list(reversed(ORDER)),"stop ordering failed")
                require([x[1] for x in calls if x[0]=="start"]==[x+"-new" for x in ORDER],"start ordering failed")
            print("SELF_TEST_PASS="+str(fail or "success"))
    print("SELF_TESTS_PASS=5 (mocked orchestration only)")
    baseline=["20261211_0016","HIGH\t1\t3","LOW\t1\t5","MEDIUM\t1\t6",'game_autopilot_maintenance\t{"paused": true}']
    expected=["20261211_0016","HIGH\t0\t3","LOW\t0\t5","MEDIUM\t0\t6",baseline[4]]
    require(stage.reviewed_disabled_settings(baseline)==expected,"disable-only test failed")
    for idx,bad in ((0,"wrong_revision"),(1,"HIGH\t1\t4"),(2,"LOW\t0\t5"),
                    (3,"MEDIUM\t1\t7"),(4,'game_autopilot_maintenance\t{"paused": false}')):
        candidate=list(baseline)
        candidate[idx]=bad
        try: stage.reviewed_disabled_settings(candidate)
        except RuntimeError: pass
        else: raise RuntimeError("unapproved settings accepted")
    j={"staged_settings":baseline,"effective_settings":expected}
    require(effective_manifest({"settings":baseline},j)["settings"]==expected,"journal transition failed")
    j["effective_settings"]=baseline
    try: effective_manifest({"settings":baseline},j)
    except RuntimeError: pass
    else: raise RuntimeError("journal accepted reactivation")
    print("SETTINGS_TRANSITION_TESTS_PASS=8")

def interrupted(*_):
    raise KeyboardInterrupt()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode",choices=("self-test","preflight","deploy","rollback"))
    args=parser.parse_args()
    if args.mode=="self-test":
        self_test()
        return
    os.umask(0o077)
    require(os.geteuid()==0,"root only")
    if args.mode!="preflight":
        require(os.getenv("DAVARNA_PR85_CUTOVER_APPROVAL")== (APPROVAL if args.mode=="deploy" else RESTORE),"explicit cutover approval required")
    with open("/root/davarna-release.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        signal.signal(signal.SIGTERM,interrupted)
        signal.signal(signal.SIGINT,interrupted)
        m,sha=load()
        if args.mode=="rollback":
            j=json.loads(prior.private(JOURNAL))
            require(j["stage_sha"]==sha and j["source"]==stage.SOURCE and j["phase"] not in ("ROLLED_BACK",),"rollback journal drift")
            current=effective_manifest(m,j)
            quiet(current)
            rollback(current,j)
            return
        j=preflight(m,sha)
        if args.mode=="preflight":
            print("PREFLIGHT=PASS\nPRODUCTION_CHANGED=false")
            return
        switch(effective_manifest(m,j),j)
        print("PR85_THREE_SERVICES_DEPLOYED=true")

if __name__=="__main__":
    try: main()
    except (Exception,KeyboardInterrupt) as exc:
        print("STOPPED: "+(str(exc) if type(exc) is RuntimeError else type(exc).__name__),file=sys.stderr)
        sys.exit(1)
