#!/usr/bin/env python3
"""PR72 guarded two-service cutover. No game cancellation, SQL writes or DB restore."""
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
ROOT = Path("/root/pr72-compose-pibgkyad")
JOURNAL = ROOT / "cutover-journal.json"
TARGETS = [
    dict(name="davarna-backend", project="davarna-core-prod", service="backend",
         image="dabarna-backend:pr72-core-8a843d57dbf9",
         image_id="sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0",
         old_image="sha256:01947a0fb011b7c753d27cb1eeb0ffb414c8ed5eaa92f35eaddfddefad4f6239",
         checksum="9391a51e4aa46b24ece8bcbbd9c32536743d95bc01e15c29a9b733ff0553dbd0"),
    dict(name="davarna-player-ui-pr70", project="davarna-player-prod", service="davarna-player-ui-pr70",
         image="dabarna-backend:pr72-player-8a843d57dbf9",
         image_id="sha256:9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2",
         old_image="sha256:b0a9e829bb8d31f41aa05b7918b6aa3a5d3251bb479348291e91bda8d73c9d88",
         checksum="5b7470d6dbf26dd7a3bd27f83ef694da21588e8633274c0ea087574fdf428137"),
]
OTHERS = ("davarna-bot", "davarna-mysql", "davarna-redis", "node",
          "peymoonnet-bot", "peymoonnet-backend", "peymoonnet-db")

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def run(*args, timeout=90):
    # No subprocess stderr or command output is dumped on error: Docker
    # diagnostics can include production configuration or credentials.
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
    require(len(ids) <= 1, "ambiguous container name: " + name)
    return inspect(ids[0]) if ids else None

def healthy(x):
    return x["State"]["Running"] and x["State"].get("Health", {}).get("Status", "none") in ("healthy", "none")

def other_snapshot(require_health=True):
    result = {}
    for name in OTHERS:
        x = inspect(name)
        require(x["State"]["Running"], name + ": not running")
        if require_health:
            require(healthy(x), name + ": unhealthy")
        result[name] = [x["Id"], x["State"]["StartedAt"]]
    return result

def write_journal(j):
    tmp = ROOT / "cutover-journal.tmp"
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

def save(j, phase):
    j["phase"] = phase
    write_journal(j)
    print("PHASE=" + phase, flush=True)

def query_guard():
    sql = """
START TRANSACTION READ ONLY;
SELECT
 (SELECT COUNT(*) FROM games WHERE status='RUNNING'),
 (SELECT COUNT(*) FROM games g WHERE g.status='LOBBY' AND
  (COALESCE(g.sold_amount,0)<>0 OR EXISTS
   (SELECT 1 FROM game_purchases p WHERE p.game_id=g.id))),
 (SELECT COUNT(*) FROM deposit_requests WHERE status IS NULL OR status NOT IN ('APPROVED','REJECTED')),
 (SELECT COUNT(*) FROM withdraw_requests WHERE status IS NULL OR status NOT IN ('PAID','REJECTED')),
 (SELECT COUNT(*) FROM crypto_deposit_requests WHERE status IS NULL OR status NOT IN ('EXPIRED','CANCELLED'));
SELECT id,game_level,status,execution_source,COALESCE(sold_amount,0)
 FROM games WHERE status IN ('LOBBY','RUNNING') ORDER BY id;
COMMIT;
"""
    out = docker("exec", "davarna-mysql", "sh", "-ec",
                 'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot "$MYSQL_DATABASE" -N -B -e "$1"',
                 "pr72-readonly", sql).splitlines()
    require(bool(out), "empty DB guard response")
    counts = [int(x) for x in out[0].split("\t")]
    require(len(counts) == 5, "invalid DB guard response")
    for key, value in zip(("RUNNING", "LOBBIES_WITH_PURCHASES", "DEPOSITS_PENDING",
                           "WITHDRAWALS_PENDING", "CRYPTO_NONTERMINAL"), counts):
        print(f"{key}={value}", flush=True)
    for row in out[1:]:
        print("ACTIVE_GAME=" + row.replace("\t", " "), flush=True)
    require(not any(counts), "active games with sales or nonterminal financial requests; no game will be closed")
    return out[1:]

def curl_code(url, public=False):
    args = ["curl", "--noproxy", "*", "-sS", "--max-time", "12", "-o", "/dev/null", "-w", "%{http_code}"]
    if public:
        # Use the real public DNS/TLS path; the local origin certificate
        # does not validate against NODE2\'s default trust store.
        require(url.startswith("https://davarna.peymoonnet.de/"), "unexpected public URL")
        args += ["-H", "Cache-Control: no-cache"]
    try:
        code = run(*args, url, timeout=18).strip()
    except RuntimeError:
        raise RuntimeError("HTTP connection check failed: " + url) from None
    print("HTTP_CHECK=" + url + " STATUS=" + code, flush=True)
    return code

