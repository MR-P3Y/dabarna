#!/usr/bin/env python3
"""PR76 Player-only cutover using the successful PR75 runtime contract."""
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import types
from pathlib import Path

os.umask(0o077)
WORK=Path("/root/pr76-stage-m92YVs")
REPO="/opt/davarna-v2"
REVIEW="3a64a9ca6e84331ea37095245a488ec2edecbbc0"
BASE="5c8e8c9ec61bca3408aa7b43b74f8b954c3b45bb"
PR75_WORK=Path("/root/pr75-staging-He8lV2")
FIRST=PR75_WORK/"pr75-retry-cutover.json"
FILES=("app.js","app.en.js","index.html","en.html")
TAG="dabarna-backend:pr76-dashboard-3a64a9ca6e84"
NEW="sha256:306bb6c2d364f4074b59444e6576febb7c115741a96301fb40a0f326f9c6f7cb"
OLD="sha256:208a89049226d2dd0eb291a7e37ba4828dca3bcd6ee3a02ad074b25a96c9a36e"
CORE="sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889"

def git_show(ref,path):
    return subprocess.check_output(["git","-C",REPO,"show",ref+":"+path],stderr=subprocess.DEVNULL,timeout=20)

# Reuse the exact successful PR75 cutover helpers from the pinned commit.
r=types.ModuleType("pr75_pinned")
r.__file__="/root/pr75-staging-He8lV2/retry-pr75-pinned.py"
source=git_show(BASE,"dev/release/retry-pr75-auth-controlled-20261211.py")
exec(compile(source,r.__file__,"exec"),r.__dict__)
require,run,docker,inspect,lookup=r.require,r.run,r.docker,r.inspect,r.lookup
h=r.h
old_cold=r.cold_guard
old_protected=r.protected
original_targets=[dict(t) for t in r.TARGETS]
r.WORK=WORK
r.JOURNAL=WORK/"pr76-cutover.json"

def prior():
    j=json.loads(FIRST.read_text())
    require(j.get("phase")=="DEPLOYED" and len(j["targets"])==2,"PR75 success journal missing")
    for t,expected in zip(j["targets"],original_targets):
        require(all(t[k]==v for k,v in expected.items()) and t.get("new_id"),"PR75 journal identity mismatch")
    return j

def target():
    player=prior()["targets"][1]
    t=dict(role="player",name=player["name"],service=player["service"],
           project="davarna-player-pr76-prod",old_project=player["project"],
           old_id=player["new_id"],base_id=OLD,id=NEW,tag=TAG,
           command=player["command"],timeout=60)
    t["temp"]=t["name"]+"-candidate-pr76-"+REVIEW[:12]
    t["backup"]=t["name"]+"-rollback-pr76-"+t["old_id"][:12]
    return t

def protected():
    result=old_protected()
    core=inspect("davarna-backend")
    require(core["Id"]==prior()["targets"][0]["new_id"] and core["Image"]==CORE and h.healthy(core),"PR75 Core identity/health changed")
    result["davarna-backend"]=[core["Id"],core["State"]["StartedAt"]]
    return result

def cold_guard():
    old_cold()
    for t in prior()["targets"]:
        x=inspect(t["old_id"])
        require(x["Name"]=="/"+t["backup"] and x["Image"]==t["base_id"],"PR75 rollback identity changed")
        require(not x["State"]["Running"] and x["HostConfig"]["RestartPolicy"]["Name"]=="no","PR75 rollback active")
    first=json.loads((PR75_WORK/"pr75-cutover.json").read_text())
    require(first.get("phase")=="ROLLED_BACK","first PR75 journal changed")
    for t in first["targets"]:
        x=inspect(t["new_id"])
        require(x["Name"]=="/"+t["temp"] and x["Image"]==t["id"] and not x["State"]["Running"] and x["HostConfig"]["RestartPolicy"]["Name"]=="no","first PR75 candidate changed")
    print("PR75_ROLLBACKS_PRESERVED=YES",flush=True)

r.protected=protected
r.cold_guard=cold_guard

def file_guards():
    for path,expected in r.CHECKSUMS.items():
        require(r.sha(path)==expected,"runtime input changed: "+str(path))
    require(WORK.is_dir() and not WORK.is_symlink(),"invalid staging directory")

