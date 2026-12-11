#!/usr/bin/env python3
"""PR75 retry: preserve first rollback evidence; deploy permission-repaired Player and unchanged Core."""
import fcntl
import hashlib
import importlib.util
import json
import os
import signal
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

os.umask(0o077)
WORK = Path("/root/pr75-staging-He8lV2")
ORIGINAL_REF = "99e817210fa08ad1018ed554d094384df4c1ddf8"
REF = "eaa778dd5e21449a413e92c2eda12ac3eca72b21"
FIRST_JOURNAL = WORK / "pr75-cutover.json"
JOURNAL = WORK / "pr75-retry-cutover.json"
PR72 = Path("/root/pr72-compose-pibgkyad")
CORE_BASE = PR72 / "davarna-core-prod/compose-reviewed.json"
CORE_OVERRIDE = Path("/root/pr73-staging-pmFjRq/core/core-override.json")
PLAYER_BASE = PR72 / "davarna-player-prod/compose-reviewed.json"
ENTRY = Path("/root/davarna-v2-release-backups/pr70-ui-96e1d04-20261128/player_entry.py")
AUDIT = Path("/usr/local/sbin/davarna-autopilot-health-audit.sh")
CHECKSUMS = {
    CORE_BASE: "9391a51e4aa46b24ece8bcbbd9c32536743d95bc01e15c29a9b733ff0553dbd0",
    WORK/"core-current.json": "205e33c3162f2b3d5576a4dfeee619f9d092be789aedc8e4a1633d346425d542",
    PLAYER_BASE: "5b7470d6dbf26dd7a3bd27f83ef694da21588e8633274c0ea087574fdf428137",
    ENTRY: "a44e135f6e2fed49647be1172d8960bb4da0a5004c3134c8f5ce42f979415af4",
    AUDIT: "34dac437dbacad9bed1d977c581022a7318a0854347ddd0f57a6eaf291dafc9f",
}
TARGETS = [
    dict(role="core",name="davarna-backend",service="backend",
         project="davarna-core-pr75-retry-prod",old_project="davarna-core-pr73-prod",
         old_id="d4eb3e216cc1e30f6f54b7152dca9bf80cbeac80d9f8adc6897e37ec0750b506",
         base_id="sha256:e3008f16d3cb6abae843b09e1a608a512780e134eca2d79b5018748d9e079f26",
         id="sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889",
         command=["python","-m","app.server"],timeout=120),
    dict(role="player",name="davarna-player-ui-pr70",service="davarna-player-ui-pr70",
         project="davarna-player-pr75-retry-prod",old_project="davarna-player-prod",
         old_id="5a113c295e5e82f3553907bc8a6814f199593c05bc1fa61e2336705cae7b0176",
         base_id="sha256:9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2",
         id="sha256:208a89049226d2dd0eb291a7e37ba4828dca3bcd6ee3a02ad074b25a96c9a36e",
         command=["python","-m","uvicorn","player_entry:app","--lifespan","off","--host","0.0.0.0","--port","8000"],timeout=60),
]
for t in TARGETS:
    image_ref = ORIGINAL_REF if t["role"] == "core" else REF
    t["tag"] = "dabarna-backend:pr75-auth-" + t["role"] + "-" + image_ref[:12]
    t["temp"] = t["name"] + "-retry-pr75-" + REF[:12]
    t["backup"] = t["name"] + "-rollback-pr75-" + t["old_id"][:12]