def curl_body(url, public=False):
    # Report the safe, fixed URL and status, never the response body or
    # diagnostic headers. Require HTTP 200 rather than accepting redirects.
    args = ["curl", "--noproxy", "*", "-sS", "--max-time", "15",
            "-w", "\n%{http_code}"]
    if public:
        # Use the real public DNS/TLS path; the local origin certificate
        # does not validate against NODE2\'s default trust store.
        require(url.startswith("https://davarna.peymoonnet.de/"), "unexpected public URL")
        args += ["-H", "Cache-Control: no-cache"]
    try:
        response = sp.check_output([*args, url], stderr=sp.PIPE, timeout=20)
    except sp.CalledProcessError as exc:
        raise RuntimeError("HTTP connection failed: " + url + " curl_exit=" + str(exc.returncode)) from None
    except sp.TimeoutExpired:
        raise RuntimeError("HTTP timeout: " + url) from None
    body, sep, code = response.rpartition(b"\n")
    require(bool(sep) and len(code) == 3 and code.isdigit(), "invalid HTTP status output: " + url)
    status = code.decode("ascii")
    print("HTTP_CHECK=" + url + " STATUS=" + status, flush=True)
    require(status == "200", "HTTP body check failed: " + url + " status=" + status)
    return body

def check_routes(new=False):
    core = "http://127.0.0.1:18080"
    player = "http://127.0.0.1:18670"
    public = "https://davarna.peymoonnet.de"
    h = json.loads(curl_body(core + "/health/db"))
    require(h.get("ok") is True, "core health response failed")
    for base, path, expected, pub in [
        (core, "/mini-api/me/active-games", "404", False),
        (core, "/mini-api/admin/autopilot/runtime", "401", False),
        (player, "/mini-api/me/active-games", "401", False),
        (player, "/mini-api/admin/autopilot/runtime", "404", False),
        (public, "/mini-api/me/active-games", "401", True),
        (public, "/mini-api/admin/autopilot/runtime", "401", True),
    ]:
        require(curl_code(base + path, pub) == expected, "route mismatch: " + base + path)
    for name in ("app.js", "app.en.js", "index.html", "en.html"):
        local = curl_body(player + "/mini/" + name)
        # Fresh query key prevents stale edge assets from passing verification.
        remote = curl_body(public + "/mini/" + name + "?pr72_verify=" + str(time.time_ns()), True)
        require(local == remote, "Nginx/player asset differs: " + name)
        if new:
            expected = docker("exec", "davarna-player-ui-pr70", "sha256sum",
                              "/app/app/static/mini/" + name).split()[0]
            require(hashlib.sha256(local).hexdigest() == expected, "served asset checksum differs: " + name)
            if name.endswith(".html"):
                require(b"autopilot-control=20261209-maintenance" in local, "cache version missing: " + name)
            else:
                require(b"saveAutopilotMaintenance" in local and b"closeSystemLobby" in local,
                        "new UI controls missing: " + name)
    print("HTTP_ROUTE_AND_ASSET_CHECK=" + ("NEW_PASS" if new else "BASELINE_PASS"), flush=True)

def wait_healthy(cid, limit=120):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        x = inspect(cid)
        if healthy(x) and x["State"].get("Health", {}).get("Status") == "healthy":
            return
        if not x["State"]["Running"] and not x["State"].get("Restarting"):
            raise RuntimeError("container exited: " + x["Name"])
        time.sleep(2)
    raise RuntimeError("health timeout: " + cid[:12])

def compose_create(t):
    file = ROOT / t["project"] / "compose-reviewed.json"
    run("docker", "compose", "--env-file", "/dev/null", "-p", t["project"],
        "-f", str(file), "create", "--no-build", t["service"], timeout=90)

def project_ids(project):
    return docker("ps", "-aq", "--no-trunc", "--filter",
                  "label=com.docker.compose.project=" + project).split()

def is_candidate(x, t):
    return (x["Image"] == t["image_id"]
            and x["Name"] == "/" + t["name"]
            and x["Config"].get("Labels", {}).get("com.docker.compose.project") == t["project"]
            and x["Config"].get("Labels", {}).get("com.docker.compose.service") == t["service"])

