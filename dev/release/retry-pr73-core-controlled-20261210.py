#!/usr/bin/env python3
"""PR73 Core-only cutover; retain current PR72 and older cold rollback assets."""
import fcntl
import hashlib
import importlib.util
import json
import os
import signal
import stat
import subprocess as sp
import sys
import tempfile
from pathlib import Path

os.umask(0o077)
WORK = Path("/root/pr73-staging-pmFjRq")
FIRST_JOURNAL = WORK / "pr73-cutover-journal.json"
JOURNAL = WORK / "pr73-cutover-retry-journal.json"
COMPOSE = Path("/root/pr72-compose-pibgkyad/davarna-core-prod/compose-reviewed.json")
OVERRIDE = WORK / "core/core-override.json"
AUDIT = Path("/usr/local/sbin/davarna-autopilot-health-audit.sh")
MONITOR = WORK / "monitor"
COLD = Path("/root/davarna-reconstructed-rollbacks-20261210/manifest.json")
REF = "533855bc9eac48929efa2822c1a3c8fc712b4fc7"
OLD = "8243cd9f9ee3800e1a95eb15d44c951ad62b181469f7d979f006061d181ad7b6"
OLD_IMAGE = "sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0"
NEW_IMAGE = "sha256:e3008f16d3cb6abae843b09e1a608a512780e134eca2d79b5018748d9e079f26"
TAG = "dabarna-backend:worker-shutdown-core-533855bc9eac"
NAME = "davarna-backend"
BACKUP = "davarna-backend-rollback-pr73-8243cd9f9ee3"
FAILED = "davarna-backend-failed-pr73-533855bc9eac"
PROJECT = "davarna-core-pr73-prod"
AUDIT_OLD = "683bacc0c370ab17809cc82e1d59c59cee8d7613c164cd031c034398c1613ce6"
AUDIT_NEW = "34dac437dbacad9bed1d977c581022a7318a0854347ddd0f57a6eaf291dafc9f"
COMPOSE_SHA = "9391a51e4aa46b24ece8bcbbd9c32536743d95bc01e15c29a9b733ff0553dbd0"
START = ["python", "-m", "app.server"]

# Reuse the previously exercised route, readiness and Docker helpers at the
# pinned staging checkout. Importing the module does not run its deployment.
spec = importlib.util.spec_from_file_location("pr72_helpers", WORK / "source/dev/release/deploy-pr72-controlled-20261209.py")
h = importlib.util.module_from_spec(spec)
spec.loader.exec_module(h)
require, run, docker, inspect, lookup = h.require, h.run, h.docker, h.inspect, h.lookup

def sha(path):
    require(path.is_file() and not path.is_symlink(), "invalid file: " + str(path))
    return hashlib.sha256(path.read_bytes()).hexdigest()

def others():
    result = h.other_snapshot()
    p = inspect("davarna-player-ui-pr70")
    require(h.healthy(p), "player unhealthy")
    result["davarna-player-ui-pr70"] = [p["Id"], p["State"]["StartedAt"]]
    return result

def cold_guard():
    records = json.loads(COLD.read_text())
    require(len(records) == 3, "unexpected cold inventory")
    for r in records:
        x = inspect(r["id"])
        require(x["Name"] == "/" + r["container"] and x["Image"] == r["image_id"], "cold identity mismatch")
        require(not x["State"]["Running"] and x["HostConfig"]["RestartPolicy"]["Name"] == "no", "cold rollback not stopped")
        require(sha(Path(r["compose"])) == r["compose_sha256"], "cold Compose checksum mismatch")