def verify_image(t):
    old,new=(json.loads(docker("image","inspect",i))[0] for i in (OLD,TAG))
    require(old["Id"]==OLD and new["Id"]==NEW,"image identity mismatch")
    layers=old["RootFS"]["Layers"]
    require(new["RootFS"]["Layers"][:len(layers)]==layers,"image lineage mismatch")
    def config(x):
        return {k:v for k,v in x["Config"].items() if k!="ArgsEscaped"}
    require(config(old)==config(new),"image config changed")
    for f in FILES:
        path="backend/app/static/mini/"+f
        expected=hashlib.sha256(git_show(REVIEW,path)).hexdigest()
        baseline=hashlib.sha256(git_show(BASE,path)).hexdigest()
        require(r.sha(WORK/f)==expected,"staged source mismatch "+f)
        live=docker("exec",t["old_id"],"sha256sum","/app/app/static/mini/"+f).split()[0]
        require(live==baseline,"live base asset mismatch "+f)
        read=docker("run","--rm","--pull=never","--network","none","--read-only","--user","65534:65534","--entrypoint","sha256sum",NEW,"/app/app/static/mini/"+f,timeout=30).split()[0]
        require(read==expected,"candidate asset mismatch "+f)
    print("PR76_IMAGE_AND_ASSETS=PASS",flush=True)

def preflight():
    require(not r.JOURNAL.exists(),"existing PR76 journal; do not repeat deployment")
    file_guards()
    t=target()
    old=inspect(t["name"])
    require(old["Id"]==t["old_id"] and old["Image"]==OLD and h.healthy(old),"live Player mismatch")
    require(old["Config"]["Labels"].get("com.docker.compose.project")==t["old_project"],"old project changed")
    require([old["Path"],*old["Args"]]==t["command"] and old["Config"].get("User")=="65534:65534" or
            ([old["Path"],*old["Args"]]==t["command"] and old["Config"].get("User")=="65534"),"Player command/user changed")
    require(old["HostConfig"]["RestartPolicy"]["Name"]=="unless-stopped","old restart policy changed")
    require(set(old["NetworkSettings"]["Networks"])=={"davarna_default"},"old network changed")
    require(any(m["Source"]==str(r.ENTRY) and m["Destination"]=="/app/player_entry.py" and not m["RW"] for m in old["Mounts"]),"Player entrypoint mismatch")
    require(not lookup(t["temp"]) and not lookup(t["backup"]) and not h.project_ids(t["project"]),"candidate project occupied")
    verify_image(t)
    others=protected()
    cold_guard()
    r.db_guard()
    h.check_routes(new=True)
    require(protected()==others,"protected service changed")
    r.TARGETS=[dict(t)]
    t["old_snapshot"]=old
    t["new_id"]=None
    return {"targets":[t],"others":others}

