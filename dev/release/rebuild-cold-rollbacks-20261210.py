#!/usr/bin/env python3
"""Recreate cold rollback containers from verified local images and reviewed Compose.
Never start a container, never change live services, never restore a database.
Old deployment journals are historical and deliberately not modified.
"""
import fcntl
import hashlib
import json
import os
import subprocess as sp
import sys
import tarfile
import io
from pathlib import Path

os.umask(0o077)
SNAP = Path("/root/davarna-production-snapshots/20261209T135555Z")
CORE = Path("/root/pr72-compose-pibgkyad")
BOT = Path("/root/davarna-production-candidates/bot-xpuaptlr")
ROOT = Path("/root/davarna-reconstructed-rollbacks-20261210")
TARGETS = [
    ("davarna-backend", "backend", CORE/"davarna-core-prod"/"compose-reviewed.json",
     "9391a51e4aa46b24ece8bcbbd9c32536743d95bc01e15c29a9b733ff0553dbd0",
     "dabarna-backend:core-96e1d04", "sha256:01947a0fb011b7c753d27cb1eeb0ffb414c8ed5eaa92f35eaddfddefad4f6239",
     "davarna-backend-rollback-pr72-743c95ef6c31", "davarna-rollback-core"),
    ("davarna-player-ui-pr70", "davarna-player-ui-pr70", CORE/"davarna-player-prod"/"compose-reviewed.json",
     "5b7470d6dbf26dd7a3bd27f83ef694da21588e8633274c0ea087574fdf428137",
     "dabarna-backend:release-96e1d04", "sha256:b0a9e829bb8d31f41aa05b7918b6aa3a5d3251bb479348291e91bda8d73c9d88",
     "davarna-player-ui-pr70-rollback-pr72-50168e17dfff", "davarna-rollback-player"),
    ("davarna-bot", "bot", BOT/"compose.json",
     "a5f33a6d54fde5d913a8dfe501dc97fd3d5023c09e576a19fedf50f746518766",
     "dabarna-bot:release-6ba5a64", "sha256:7b387753c854562016e8a7ee719fb0f5b8f13e086969d51dc6e1534920343c8b",
     "davarna-bot-rollback-pr71-4cb905f32fdc", "davarna-rollback-bot"),
]
ACTIVE = ("davarna-backend","davarna-player-ui-pr70","davarna-bot","davarna-redis","davarna-mysql",
          "node","peymoonnet-backend","peymoonnet-bot","peymoonnet-db")

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def run(*a, binary=False):
    try:
        return sp.check_output(a, stderr=sp.PIPE, text=not binary, timeout=90)
    except (sp.CalledProcessError, sp.TimeoutExpired):
        raise RuntimeError("command failed: " + " ".join(a[:2])) from None

def docker(*a, binary=False):
    return run("docker", *a, binary=binary)

def inspect(name):
    return json.loads(docker("inspect", name))[0]

def snapshot():
    out = {}
    for name in ACTIVE:
        x = inspect(name)
        require(x["State"]["Running"] and x["State"].get("Health",{}).get("Status","none") in ("healthy","none"), name+": unhealthy")
        out[name] = [x["Id"],x["State"]["StartedAt"],x["Image"]]
    return out

def compose(project, file, *a):
    return run("docker","compose","--env-file","/dev/null","-p",project,"-f",str(file),*a)

def verify(old,new,name,expected_image,project):
    require(new["Image"] == expected_image and new["Name"] == "/"+name, name+": identity mismatch")
    require(new["State"]["Status"] == "created" and not new["State"]["Running"], name+": unexpected state")
    require(new["HostConfig"]["RestartPolicy"]["Name"] == "no", name+": restart policy")
    require(new["Config"]["Labels"].get("com.docker.compose.project") == project, name+": project mismatch")
    for key in ("Env","Entrypoint","Cmd","User","WorkingDir","Healthcheck","Tty","OpenStdin","StopSignal","StopTimeout","ExposedPorts"):
        a,b = old["Config"].get(key),new["Config"].get(key)
        if key == "Env":
            a,b = sorted(a or []),sorted(b or [])
        require(a==b,name+": Config mismatch "+key)
    for key in ("NetworkMode","PortBindings","Memory","MemorySwap","MemoryReservation","NanoCpus","CpuShares","PidsLimit",
                "ReadonlyRootfs","Privileged","Tmpfs","LogConfig","SecurityOpt","CapAdd","CapDrop"):
        require(old["HostConfig"].get(key)==new["HostConfig"].get(key),name+": HostConfig mismatch "+key)
    def mounts(x):
        return sorted((m["Type"],m["Source"],m["Destination"],m["RW"],m.get("Propagation")) for m in x["Mounts"])
    require(mounts(old)==mounts(new),name+": mount mismatch")
    require(set(old["NetworkSettings"]["Networks"])==set(new["NetworkSettings"]["Networks"]),name+": network mismatch")