def db_guard():
    sql = """START TRANSACTION READ ONLY;
SELECT (SELECT COUNT(*) FROM games WHERE status IN ('LOBBY','RUNNING')),
 (SELECT COUNT(*) FROM deposit_requests WHERE status IS NULL OR status NOT IN ('APPROVED','REJECTED')),
 (SELECT COUNT(*) FROM withdraw_requests WHERE status IS NULL OR status NOT IN ('PAID','REJECTED')),
 (SELECT COUNT(*) FROM crypto_deposit_requests WHERE status IS NULL OR status NOT IN ('EXPIRED','CANCELLED')),
 (SELECT COUNT(*) FROM game_autopilot_configs WHERE level IN ('LOW','MEDIUM','HIGH') AND enabled=0),
 (SELECT COUNT(*) FROM app_settings WHERE k='game_autopilot_maintenance' AND JSON_UNQUOTE(JSON_EXTRACT(v_json,'$.paused'))='true');
COMMIT;"""
    out = docker("exec", "davarna-mysql", "sh", "-ec",
                 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot "$MYSQL_DATABASE" -N -B -e "$1"',
                 "pr73-readonly", sql).strip().split()
    require(out == ["0","0","0","0","3","1"], "DB guard failed: active/pending work or maintenance state changed")
    print("DB_GUARD=PASS", flush=True)

