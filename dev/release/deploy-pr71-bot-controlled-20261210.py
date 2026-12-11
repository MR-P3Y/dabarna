#!/usr/bin/env python3
"""PR71 permanent bot-only rollout. Does not close games, modify settings or write SQL."""
import fcntl
import hashlib
import json
import os
import signal
import subprocess as sp
import sys
import time
from pathlib import Path

os.umask(0o077)
ROOT = Path("/root/davarna-production-candidates/bot-xpuaptlr")
FILE = ROOT / "compose.json"
JOURNAL = ROOT / "pr71-cutover-journal.json"
NAME = "davarna-bot"
PROJECT = "davarna-bot-prod"
SERVICE = "bot"
IMAGE = "dabarna-bot:hotfix-include-counts-20261208"
IMAGE_ID = "sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a"
OLD_ID = "4cb905f32fdc818eb8c1169e0f22a397da41b33f83859291c55c45b52e1e4959"
OLD_IMAGE = "sha256:7b387753c854562016e8a7ee719fb0f5b8f13e086969d51dc6e1534920343c8b"
CHECKSUM = "a5f33a6d54fde5d913a8dfe501dc97fd3d5023c09e576a19fedf50f746518766"
BACKUP_NAME = NAME + "-rollback-pr71-" + OLD_ID[:12]
OTHERS = ("davarna-backend", "davarna-player-ui-pr70", "davarna-mysql",
          "davarna-redis", "node", "peymoonnet-bot", "peymoonnet-backend", "peymoonnet-db")

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def run(*args, timeout=90):
    try:
        return sp.check_output(args, stderr=sp.PIPE, text=True, timeout=timeout)
    except (sp.CalledProcessError, sp.TimeoutExpired):
        raise RuntimeError("command failed: " + " ".join(args[:2])) from None

def docker(*args, timeout=90):
    return run("docker", *args, timeout=timeout)

def inspect(name):
    return json.loads(docker("inspect", name))[0]

def lookup(name):
    ids = docker("ps", "-aq", "--no-trunc", "--filter", "name=^/" + name + "$").split()
    require(len(ids) <= 1, "ambiguous container name")
    return inspect(ids[0]) if ids else None