def member_data(cid,path):
    raw = docker("cp",cid+":"+path,"-",binary=True)
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:
        members = t.getmembers()
        require(len(members)==1 and members[0].isfile(),"unexpected bot file archive")
        return members[0],t.extractfile(members[0]).read()

def patch_bot(cid):
    path = "/app/bot/services/api_client.py"
    patch = (SNAP/"hotfix-api-client.py").read_bytes()
    require(patch and b"include_counts" in patch,"saved patch missing")
    _,live = member_data("davarna-bot",path)
    require(live==patch,"saved bot patch differs from running hotfix")
    meta,old = member_data(cid,path)
    require(old!=patch,"unexpected original bot file content")
    meta.name = "api_client.py"
    meta.size = len(patch)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf,mode="w") as t:
        t.addfile(meta,io.BytesIO(patch))
    try:
        sp.run(["docker","cp","-a","-",cid+":/app/bot/services/"],
               input=buf.getvalue(),stdout=sp.PIPE,stderr=sp.PIPE,check=True,timeout=60)
    except (sp.CalledProcessError,sp.TimeoutExpired):
        raise RuntimeError("bot patch copy failed") from None
    actual_meta,actual = member_data(cid,path)
    require(actual==patch and (actual_meta.mode,actual_meta.uid,actual_meta.gid)==(meta.mode,meta.uid,meta.gid),
            "restored bot file mismatch")
    print("BOT_RUNTIME_HOTFIX_RESTORED=YES")

def main():
    before = snapshot()
    require(not ROOT.exists(),"recovery directory already exists; review before rerun")
    require(not Path("/etc/cron.d/davarna-docker-cleanup").exists(),"global cleanup cron still exists")
    plans = []
    for live,svc,src,checksum,image,image_id,name,project in TARGETS:
        require(hashlib.sha256(src.read_bytes()).hexdigest()==checksum,"reviewed Compose checksum mismatch "+live)
        require(json.loads(docker("image","inspect",image))[0]["Id"]==image_id,"old image mismatch "+live)
        require(not docker("ps","-aq","--filter","name=^/"+name+"$").strip(),"rollback name already exists "+name)
        require(not docker("ps","-aq","--filter","label=com.docker.compose.project="+project).strip(),"rollback project already exists")
        old=json.loads((SNAP/(live+".json")).read_text())
        if isinstance(old,list):
            require(len(old)==1,"invalid snapshot")
            old=old[0]
        require(old["Image"]==image_id,"snapshot image mismatch "+live)
        for m in old["Mounts"]:
            if m["Type"]=="bind":
                require(Path(m["Source"]).exists(),"missing original bind source "+live)
        data=json.loads(src.read_text())
        require(set(data["services"])=={svc},"unexpected Compose service list")
        data["name"]=project
        s=data["services"][svc]
        s.update(image=image,container_name=name,restart="no")
        s.pop("build",None)
        for net in data.get("networks",{}).values():
            require(net.get("external") is True,"nonexternal Compose network")
        plans.append((live,svc,data,old,image_id,name,project))
    ROOT.mkdir(mode=0o700)
    records=[]
    for live,svc,data,old,image_id,name,project in plans:
        file=ROOT/(project+".json")
        file.write_text(json.dumps(data,indent=2))
        compose(project,file,"config","--quiet")
        compose(project,file,"create","--no-build",svc)
        x=inspect(name)
        verify(old,x,name,image_id,project)
        if live=="davarna-bot":
            patch_bot(x["Id"])
        records.append({"live":live,"container":name,"id":x["Id"],"image_id":image_id,
                        "compose":str(file),"compose_sha256":hashlib.sha256(file.read_bytes()).hexdigest()})
        (ROOT/"manifest.json").write_text(json.dumps(records,indent=2))
        print("COLD_ROLLBACK_CREATED="+name+" ID="+x["Id"])
    require(snapshot()==before,"active services changed")
    for r in records:
        x=inspect(r["id"])
        require(x["State"]["Status"]=="created" and x["HostConfig"]["RestartPolicy"]["Name"]=="no","rollback state changed")
    print("COLD_ROLLBACK_REBUILD=PASS")
    print("ACTIVE_CONTAINERS_UNCHANGED=YES")
    print("ROLLBACK_CONTAINERS_STARTED=0")
    print("MANIFEST="+str(ROOT/"manifest.json"))
    print("OLD_ROLLBACK_SCRIPTS_INVALID=YES")

if __name__=="__main__":
    try:
        require(os.geteuid()==0,"root required")
        with open("/root/davarna-release.lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    except Exception as e:
        print("REBUILD_STOPPED="+(str(e) if isinstance(e,RuntimeError) else type(e).__name__))
        print("DO_NOT_START_OR_PRUNE; REVIEW_PARTIAL_RECOVERY")
        sys.exit(1)