def validate_created(x, t, old):
    require(is_candidate(x, t), t["name"] + ": new container ownership/image mismatch")
    require(x["State"]["Status"] == "created", t["name"] + ": unexpected container state")
    for key in ("Env", "Entrypoint", "Cmd", "User", "WorkingDir", "Healthcheck"):
        a, b = old["Config"].get(key), x["Config"].get(key)
        if key == "Env":
            a, b = sorted(a or []), sorted(b or [])
        require(a == b, t["name"] + ": runtime mismatch " + key)
    for key in ("NetworkMode", "PortBindings", "Memory", "MemorySwap", "ReadonlyRootfs",
                "Privileged", "Tmpfs", "LogConfig", "RestartPolicy", "SecurityOpt", "CapAdd", "CapDrop"):
        require(old["HostConfig"].get(key) == x["HostConfig"].get(key), t["name"] + ": host mismatch " + key)
    def mounts(v):
        return sorted((m["Type"], m["Source"], m["Destination"], m["RW"], m.get("Propagation"))
                      for m in v["Mounts"])
    require(mounts(old) == mounts(x), t["name"] + ": mount mismatch")

def rollback(j):
    # Pre-validate every target before stopping or removing anything.
    pairs = []
    for t in j["targets"]:
        old = inspect(t["old_id"])
        require(old["Image"] == t["old_image"], "rollback original image mismatch")
        require(old["Name"] in ("/" + t["name"], "/" + t["backup"]), "rollback original name mismatch")
        current = lookup(t["name"])
        new = None
        if current and current["Id"] != old["Id"]:
            require(is_candidate(current, t), "rollback refused unrelated container: " + t["name"])
            require(not t.get("new_id") or current["Id"] == t["new_id"], "rollback candidate ID mismatch")
            new = current
        if t.get("new_id") and not new:
            # Candidate may have been removed during an interrupted rollback.
            require(not project_ids(t["project"]), "unexpected remaining candidate")
        require(not (old["State"]["Running"] and new and new["State"]["Running"]),
                "two copies running: manual review required")
        pairs.append((t, old, new))
    save(j, "ROLLBACK_STARTED")
    for t, old, new in reversed(pairs):
        if new:
            docker("update", "--restart=no", new["Id"])
            if inspect(new["Id"])["State"]["Running"]:
                docker("stop", "--time", "60", new["Id"], timeout=80)
            require(not inspect(new["Id"])["State"]["Running"], "candidate still running")
            docker("rm", new["Id"])
    for t, old, new in pairs:
        old = inspect(t["old_id"])
        if old["Name"] != "/" + t["name"]:
            require(lookup(t["name"]) is None, "rollback name occupied")
            docker("rename", t["old_id"], t["name"])
        docker("update", "--restart=" + t["restart"], t["old_id"])
        if not inspect(t["old_id"])["State"]["Running"]:
            docker("start", t["old_id"])
    for t, _, _ in pairs:
        wait_healthy(t["old_id"])
    check_routes()
    save(j, "ROLLED_BACK")
    print("ROLLBACK=PASS")
    # Other services were not modified; a concurrent external restart must
    # be reported separately instead of silently claiming exact equality.
    require(other_snapshot() == j["others"], "other service state changed during release")
    print("OTHER_CONTAINERS_UNCHANGED=YES")

def preflight():
    require(not JOURNAL.exists(), "existing release journal; do not repeat deployment")
    require(ROOT.is_dir() and not ROOT.is_symlink() and not ROOT.stat().st_mode & 0o077, "unsafe release directory")
    others = other_snapshot()
    records = []
    for spec in TARGETS:
        t = dict(spec)
        path = ROOT / t["project"]
        file = path / "compose-reviewed.json"
        require(not file.is_symlink() and hashlib.sha256(file.read_bytes()).hexdigest() == t["checksum"],
                "reviewed Compose checksum mismatch")
        old = inspect(t["name"])
        saved = json.loads((path / "original.json").read_text())
        require(healthy(old) and old["Image"] == t["old_image"], "old service/image mismatch")
        for key in ("Id", "Image", "Config", "HostConfig", "Mounts"):
            require(old[key] == saved[key], t["name"] + ": live snapshot mismatch: " + key)
        require(old["State"]["StartedAt"] == saved["State"]["StartedAt"], "old container restarted")
        img = json.loads(docker("image", "inspect", t["image"]))[0]
        require(img["Id"] == t["image_id"], "candidate tag changed")
        require(not project_ids(t["project"]), "destination Compose project not empty")
        t["old_id"] = old["Id"]
        t["backup"] = t["name"] + "-rollback-pr72-" + old["Id"][:12]
        require(lookup(t["backup"]) is None, "rollback name already occupied")
        t["restart"] = old["HostConfig"]["RestartPolicy"]["Name"]
        require(t["restart"] == "unless-stopped", "unexpected restart policy")
        t["new_id"] = None
        records.append(t)
    run("nginx", "-t")
    backup = Path("/root/davarna-full-backups/20261209T135723Z")
    require((backup / "SHA256SUMS").is_file(), "verified backup manifest unavailable")
    # Verify existing backup without exposing its contents.
    try:
        sp.run(["sha256sum", "--check", "--status", "SHA256SUMS"], cwd=backup,
               check=True, stdout=sp.DEVNULL, stderr=sp.PIPE, timeout=120)
    except (sp.CalledProcessError, sp.TimeoutExpired):
        raise RuntimeError("backup checksum verification failed") from None
    print("BACKUP_CHECKSUM=PASS")
    check_routes()
    lobbies = query_guard()
    require(other_snapshot() == others, "other services changed during preflight")
    print("CUTOVER_PREFLIGHT=PASS", flush=True)
    return {"phase": "PREFLIGHT", "others": others, "targets": records, "preflight_lobbies": lobbies}