# Import only the previously exercised helpers from the pinned staging source.
spec = importlib.util.spec_from_file_location("pr72_helpers", WORK/"source/dev/release/deploy-pr72-controlled-20261209.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
require, run, docker, inspect, lookup = h.require,h.run,h.docker,h.inspect,h.lookup

def sha(path):
    require(path.is_file() and not path.is_symlink(), "invalid input file: "+str(path))
    return hashlib.sha256(path.read_bytes()).hexdigest()

def write(j, phase):
    j["phase"] = phase
    fd,p = tempfile.mkstemp(dir=WORK,prefix=".pr75-journal-")
    with os.fdopen(fd,"w") as f:
        json.dump(j,f,indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(p,JOURNAL)
    fd=os.open(WORK,os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)
    print("PHASE="+phase,flush=True)

def protected():
    result=h.other_snapshot()
    require(result["davarna-bot"][0]=="58c4e2cca4ca863b9189d0e288571eb6c79101dc586d8e44f1e45eb510560be1","Bot ID changed")
    require(inspect("davarna-bot")["Image"]=="sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a","Bot image changed")
    return result

def cold_guard():
    records=json.loads(Path("/root/davarna-reconstructed-rollbacks-20261210/manifest.json").read_text())
    require(len(records)==3,"cold inventory changed")
    for r in records:
        x=inspect(r["id"])
        require(x["Name"]=="/"+r["container"] and x["Image"]==r["image_id"],"cold rollback identity changed")
        require(not x["State"]["Running"] and x["HostConfig"]["RestartPolicy"]["Name"]=="no","cold rollback active")
        require(sha(Path(r["compose"]))==r["compose_sha256"],"cold rollback Compose changed")
    x=inspect("8243cd9f9ee3800e1a95eb15d44c951ad62b181469f7d979f006061d181ad7b6")
    require(x["Name"]=="/davarna-backend-rollback-pr73-8243cd9f9ee3" and x["Image"]=="sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0","PR72 Core rollback identity changed")
    require(not x["State"]["Running"] and x["HostConfig"]["RestartPolicy"]["Name"]=="no","PR72 rollback active")
    print("OLDER_ROLLBACKS=PASS",flush=True)

def db_guard():
    # Historical PR73 guard: no active games, pending transfers or enabled lane.
    sql="""START TRANSACTION READ ONLY;
SELECT (SELECT COUNT(*) FROM games WHERE status IN ('LOBBY','RUNNING')),
 (SELECT COUNT(*) FROM deposit_requests WHERE status IS NULL OR status NOT IN ('APPROVED','REJECTED')),
 (SELECT COUNT(*) FROM withdraw_requests WHERE status IS NULL OR status NOT IN ('PAID','REJECTED')),
 (SELECT COUNT(*) FROM crypto_deposit_requests WHERE status IS NULL OR status NOT IN ('EXPIRED','CANCELLED')),
 (SELECT COUNT(*) FROM game_autopilot_configs WHERE level IN ('LOW','MEDIUM','HIGH') AND enabled=0),
 (SELECT COUNT(*) FROM app_settings WHERE k='game_autopilot_maintenance' AND JSON_UNQUOTE(JSON_EXTRACT(v_json,'$.paused'))='true');
COMMIT;"""
    out=docker("exec","davarna-mysql","sh","-ec",'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot "$MYSQL_DATABASE" -N -B -e "$1"',"pr75-readonly",sql)
    require(out.split()==["0","0","0","0","3","1"],"DB guard failed: active or pending work / maintenance changed")
    print("DB_GUARD=PASS",flush=True)

def labels(x):
    return {k:v for k,v in (x["Config"].get("Labels") or {}).items() if not k.startswith("com.docker.compose.")}

def candidate(x,t):
    l=x["Config"].get("Labels") or {}
    return x["Image"]==t["id"] and l.get("com.docker.compose.project")==t["project"] and l.get("com.docker.compose.service")==t["service"]

def mounts(x):
    return sorted((m["Type"],m["Source"],m["Destination"],m["RW"],m.get("Propagation")) for m in x["Mounts"])

def validate(x,t,old,temporary=True):
    require(candidate(x,t) and x["Name"]=="/"+(t["temp"] if temporary else t["name"]),"candidate identity mismatch "+t["role"])
    require(x["State"]["Status"]=="created" and x["State"]["StartedAt"].startswith("0001-01-01"),"candidate not pristine")
    require([x["Path"],*x["Args"]]==t["command"],"command mismatch "+t["role"])
    dif=[]
    for k in sorted(set(old["Config"])|set(x["Config"])):
        if k in ("Hostname","Image","Labels"):
            continue
        a,b=old["Config"].get(k),x["Config"].get(k)
        if k=="Env":
            a,b=sorted(a or []),sorted(b or [])
        if a!=b: dif.append(k)
    require(not dif,t["role"]+" Config mismatch: "+", ".join(dif))
    require(labels(old)==labels(x),"non-Compose labels changed")
    dif=[]
    for k in sorted(set(old["HostConfig"])|set(x["HostConfig"])):
        a,b=old["HostConfig"].get(k),x["HostConfig"].get(k)
        if k=="RestartPolicy":
            require(b=={"Name":"no","MaximumRetryCount":0},"candidate restart policy must remain no until acceptance")
            continue
        if k=="OomKillDisable" and (a is None or a is False) and (b is None or b is False):
            continue
        if a!=b and (a,b) not in ((None,[]),([],None)):
            dif.append(k)
    require(not dif,t["role"]+" HostConfig mismatch: "+", ".join(dif))
    require(mounts(x)==mounts(old),"mount mismatch "+t["role"])
    require(set(x["NetworkSettings"]["Networks"])=={"davarna_default"},"network mismatch "+t["role"])
    print("OFFLINE_RUNTIME_CONTRACT="+t["role"]+":PASS",flush=True)

def preflight():
    require(not JOURNAL.exists(),"existing journal; do not repeat deployment")
    for path,expected in CHECKSUMS.items():
        require(sha(path)==expected,"input checksum mismatch: "+str(path))
    require(json.loads(CORE_OVERRIDE.read_text())=={"services":{"backend":{"image":"dabarna-backend:worker-shutdown-core-533855bc9eac","command":["python","-m","app.server"],"stop_grace_period":"120s"}}},"PR73 override changed")
    for folder,expected in (("source",ORIGINAL_REF),("repair-source",REF)):
        require(run("git","-C",str(WORK/folder),"rev-parse","HEAD").strip()==expected,"staging source changed")
        run("git","-C",str(WORK/folder),"diff-index","--quiet","HEAD","--")
    first=json.loads(FIRST_JOURNAL.read_text())
    require(first.get("phase")=="ROLLED_BACK" and len(first["targets"])==2,"first cutover not safely rolled back")
    for previous,t in zip(first["targets"],TARGETS):
        require(previous["old_id"]==t["old_id"] and previous["role"]==t["role"] and previous["new_id"],"first journal identity mismatch")
        failed=inspect(previous["new_id"])
        expected_image=t["id"] if t["role"]=="core" else "sha256:198bbc5bd7e669c7fcc8549d3c582ec3b8ecdbac991dcc7de5fb1d186a3694a6"
        require(failed["Name"]=="/"+t["name"]+"-candidate-pr75-"+ORIGINAL_REF[:12] and failed["Image"]==expected_image,"first candidate identity mismatch")
        require(not failed["State"]["Running"] and failed["HostConfig"]["RestartPolicy"]["Name"]=="no","first candidate still active")
    print("FIRST_ROLLBACK_PRESERVED=YES",flush=True)
    manifest=json.loads((WORK/"repaired/manifest.json").read_text())
    require(manifest=={"ref":REF,"staging_passed":True,"images":{t["role"]:{k:t[k] for k in ("tag","id","base_id")} for t in TARGETS}},"staging manifest mismatch")
    others=protected()
    records=[]
    for spec in TARGETS:
        t=dict(spec)
        old=inspect(t["name"])
        require(old["Id"]==t["old_id"] and old["Image"]==t["base_id"] and h.healthy(old),"live identity/health mismatch "+t["role"])
        require([old["Path"],*old["Args"]]==t["command"],"old command changed")
        require(old["Config"]["Labels"].get("com.docker.compose.project")==t["old_project"],"old project changed")
        require(old["HostConfig"]["RestartPolicy"]["Name"]=="unless-stopped","old restart policy changed")
        require(set(old["NetworkSettings"]["Networks"])=={"davarna_default"},"old network changed")
        if t["role"]=="core": require(old["Config"].get("StopTimeout")==120,"Core stop timeout changed")
        else: require(any(m["Source"]==str(ENTRY) and m["Destination"]=="/app/player_entry.py" and not m["RW"] for m in old["Mounts"]),"Player entrypoint mismatch")
        require(docker("image","inspect","-f","{{.Id}}",t["tag"]).strip()==t["id"],"candidate image changed")
        require(not lookup(t["temp"]) and not lookup(t["backup"]) and not h.project_ids(t["project"]),"candidate/rollback project occupied")
        # Recheck both patched source files as the actual production identity,
        # without application startup, network access or production mounts.
        user = old["Config"].get("User") or ""
        user_args = ["--user",user] if user else []
        probe = """import hashlib,json,os,stat
from pathlib import Path
paths=[Path('/app/app/core/mini_security.py'),Path('/app/app/utils/tg_webapp.py')]
print(json.dumps({'uid':os.getuid(),'gid':os.getgid(),'files':[
    {'hash':hashlib.sha256(p.read_bytes()).hexdigest(),'mode':stat.S_IMODE(p.stat().st_mode)} for p in paths]}))
"""
        result=json.loads(docker("run","--rm","--pull=never","--network","none","--read-only",
                                 "--memory","128m","--pids-limit","32",*user_args,
                                 "--entrypoint","python",t["id"],"-c",probe,timeout=30))
        import subprocess
        for info,module in zip(result["files"],("app/core/mini_security.py","app/utils/tg_webapp.py")):
            expected=subprocess.check_output(["git","-C",str(WORK/"repair-source"),"show",REF+":backend/"+module],stderr=subprocess.DEVNULL,timeout=15)
            require(info["hash"]==hashlib.sha256(expected).hexdigest(),"auth source bytes mismatch "+t["role"])
        require(len(result["files"])==2,"auth permission probe incomplete")
        if t["role"]=="player":
            require(result["uid"]==65534 and result["gid"]==65534 and all(f["mode"]==0o644 for f in result["files"]),"Player permissions/identity mismatch")
        print("RUNTIME_AUTH_READ="+t["role"]+":PASS",flush=True)
        t["old_snapshot"]=old
        t["new_id"]=None
        records.append(t)
    cold_guard()
    db_guard()
    h.check_routes(new=True)
    require(protected()==others,"protected services changed")
    return {"targets":records,"others":others}

def prepare(j):
    for t in j["targets"]:
        # Candidate is created, never started, with a temporary name and
        # restart=no. Existing production ports are not bound until start.
        files=[CORE_BASE,CORE_OVERRIDE] if t["role"]=="core" else [PLAYER_BASE]
        aliases=t["old_snapshot"]["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or []
        override={"services":{t["service"]:{"image":t["tag"],"container_name":t["temp"],"restart":"no","networks":{"production":{"aliases":aliases}}}}}
        p=WORK/("pr75-retry-"+t["role"]+"-create.json")
        with p.open("x") as f: json.dump(override,f,indent=2)
        args=[a for f in [*files,p] for a in ("-f",str(f))]
        run("docker","compose","--env-file","/dev/null","-p",t["project"],*args,"create","--no-build","--pull","never",t["service"],timeout=90)
        x=inspect(t["temp"])
        require(candidate(x,t),"unexpected created container")
        t["new_id"]=x["Id"]
        write(j,"PREPARED_"+t["role"].upper())
        validate(x,t,t["old_snapshot"])
        require(h.project_ids(t["project"])==[x["Id"]],"unexpected candidate project inventory")
    for t in j["targets"]:
        old=inspect(t["old_id"])
        require(old["State"]["Running"] and old["Name"]=="/"+t["name"] and old["State"]["StartedAt"]==t["old_snapshot"]["State"]["StartedAt"],"old runtime changed during preparation")
    require(protected()==j["others"],"protected runtime changed during preparation")
    db_guard()
    write(j,"BOTH_OFFLINE_CONTRACTS_PASS")

def auth_smoke():
    for url,data,headers in [
        ("http://127.0.0.1:18080/mini-api/auth/refresh",b"{}",{"Authorization":"Bearer not.a.session","Content-Type":"application/json"}),
        ("http://127.0.0.1:18080/mini-api/auth/exchange",b'{"init_data":"auth_date=123&hash=invalid"}',{"Content-Type":"application/json"}),
        ("http://127.0.0.1:18670/mini-api/me/active-games",None,{"Authorization":"Bearer not.a.session"}),
    ]:
        try: response=urlopen(Request(url,data=data,headers=headers),timeout=10)
        except HTTPError as exc: response=exc
        with response:
            require(response.code==401,"negative auth smoke failed: "+url)
    print("LIVE_NEGATIVE_AUTH=PASS",flush=True)

def rollback(j):
    require(len(j["targets"])==len(TARGETS),"journal target count mismatch")
    for t,s in zip(j["targets"],TARGETS):
        require(all(t[k]==v for k,v in s.items()),"journal target identity mismatch")
        old=inspect(t["old_id"])
        require(old["Image"]==t["base_id"] and old["Name"] in ("/"+t["name"],"/"+t["backup"]),"old rollback mismatch")
        if t["new_id"]:
            new=inspect(t["new_id"])
            require(candidate(new,t) and new["Name"] in ("/"+t["name"],"/"+t["temp"]),"candidate rollback mismatch")
            require(not (old["State"]["Running"] and new["State"]["Running"]),"both generations running")
        current=lookup(t["name"])
        require(not current or current["Id"] in (t["old_id"],t["new_id"]),"unrelated live container")
    write(j,"ROLLBACK_STARTED")
    for t in reversed(j["targets"]):
        if t["new_id"]:
            x=inspect(t["new_id"])
            docker("update","--restart=no",x["Id"])
            if x["State"]["Running"]:
                docker("stop","--time",str(t["timeout"]),x["Id"],timeout=t["timeout"]+25)
            require(not inspect(x["Id"])["State"]["Running"],"candidate not stopped")
            if x["Name"]!="/"+t["temp"]:
                require(not lookup(t["temp"]),"candidate temp name occupied")
                docker("rename",x["Id"],t["temp"])
    for t in j["targets"]:
        old=inspect(t["old_id"])
        if old["Name"]!="/"+t["name"]:
            require(not lookup(t["name"]),"rollback name occupied")
            docker("rename",old["Id"],t["name"])
        docker("update","--restart=unless-stopped",old["Id"])
        if not inspect(old["Id"])["State"]["Running"]:
            docker("start",old["Id"])
    for t in j["targets"]: h.wait_healthy(t["old_id"])
    h.check_routes(new=True)
    cold_guard()
    write(j,"ROLLED_BACK")
    print("PR75_ROLLBACK=PASS")
    if protected()!=j["others"]: print("PROTECTED_RUNTIME_CHANGED_EXTERNALLY=YES")

def deploy():
    j=preflight()
    write(j,"PREFLIGHT")
    # Failure during offline preparation leaves live services untouched.
    prepare(j)
    try:
        # Stop Core first to quiesce writes before switching both roles.
        for t in j["targets"]:
            write(j,"STOPPING_"+t["role"].upper())
            require(inspect(t["old_id"])["State"]["Running"],"old service stopped unexpectedly")
            docker("stop","--time",str(t["timeout"]),t["old_id"],timeout=t["timeout"]+25)
            old=inspect(t["old_id"])
            require(not old["State"]["Running"] and old["State"]["ExitCode"] in (0,143) and not old["State"]["OOMKilled"],"unclean old stop")
            docker("update","--restart=no",t["old_id"])
        db_guard()
        for t in j["targets"]:
            validate(inspect(t["new_id"]),t,t["old_snapshot"])
            docker("rename",t["old_id"],t["backup"])
            docker("rename",t["new_id"],t["name"])
            validate(inspect(t["new_id"]),t,t["old_snapshot"],temporary=False)
        write(j,"BOTH_ORIGINALS_RETAINED")
        require(protected()==j["others"],"protected runtime changed")
        db_guard()
        for t in j["targets"]: docker("start",t["new_id"])
        for t in j["targets"]:
            h.wait_healthy(t["new_id"])
            x=inspect(t["new_id"])
            require(candidate(x,t) and x["Name"]=="/"+t["name"],"live candidate identity mismatch")
            aliases=set(t["old_snapshot"]["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or [])
            ep=x["NetworkSettings"]["Networks"]["davarna_default"]
            require(ep.get("IPAddress") and aliases<=set(ep.get("Aliases") or []),"DNS alias mismatch "+t["role"])
            old=inspect(t["old_id"])
            require(not old["State"]["Running"] and old["HostConfig"]["RestartPolicy"]["Name"]=="no","original not retained")
        h.check_routes(new=True)
        auth_smoke()
        db_guard()
        cold_guard()
        for path,expected in CHECKSUMS.items(): require(sha(path)==expected,"runtime input changed")
        require(protected()==j["others"],"protected services changed")
        # No restart loop during first startup; enable the original restart
        # policy only when both new services have passed acceptance checks.
        for t in j["targets"]:
            docker("update","--restart=unless-stopped",t["new_id"])
            x=inspect(t["new_id"])
            require(h.healthy(x) and x["HostConfig"]["RestartPolicy"]["Name"]=="unless-stopped","final restart policy/health mismatch")
        write(j,"DEPLOYED")
        print("PR75_DEPLOYMENT=PASS")
        print("OTHER_CONTAINERS_UNCHANGED=YES")
        print("NO_EXPLICIT_DB_WRITES=YES")
        print("REAL_ACCOUNT_ACCEPTANCE=PENDING")
        for t in j["targets"]: print("ROLLBACK_CONTAINER="+t["backup"])
    except BaseException as exc:
        print("CUTOVER_FAILED="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__),flush=True)
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        try: rollback(j)
        except BaseException as e:
            print("ROLLBACK_REVIEW_REQUIRED="+(str(e) if isinstance(e,RuntimeError) else type(e).__name__))
            print("JOURNAL="+str(JOURNAL))
        raise SystemExit(1) from None

def interrupt(sig,frame):
    raise RuntimeError("cutover interrupted")

if __name__=="__main__":
    require(os.geteuid()==0 and len(sys.argv)==2 and sys.argv[1] in ("deploy","rollback"),"root required; deploy|rollback")
    with open("/root/davarna-release.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        signal.signal(signal.SIGINT,interrupt)
        signal.signal(signal.SIGTERM,interrupt)
        try:
            if sys.argv[1]=="deploy": deploy()
            else:
                j=json.loads(JOURNAL.read_text())
                require(j["phase"]!="ROLLED_BACK","already rolled back")
                rollback(j)
        except Exception as exc:
            print("RELEASE_STOPPED="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__))
            print("JOURNAL="+str(JOURNAL))
            raise SystemExit(1) from None