def write(j, phase):
    j["phase"] = phase
    fd, path = tempfile.mkstemp(dir=WORK, prefix=".pr73-journal-")
    with os.fdopen(fd, "w") as f:
        json.dump(j, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path, JOURNAL)
    fd = os.open(WORK, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print("PHASE=" + phase, flush=True)

def audit_replace(source, expected, target):
    require(sha(AUDIT) == expected and sha(source) == target, "audit changed since review")
    info = AUDIT.stat()
    fd, path = tempfile.mkstemp(dir=AUDIT.parent, prefix=".pr73-audit-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(source.read_bytes())
            os.fchown(f.fileno(), info.st_uid, info.st_gid)
            os.fchmod(f.fileno(), stat.S_IMODE(info.st_mode))
            f.flush()
            os.fsync(f.fileno())
        require(sha(Path(path)) == target and sha(AUDIT) == expected, "audit race or checksum mismatch")
        os.replace(path, AUDIT)
    finally:
        if os.path.exists(path):
            os.unlink(path)
    require(sha(AUDIT) == target, "installed audit checksum mismatch")

def candidate(x):
    labels = x["Config"].get("Labels") or {}
    return x["Image"] == NEW_IMAGE and labels.get("com.docker.compose.project") == PROJECT and labels.get("com.docker.compose.service") == "backend"

def mounts(x):
    return sorted((m["Type"],m["Source"],m["Destination"],m["RW"],m.get("Propagation")) for m in x["Mounts"])

def validate_created(x, old, retained=False):
    expected_name = FAILED if retained else NAME
    require(candidate(x) and x["Name"] == "/" + expected_name and x["State"]["Status"] == "created" and not x["State"]["Running"], "candidate ownership/state mismatch")
    require(x["State"]["StartedAt"].startswith("0001-01-01"), "candidate has already started")
    require([x["Path"], *x["Args"]] == START and x["Config"].get("StopTimeout") == 120, "candidate command/stop budget mismatch")
    for k in ("Env","Entrypoint","User","WorkingDir","Healthcheck","ExposedPorts","Volumes","StopSignal","Tty","OpenStdin"):
        a,b = old["Config"].get(k), x["Config"].get(k)
        if k == "Env":
            a,b = sorted(a or []),sorted(b or [])
        require(a == b, "candidate Config mismatch: " + k)
    differences = []
    for k in sorted(set(old["HostConfig"]) | set(x["HostConfig"])):
        a,b = old["HostConfig"].get(k), x["HostConfig"].get(k)
        if k == "RestartPolicy" and retained:
            require(b == {"Name":"no","MaximumRetryCount":0}, "retained candidate restart policy differs")
            continue
        if k == "OomKillDisable":
            # Docker API may serialize the default as null or false. Neither
            # disables OOM killing. True must never be treated as equivalent.
            if (a is None or a is False) and (b is None or b is False):
                print("OOM_DEFAULT_EQUIVALENCE=" + repr(a) + "/" + repr(b))
                continue
        if a != b and (a,b) not in ((None,[]),([],None)):
            differences.append(k)
    require(not differences, "candidate HostConfig mismatch: " + ", ".join(differences))
    require(mounts(x) == mounts(old), "candidate mount mismatch")
    require(set(x["NetworkSettings"]["Networks"]) == {"davarna_default"}, "candidate network mismatch")

def preflight():
    require(not JOURNAL.exists(), "existing journal; do not repeat deployment")
    require(sha(COMPOSE) == COMPOSE_SHA, "Core Compose checksum mismatch")
    require(sha(AUDIT) == AUDIT_OLD and sha(MONITOR/"audit.original.sh") == AUDIT_OLD and sha(MONITOR/"audit.candidate.sh") == AUDIT_NEW, "monitor checksum mismatch")
    require(json.loads(OVERRIDE.read_text()) == {"services":{"backend":{"image":TAG,"command":START,"stop_grace_period":"120s"}}}, "unexpected Compose override")
    m = json.loads((WORK/"core/manifest.json").read_text())
    require(m == {"ref":REF,"compose_verified":True,"images":{"core":{"tag":TAG,"id":NEW_IMAGE,"base_id":OLD_IMAGE}}}, "unexpected staging manifest")
    require(docker("image","inspect","-f","{{.Id}}",TAG).strip() == NEW_IMAGE, "staged image missing or retagged")
    old = inspect(NAME)
    require(old["Id"] == OLD and old["Image"] == OLD_IMAGE and h.healthy(old), "live PR72 Core mismatch")
    require([old["Path"],*old["Args"]] == ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000"], "unexpected old command")
    require(old["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped", "unexpected restart policy")
    require(not lookup(BACKUP), "rollback name occupied")
    first = json.loads(FIRST_JOURNAL.read_text())
    require(first["phase"] == "ROLLED_BACK" and first["old_id"] == OLD and first.get("new_id"), "first attempt not safely rolled back")
    retained = inspect(first["new_id"])
    require(h.project_ids(PROJECT) == [retained["Id"]], "unexpected candidate project inventory")
    validate_created(retained, old, retained=True)
    print("RETAINED_CANDIDATE_OFFLINE_CONTRACT=PASS", flush=True)
    require(set(old["NetworkSettings"]["Networks"]) == {"davarna_default"}, "old network mismatch")
    cold_guard()
    db_guard()
    preserved = others()
    h.check_routes()
    require(others() == preserved, "protected services changed")
    return {"old_id":OLD,"new_id":retained["Id"],"others":preserved,"old_snapshot":old}

def rollback(j):
    require(j["old_id"] == OLD, "wrong journal")
    old = inspect(OLD)
    require(old["Image"] == OLD_IMAGE and old["Name"] in ("/"+NAME,"/"+BACKUP), "rollback identity mismatch")
    current = lookup(NAME)
    if current and current["Id"] != OLD:
        require(candidate(current) and (not j["new_id"] or current["Id"] == j["new_id"]), "refusing unrelated live Core")
        require(not old["State"]["Running"] and not lookup(FAILED), "rollback conflict")
        docker("update","--restart=no",current["Id"])
        if current["State"]["Running"]:
            docker("stop","--time","120",current["Id"],timeout=145)
        require(not inspect(current["Id"])["State"]["Running"], "candidate still running")
        docker("rename",current["Id"],FAILED)
    if inspect(OLD)["Name"] != "/"+NAME:
        require(not lookup(NAME), "Core name occupied")
        docker("rename",OLD,NAME)
    docker("update","--restart=unless-stopped",OLD)
    if not inspect(OLD)["State"]["Running"]:
        docker("start",OLD)
    h.wait_healthy(OLD)
    if sha(AUDIT) == AUDIT_NEW:
        audit_replace(MONITOR/"audit.original.sh", AUDIT_NEW, AUDIT_OLD)
    else:
        require(sha(AUDIT) == AUDIT_OLD, "unexpected audit bytes; manual review required")
    h.check_routes()
    cold_guard()
    write(j,"ROLLED_BACK")
    print("PR73_ROLLBACK=PASS")

def deploy():
    j = preflight()
    write(j,"PREFLIGHT")
    try:
        docker("stop","--time","60",OLD,timeout=80)
        old = inspect(OLD)
        require(not old["State"]["Running"] and old["State"]["ExitCode"] in (0,143) and not old["State"]["OOMKilled"], "old Core stop not clean")
        docker("update","--restart=no",OLD)
        db_guard()
        docker("rename",OLD,BACKUP)
        write(j,"PR72_RETAINED")
        # Reuse the exact never-started candidate from the first attempt.
        # All runtime checks ran before stopping the old service.
        retained = inspect(j["new_id"])
        validate_created(retained,j["old_snapshot"],retained=True)
        docker("rename",j["new_id"],NAME)
        docker("update","--restart=unless-stopped",j["new_id"])
        x = inspect(NAME)
        require(candidate(x) and x["Id"] == j["new_id"], "unexpected candidate identity")
        write(j,"CREATED")
        validate_created(x,j["old_snapshot"])
        require(others() == j["others"], "protected service changed")
        db_guard()
        docker("start",x["Id"])
        h.wait_healthy(x["Id"])
        h.check_routes(new=True)
        new = inspect(x["Id"])
        aliases = set(j["old_snapshot"]["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or [])
        endpoint = new["NetworkSettings"]["Networks"]["davarna_default"]
        require(endpoint.get("IPAddress") and aliases <= set(endpoint.get("Aliases") or []), "Core DNS alias mismatch")
        require(h.healthy(new), "Core unhealthy")
        old = inspect(OLD)
        require(not old["State"]["Running"] and old["HostConfig"]["RestartPolicy"]["Name"] == "no", "PR72 rollback not retained")
        db_guard()
        cold_guard()
        audit_replace(MONITOR/"audit.candidate.sh", AUDIT_OLD, AUDIT_NEW)
        report = run("bash",str(AUDIT),timeout=90)
        require("===== READ-ONLY SNAPSHOT COMPLETE =====" in report and "ALERT_COUNT: 0" in report, "installed audit reported fault/incomplete collection")
        require("davarna-backend critical_log_matches=0" in report and "davarna-bot critical_log_matches=0" in report, "recent worker errors")
        require(all("DISABLED_LANE level="+lvl in report for lvl in ("LOW","MEDIUM","HIGH")), "disabled lane status missing")
        require(others() == j["others"], "protected services changed during cutover")
        write(j,"DEPLOYED")
        print("PR73_DEPLOYMENT=PASS")
        print("MONITOR_PATCH=PASS")
        print("PR72_ROLLBACK="+BACKUP)
        print("OTHER_CONTAINERS_UNCHANGED=YES")
        print("NO_EXPLICIT_DB_WRITES=YES")
    except BaseException as exc:
        print("CUTOVER_FAILED="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__),flush=True)
        signal.signal(signal.SIGINT,signal.SIG_IGN)
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        try:
            rollback(j)
        except BaseException as recovery:
            print("ROLLBACK_REVIEW_REQUIRED="+(str(recovery) if isinstance(recovery,RuntimeError) else type(recovery).__name__))
            print("JOURNAL="+str(JOURNAL))
        raise SystemExit(1) from None

def interrupt(sig,frame):
    raise RuntimeError("cutover interrupted")

if __name__ == "__main__":
    require(os.geteuid()==0 and len(sys.argv)==2 and sys.argv[1] in ("deploy","rollback"),"root required; deploy|rollback")
    with open("/root/davarna-release.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        signal.signal(signal.SIGINT,interrupt)
        signal.signal(signal.SIGTERM,interrupt)
        try:
            if sys.argv[1]=="deploy":
                deploy()
            else:
                j=json.loads(JOURNAL.read_text())
                require(j["phase"]!="ROLLED_BACK","already rolled back")
                rollback(j)
        except Exception as exc:
            print("RELEASE_STOPPED="+(str(exc) if isinstance(exc,RuntimeError) else type(exc).__name__))
            raise SystemExit(1) from None