def project_ids():
    return docker("ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + PROJECT).split()

def compose(*args):
    return run("docker", "compose", "--env-file", "/dev/null", "-p", PROJECT, "-f", str(FILE), *args)

def healthy(x):
    return x["State"]["Running"] and x["State"].get("Health", {}).get("Status", "none") in ("healthy", "none")

def other_snapshot():
    out = {}
    for name in OTHERS:
        x = inspect(name)
        require(healthy(x), name + ": unhealthy")
        out[name] = [x["Id"], x["State"]["StartedAt"]]
    return out

def guard():
    sql = """
START TRANSACTION READ ONLY;
SELECT COALESCE((SELECT JSON_UNQUOTE(JSON_EXTRACT(v_json,'$.paused'))
 FROM app_settings WHERE k='game_autopilot_maintenance'),'missing'),
 (SELECT COUNT(*) FROM game_autopilot_configs WHERE level IN ('LOW','MEDIUM','HIGH') AND enabled=0),
 (SELECT COUNT(*) FROM game_autopilot_configs),
 (SELECT COUNT(*) FROM games WHERE status IN ('LOBBY','RUNNING')),
 (SELECT COUNT(*) FROM deposit_requests WHERE status IS NULL OR status NOT IN ('APPROVED','REJECTED')),
 (SELECT COUNT(*) FROM withdraw_requests WHERE status IS NULL OR status NOT IN ('PAID','REJECTED')),
 (SELECT COUNT(*) FROM crypto_deposit_requests WHERE status IS NULL OR status NOT IN ('EXPIRED','CANCELLED'));
COMMIT;
"""
    out = docker("exec", "davarna-mysql", "sh", "-ec",
                 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot "$MYSQL_DATABASE" -N -B -e "$1"',
                 "pr71-readonly", sql).strip().split("\t")
    require(len(out) == 7, "unexpected DB response")
    print("MAINTENANCE_PAUSED=" + out[0])
    for key, v in zip(("DISABLED_LEVELS", "TOTAL_LEVELS", "ACTIVE_GAMES",
                       "DEPOSITS_PENDING", "WITHDRAWALS_PENDING", "CRYPTO_NONTERMINAL"), out[1:]):
        print(key + "=" + v)
    require(out == ["true", "3", "3", "0", "0", "0", "0"], "release gate failed; no game will be closed")

def save(j, phase):
    j["phase"] = phase
    tmp = ROOT / "pr71-cutover-journal.tmp"
    with tmp.open("w") as f:
        json.dump(j, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, JOURNAL)
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print("PHASE=" + phase, flush=True)

def candidate(x):
    labels = x["Config"].get("Labels") or {}
    return (x["Name"] == "/" + NAME and x["Image"] == IMAGE_ID
            and labels.get("com.docker.compose.project") == PROJECT
            and labels.get("com.docker.compose.service") == SERVICE)

def wait_healthy(cid):
    end = time.monotonic() + 120
    while time.monotonic() < end:
        x = inspect(cid)
        if healthy(x) and x["State"].get("Health", {}).get("Status") == "healthy":
            return
        if not x["State"]["Running"] and not x["State"].get("Restarting"):
            raise RuntimeError("bot exited")
        time.sleep(2)
    raise RuntimeError("bot health timeout")

def check_created(old, new):
    require(candidate(new) and new["State"]["Status"] == "created", "candidate ownership/state mismatch")
    for k in ("Env", "Entrypoint", "Cmd", "User", "WorkingDir", "Healthcheck",
              "Tty", "OpenStdin", "StopSignal", "StopTimeout"):
        a, b = old["Config"].get(k), new["Config"].get(k)
        if k == "Env":
            a, b = sorted(a or []), sorted(b or [])
        require(a == b, "bot Config mismatch: " + k)
    for k in ("NetworkMode", "PortBindings", "Memory", "MemorySwap", "MemoryReservation",
              "NanoCpus", "CpuShares", "PidsLimit", "ReadonlyRootfs", "Privileged",
              "Tmpfs", "LogConfig", "RestartPolicy", "SecurityOpt", "CapAdd", "CapDrop"):
        require(old["HostConfig"].get(k) == new["HostConfig"].get(k), "bot HostConfig mismatch: " + k)
    def mounts(x):
        return sorted((m["Type"], m["Source"], m["Destination"], m["RW"], m.get("Propagation"))
                      for m in x["Mounts"])
    require(mounts(old) == mounts(new), "bot mount mismatch")
    print("BOT_RUNTIME_CONTRACT=PASS")

def preflight():
    require(not JOURNAL.exists(), "existing rollout journal; do not retry deployment")
    require(ROOT.is_dir() and not ROOT.is_symlink() and not ROOT.stat().st_mode & 0o077, "unsafe release directory")
    require(not FILE.is_symlink() and hashlib.sha256(FILE.read_bytes()).hexdigest() == CHECKSUM, "Compose checksum mismatch")
    old = inspect(NAME)
    require(old["Id"] == OLD_ID and old["Image"] == OLD_IMAGE and healthy(old), "old bot identity or health mismatch")
    require(old["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped", "unexpected restart policy")
    require(lookup(BACKUP_NAME) is None and not project_ids(), "rollout destination already exists")
    image = json.loads(docker("image", "inspect", IMAGE))[0]
    require(image["Id"] == IMAGE_ID, "candidate image mismatch")
    resolved = json.loads(compose("config", "--format", "json"))
    svc = resolved["services"][SERVICE]
    require(svc["container_name"] == NAME and svc["image"] in (IMAGE, "docker.io/library/" + IMAGE), "Compose target mismatch")
    require(svc["environment"] == dict(v.split("=", 1) for v in old["Config"]["Env"]), "Compose environment mismatch")
    others = other_snapshot()
    guard()
    require(other_snapshot() == others, "other services changed during preflight")
    print("PR71_PREFLIGHT=PASS")
    return old, {"others": others, "old_id": OLD_ID, "new_id": None}

def rollback(j):
    require(j["old_id"] == OLD_ID, "journal old ID mismatch")
    old = inspect(OLD_ID)
    require(old["Image"] == OLD_IMAGE and old["Name"] in ("/" + NAME, "/" + BACKUP_NAME), "rollback original mismatch")
    current = lookup(NAME)
    new = None
    if current and current["Id"] != OLD_ID:
        require(candidate(current), "rollback refused unrelated container")
        require(not j.get("new_id") or j["new_id"] == current["Id"], "rollback new ID mismatch")
        new = current
    require(not (old["State"]["Running"] and new and new["State"]["Running"]), "two bots running; manual recovery required")
    save(j, "ROLLBACK_STARTED")
    if new:
        docker("update", "--restart=no", new["Id"])
        if inspect(new["Id"])["State"]["Running"]:
            docker("stop", "--time", "60", new["Id"], timeout=80)
        require(not inspect(new["Id"])["State"]["Running"], "candidate still running")
        docker("rm", new["Id"])
    if inspect(OLD_ID)["Name"] != "/" + NAME:
        require(lookup(NAME) is None, "original name occupied")
        docker("rename", OLD_ID, NAME)
    docker("update", "--restart=unless-stopped", OLD_ID)
    if not inspect(OLD_ID)["State"]["Running"]:
        docker("start", OLD_ID)
    wait_healthy(OLD_ID)
    save(j, "ROLLED_BACK")
    print("PR71_ROLLBACK=PASS")
    require(other_snapshot() == j["others"], "other service state changed")
    print("OTHER_CONTAINERS_UNCHANGED=YES")

def deploy():
    old, j = preflight()
    save(j, "PREFLIGHT")
    try:
        guard()
        save(j, "STOPPING_OLD_BOT")
        docker("stop", "--time", "60", OLD_ID, timeout=80)
        x = inspect(OLD_ID)
        require(not x["State"]["Running"] and x["State"]["ExitCode"] != 137 and not x["State"]["OOMKilled"], "old bot did not stop cleanly")
        docker("update", "--restart=no", OLD_ID)
        guard()
        docker("rename", OLD_ID, BACKUP_NAME)
        compose("create", "--no-build", SERVICE)
        new = inspect(NAME)
        require(candidate(new), "unexpected created bot")
        j["new_id"] = new["Id"]
        save(j, "CANDIDATE_CREATED")
        check_created(old, new)
        require(other_snapshot() == j["others"], "other service changed before bot start")
        guard()
        require(not inspect(OLD_ID)["State"]["Running"], "old bot restarted unexpectedly")
        docker("start", new["Id"])
        wait_healthy(new["Id"])
        active = inspect(new["Id"])
        require(candidate(active) and healthy(active), "new bot identity or health mismatch")
        before_aliases = set(old["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or [])
        endpoint = active["NetworkSettings"]["Networks"]["davarna_default"]
        require(endpoint.get("IPAddress") and before_aliases <= set(endpoint.get("Aliases") or []), "bot endpoint/alias mismatch")
        retained = inspect(OLD_ID)
        require(not retained["State"]["Running"] and retained["HostConfig"]["RestartPolicy"]["Name"] == "no", "old bot not safely retained")
        require(other_snapshot() == j["others"], "other service state changed")
        save(j, "DEPLOYED")
        print("PR71_DEPLOYMENT=PASS")
        print("ACTIVE_IMAGE=" + IMAGE)
        print("ROLLBACK_CONTAINER=" + BACKUP_NAME)
        print("OTHER_CONTAINERS_UNCHANGED=YES")
        print("NO_EXPLICIT_GAME_CLOSE_OR_FINANCIAL_SQL_WRITE=YES")
        print("TELEGRAM_BOT_VALIDATION=PENDING")
    except BaseException as exc:
        print("PR71_CUTOVER_FAILED=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            rollback(j)
        except BaseException as recovery:
            print("ROLLBACK_REVIEW_REQUIRED=" + (str(recovery) if isinstance(recovery, RuntimeError) else type(recovery).__name__))
            print("RECOVERY_JOURNAL=" + str(JOURNAL))
        raise SystemExit(1) from None

def interrupt(signum, frame):
    raise RuntimeError("release interrupted")

if __name__ == "__main__":
    require(os.geteuid() == 0, "root required")
    require(len(sys.argv) == 2 and sys.argv[1] in ("preflight", "deploy", "rollback"), "usage: script preflight|deploy|rollback")
    with open("/root/davarna-release.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGINT, interrupt)
        signal.signal(signal.SIGTERM, interrupt)
        try:
            if sys.argv[1] == "preflight":
                preflight()
                print("PRODUCTION_NOT_MODIFIED=YES")
            elif sys.argv[1] == "deploy":
                deploy()
            else:
                j = json.loads(JOURNAL.read_text())
                require(j["phase"] != "ROLLED_BACK", "already rolled back")
                rollback(j)
        except Exception as exc:
            print("RELEASE_STOPPED=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
            raise SystemExit(1) from None