def prepare(j):
    t=j["targets"][0]
    aliases=t["old_snapshot"]["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or []
    override={"services":{t["service"]:{"image":TAG,"container_name":t["temp"],"restart":"no","networks":{"production":{"aliases":aliases}}}}}
    p=WORK/"pr76-create.json"
    with p.open("x") as f: json.dump(override,f,indent=2)
    run("docker","compose","--env-file","/dev/null","-p",t["project"],"-f",str(r.PLAYER_BASE),"-f",str(p),"create","--no-build","--pull","never",t["service"],timeout=90)
    x=inspect(t["temp"])
    require(r.candidate(x,t),"unexpected created container")
    t["new_id"]=x["Id"]
    r.write(j,"PREPARED")
    r.validate(x,t,t["old_snapshot"])
    require(h.project_ids(t["project"])==[x["Id"]],"candidate project inventory mismatch")
    old=inspect(t["old_id"])
    require(h.healthy(old) and old["Name"]=="/"+t["name"] and old["State"]["StartedAt"]==t["old_snapshot"]["State"]["StartedAt"],"old Player changed during preparation")
    require(protected()==j["others"],"protected runtime changed")
    file_guards()
    r.db_guard()
    r.write(j,"OFFLINE_CONTRACT_PASS")

def verify_live_assets():
    for f in FILES:
        expected=git_show(REVIEW,"backend/app/static/mini/"+f)
        local=h.curl_body("http://127.0.0.1:18670/mini/"+f)
        require(local==expected,"new local asset mismatch "+f)
        if f.endswith(".html"): require(b"lifecycle=20261211" in local,"new cache marker missing")
    print("PR76_LIVE_ASSETS=PASS",flush=True)

def rollback(j):
    # The shared rollback validates the exact journal identity, stops only
    # the candidate, restores the old Player and checks all split routes.
    r.TARGETS=[target()]
    r.rollback(j)
    print("PR76_ROLLBACK=PASS",flush=True)

def deploy():
    j=preflight()
    r.write(j,"PREFLIGHT")
    prepare(j)
    t=j["targets"][0]
    try:
        r.write(j,"STOPPING_PLAYER")
        require(inspect(t["old_id"])["State"]["Running"],"old Player stopped unexpectedly")
        docker("stop","--time","60",t["old_id"],timeout=85)
        old=inspect(t["old_id"])
        require(not old["State"]["Running"] and old["State"]["ExitCode"] in (0,143) and not old["State"]["OOMKilled"],"unclean old stop")
        docker("update","--restart=no",t["old_id"])
        r.db_guard()
        r.validate(inspect(t["new_id"]),t,t["old_snapshot"])
        docker("rename",t["old_id"],t["backup"])
        docker("rename",t["new_id"],t["name"])
        r.validate(inspect(t["new_id"]),t,t["old_snapshot"],temporary=False)
        r.write(j,"ORIGINAL_RETAINED")
        require(protected()==j["others"],"protected runtime changed")
        docker("start",t["new_id"])
        h.wait_healthy(t["new_id"])
        x=inspect(t["new_id"])
        require(r.candidate(x,t) and x["Name"]=="/"+t["name"],"candidate identity mismatch")
        aliases=set(t["old_snapshot"]["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or [])
        ep=x["NetworkSettings"]["Networks"]["davarna_default"]
        require(ep.get("IPAddress") and aliases<=set(ep.get("Aliases") or []),"Player network aliases changed")
        h.check_routes(new=True)
        verify_live_assets()
        r.auth_smoke()
        r.db_guard()
        cold_guard()
        file_guards()
        old=inspect(t["old_id"])
        require(old["Name"]=="/"+t["backup"] and not old["State"]["Running"] and old["HostConfig"]["RestartPolicy"]["Name"]=="no","PR75 Player rollback not retained")
        require(protected()==j["others"],"protected runtime changed")
        docker("update","--restart=unless-stopped",t["new_id"])
        require(h.healthy(inspect(t["new_id"])),"final Player health failed")
        r.write(j,"DEPLOYED")
        print("PR76_DEPLOYMENT=PASS")
        print("CORE_AND_OTHER_CONTAINERS_UNCHANGED=YES")
        print("NO_EXPLICIT_DB_WRITES=YES")
        print("REAL_GAME_LIFECYCLE_ACCEPTANCE=PENDING")
        print("ROLLBACK_CONTAINER="+t["backup"])
    except BaseException as exc:
        print("CUTOVER_FAILED="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__),flush=True)
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        try: rollback(j)
        except BaseException as e:
            print("ROLLBACK_REVIEW_REQUIRED="+(str(e) if isinstance(e,RuntimeError) else type(e).__name__))
            print("JOURNAL="+str(r.JOURNAL))
        raise SystemExit(1) from None

if __name__=="__main__":
    require(os.geteuid()==0 and len(sys.argv)==2 and sys.argv[1] in ("deploy","rollback"),"root required; deploy|rollback")
    with open("/root/davarna-release.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        signal.signal(signal.SIGINT,r.interrupt)
        signal.signal(signal.SIGTERM,r.interrupt)
        try:
            if sys.argv[1]=="deploy": deploy()
            else:
                j=json.loads(r.JOURNAL.read_text())
                require(j["phase"]!="ROLLED_BACK","already rolled back")
                rollback(j)
        except Exception as exc:
            print("RELEASE_STOPPED="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__))
            print("JOURNAL="+str(r.JOURNAL))
            raise SystemExit(1) from None