def deploy():
    j = preflight()
    write_journal(j)
    try:
        # Stop old core first; it is the only service serving mutable game and
        # financial routes. After graceful shutdown check the database again.
        # Player is read-only for the dedicated routes and stops next.
        for t in j["targets"]:
            save(j, "STOPPING_" + t["service"])
            require(inspect(t["old_id"])["State"]["Running"], "old service stopped unexpectedly")
            docker("stop", "--time", "60", t["old_id"], timeout=80)
            old = inspect(t["old_id"])
            require(not old["State"]["Running"], "old service still running")
            require(old["State"]["ExitCode"] != 137 and not old["State"]["OOMKilled"], "unclean stop")
            docker("update", "--restart=no", t["old_id"])
            if t["service"] == "backend":
                j["quiescent_lobbies"] = query_guard()
                save(j, "CORE_QUIESCENT")
        j["quiescent_lobbies"] = query_guard()
        save(j, "BOTH_OLD_STOPPED")
        for t in j["targets"]:
            require(not inspect(t["old_id"])["State"]["Running"], "original restarted before create")
        for t in j["targets"]:
            docker("rename", t["old_id"], t["backup"])
            compose_create(t)
            new = inspect(t["name"])
            require(is_candidate(new, t), "created container not owned by release")
            t["new_id"] = new["Id"]
            save(j, "CREATED_" + t["service"])
            saved = json.loads((ROOT / t["project"] / "original.json").read_text())
            validate_created(new, t, saved)
        require(other_snapshot(require_health=False) == j["others"], "other service changed before start")
        require(query_guard() == j["quiescent_lobbies"], "lobby snapshot changed while core stopped")
        save(j, "STARTING_CANDIDATES")
        for t in j["targets"]:
            docker("start", t["new_id"])
        for t in j["targets"]:
            wait_healthy(t["new_id"])
        check_routes(new=True)
        for t in j["targets"]:
            old, new = inspect(t["old_id"]), inspect(t["new_id"])
            require(not old["State"]["Running"] and old["HostConfig"]["RestartPolicy"]["Name"] == "no",
                    "rollback original not safely retained")
            require(healthy(new) and is_candidate(new, t), "candidate not healthy")
            endpoint = new["NetworkSettings"]["Networks"]["davarna_default"]
            require(endpoint.get("IPAddress"), "candidate has no network endpoint")
            saved = json.loads((ROOT / t["project"] / "original.json").read_text())
            aliases = set(saved["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or [])
            require(aliases <= set(endpoint.get("Aliases") or []), "original DNS aliases missing")
            print("ACTIVE_SERVICE=" + t["name"] + " IMAGE=" + t["image"])
            print("ROLLBACK_CONTAINER=" + t["backup"])
        require(other_snapshot() == j["others"], "other services changed during cutover")
        save(j, "DEPLOYED")
        print("PR72_DEPLOYMENT=PASS")
        print("OTHER_CONTAINERS_UNCHANGED=YES")
        print("NO_EXPLICIT_GAME_CLOSE_OR_FINANCIAL_SQL_WRITE=YES")
        print("TELEGRAM_BROWSER_VALIDATION=PENDING")
    except BaseException as exc:
        print("CUTOVER_FAILED=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__), flush=True)
        # Prevent SIGINT/SIGTERM from interrupting recovery midway.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            rollback(j)
        except BaseException as recovery:
            print("ROLLBACK_REVIEW_REQUIRED=" + (str(recovery) if isinstance(recovery, RuntimeError) else type(recovery).__name__))
            print("RECOVERY_JOURNAL=" + str(JOURNAL))
        raise SystemExit(1) from None

def interrupt(signum, frame):
    raise RuntimeError("release interrupted by signal")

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
                print("PREFLIGHT_ONLY=PASS")
                print("PRODUCTION_NOT_MODIFIED=YES")
            elif sys.argv[1] == "deploy":
                deploy()
            else:
                j = json.loads(JOURNAL.read_text())
                require(j["phase"] != "ROLLED_BACK", "already rolled back")
                for t, spec in zip(j["targets"], TARGETS, strict=True):
                    require(all(t[k] == spec[k] for k in spec), "journal target mismatch")
                rollback(j)
        except Exception as exc:
            print("RELEASE_STOPPED=" + (str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__))
            raise SystemExit(1) from None
