#!/usr/bin/env python3
"""PR79 Player-only cutover; staged container only, no DB writes or other restarts."""
import argparse
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "stage_pr79", Path(__file__).with_name("stage-pr79-player-only-20261214.py"))
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)
require, dock, ins = stage.require, stage.dock, stage.ins
WORK = stage.WORK
JOURNAL = WORK / "cutover.json"
LIVE, TEMP = stage.NAME, stage.TEMP
LOCAL = "http://127.0.0.1:18670"
CORE = "http://127.0.0.1:18080"
PUBLIC = "https://davarna.peymoonnet.de"
PREFIX = "/app/app/static/mini/"
NO = {"Name": "no", "MaximumRetryCount": 0}
APPROVAL = "DEPLOY_EXACT_PR79_PLAYER_ONLY"
ROLLBACK = "RESTORE_EXACT_PR78_PLAYER_ONLY"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def private(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o077, "unsafe private file: " + path.name)
    return path.read_bytes()


def load_stage():
    require(WORK.is_dir() and not WORK.is_symlink() and WORK.stat().st_uid == 0
            and not WORK.stat().st_mode & 0o077, "unsafe stage directory")
    raw = private(stage.STAGED)
    m = json.loads(raw)
    require(m["phase"] == "STAGED" and m["source"] == stage.SOURCE
            and m["old_name"] == LIVE and m["candidate_name"] == TEMP
            and m["project"] == stage.PROJECT, "stage identity drift")
    for key in ("old_container_id", "candidate_container_id"):
        require(re.fullmatch(r"[a-f0-9]{64}", m[key]), "invalid container ID")
    for key in ("old_image_id", "candidate_image_id"):
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", m[key]), "invalid image ID")
    require(m["old_container_id"] != m["candidate_container_id"]
            and m["old_image_id"] != m["candidate_image_id"], "identical old and candidate")
    require(set(m["protected"]) == set(stage.OTHER), "protected inventory drift")
    require(set(m["asset_hashes"]) == {PREFIX + p for p in stage.ASSETS}
            and all(re.fullmatch(r"[a-f0-9]{64}", h) for h in m["asset_hashes"].values()),
            "invalid asset manifest")
    prepared_raw = private(stage.PREPARED)
    prepared = json.loads(prepared_raw)
    require(digest(prepared_raw) == m["release_manifest_sha256"]
            and prepared["source_ref"] == stage.SOURCE
            and prepared["status"] == "NON_DEPLOYED"
            and prepared["old_player_container_id"] == m["old_container_id"]
            and prepared["old_player_image_id"] == m["old_image_id"]
            and prepared["candidate_image_id"] == m["candidate_image_id"]
            and prepared["candidate_tag"] == m["candidate_image_tag"]
            and prepared["asset_hashes"] == m["asset_hashes"], "prepared manifest drift")
    prior = json.loads(private(stage.OLD_JOURNAL))
    require(prior["phase"] == "DEPLOYED"
            and prior["ref"] == "547fe7bab4c92491cd05b9caa7b69ea58511ac3f"
            and prior["targets"]["player"]["new"] == m["old_container_id"]
            and prior["targets"]["player"]["image"] == m["old_image_id"], "PR78 journal drift")
    return m, digest(raw)


def healthy(x):
    return x["State"]["Running"] and not x["State"].get("Restarting") \
        and x["State"].get("Health", {}).get("Status") == "healthy"


def protected(m):
    for name, saved in m["protected"].items():
        x = ins(name)
        require(healthy(x) and (x["Id"], x["Image"], x["State"]["StartedAt"])
                == (saved["id"], saved["image"], saved["started"]),
                "protected service drift: " + name)


def restart_arg(p):
    name, count = p["Name"], p["MaximumRetryCount"]
    require(name in ("no", "always", "unless-stopped", "on-failure")
            and isinstance(count, int) and count >= 0
            and (name == "on-failure" or count == 0), "invalid restart policy")
    return name + (":" + str(count) if count else "")


def names():
    return set(dock("ps", "-a", "--format", "{{.Names}}").decode().splitlines())


def backup(m):
    return LIVE + "-rollback-pr79-" + m["old_container_id"][:12]


def pair(m):
    old, new = ins(m["old_container_id"]), ins(m["candidate_container_id"])
    require((old["Id"], old["Image"]) == (m["old_container_id"], m["old_image_id"])
            and (new["Id"], new["Image"]) == (m["candidate_container_id"], m["candidate_image_id"]),
            "container identity drift")
    require(old["Name"] in ("/" + LIVE, "/" + backup(m))
            and new["Name"] in ("/" + LIVE, "/" + TEMP), "container name drift")
    for reserved, allowed in ((LIVE, (old, new)), (TEMP, (new,)), (backup(m), (old,))):
        if reserved in names():
            require(any(x["Name"] == "/" + reserved for x in allowed),
                    "unrelated container occupies reserved name")
    return old, new


def http(url, expected=200, body=True):
    args = ["curl", "--noproxy", "*", "-sS", "--max-time", "15"]
    if url.startswith(PUBLIC + "/"):
        args += ["-H", "Cache-Control: no-cache"]
    if not body:
        args += ["-o", "/dev/null"]
    raw = stage.run(*args, "-w", "\n%{http_code}", url)
    data, sep, code = raw.rpartition(b"\n")
    require(sep and code == str(expected).encode(), "HTTP status mismatch: " + url.split("?")[0])
    return data


def routes():
    require(json.loads(http(CORE + "/health/db")).get("ok") is True, "backend DB health failed")
    for base, path, status in (
        (CORE, "/mini-api/me/active-games", 404),
        (CORE, "/mini-api/admin/autopilot/runtime", 401),
        (LOCAL, "/mini-api/me/active-games", 401),
        (LOCAL, "/mini-api/admin/autopilot/runtime", 404),
        (PUBLIC, "/mini-api/me/active-games", 401),
        (PUBLIC, "/mini-api/admin/autopilot/runtime", 401),
    ):
        http(base + path, status, False)
    print("PASS: core health and six route boundaries", flush=True)


def asset_in(cid, path):
    raw = dock("cp", cid + ":" + path, "-")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as archive:
        members = archive.getmembers()
        require(len(members) == 1 and members[0].isfile(), "asset not a regular file")
        require(Path(members[0].name).name == Path(path).name, "asset name drift")
        return digest(archive.extractfile(members[0]).read())


def asset_hashes(cid):
    return {PREFIX + name: asset_in(cid, PREFIX + name) for name in stage.ASSETS}


def served(hashes):
    for path, expected in hashes.items():
        name = Path(path).name
        for base in (LOCAL, PUBLIC):
            url = base + "/mini/" + name + "?pr79_verify=" + str(time.time_ns())
            require(digest(http(url)) == expected, "served asset mismatch: " + name + " at " + base)
    print("PASS: five local and five public asset hashes", flush=True)


def sql_read(query):
    return dock("exec", "davarna-mysql", "sh", "-ec",
                'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot "$MYSQL_DATABASE" -N -B -e "$1"',
                "pr79-readonly", "START TRANSACTION READ ONLY;\n" + query + "\nCOMMIT;").decode().splitlines()


def settings():
    return sql_read("""
SELECT version_num FROM alembic_version;
SELECT level,enabled,draw_interval_seconds FROM game_autopilot_configs ORDER BY level;
SELECT k,v_json FROM app_settings WHERE k='game_autopilot_maintenance';
""")


def quiet():
    rows = sql_read("""
SELECT COUNT(*) FROM games g WHERE g.status='RUNNING' OR (
    g.status='LOBBY' AND (
        COALESCE(g.sold_amount,0)<>0 OR
        EXISTS (SELECT 1 FROM game_cards c WHERE c.game_id=g.id) OR
        g.scheduled_start_at <= UTC_TIMESTAMP() + INTERVAL 3 MINUTE
    )
);
SELECT COUNT(*) FROM game_auto_draws WHERE status='RUNNING';
""")
    require(rows == ["0", "0"], "running game, lobby with cards or imminent start")
    print("PASS: read-only quiet-game guard", flush=True)


def preflight(m, stage_sha):
    require(not JOURNAL.exists(), "cutover journal exists; do not redeploy")
    old, new = pair(m)
    require(old["Name"] == "/" + LIVE and new["Name"] == "/" + TEMP
            and backup(m) not in names(), "unexpected starting names")
    require(healthy(old) and old["State"]["StartedAt"] == m["old_started"]
            and old["HostConfig"]["RestartPolicy"] == m["restart"], "live PR78 runtime drift")
    restart_arg(m["restart"])
    require(new["Config"]["Labels"].get("com.docker.compose.project") == m["project"],
            "candidate Compose project drift")
    stage.assert_compatible(old, new, m["candidate_image_id"], m["service"])
    require(new["HostConfig"]["RestartPolicy"] == NO, "candidate restart policy drift")
    require(json.loads(dock("image", "inspect", m["candidate_image_tag"]))[0]["Id"]
            == m["candidate_image_id"], "candidate tag drift")
    protected(m)
    require(asset_hashes(new["Id"]) == m["asset_hashes"], "staged container asset drift")
    old_hashes = asset_hashes(old["Id"])
    routes()
    served(old_hashes)
    current_settings = settings()
    require(bool(current_settings) and current_settings[0] == "20261211_0016", "DB revision drift")
    quiet()
    protected(m)
    print("PASS: exact PR78/PR79 identities, runtime and assets", flush=True)
    return {"stage_sha": stage_sha, "old_hashes": old_hashes, "settings": current_settings,
            "aliases": {k: v.get("Aliases") or [] for k, v in old["NetworkSettings"]["Networks"].items()}}


def save(j, phase):
    record = dict(j, phase=phase)
    tmp = WORK / "cutover.pending"
    require(not tmp.is_symlink(), "unsafe journal temp path")
    with tmp.open("w", encoding="utf-8") as f:
        os.chmod(tmp, 0o600)
        json.dump(record, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, JOURNAL)
    fd = os.open(WORK, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    j["phase"] = phase
    print("PHASE=" + phase, flush=True)


def stop(cid, clean):
    dock("update", "--restart=no", cid)
    if ins(cid)["State"]["Running"]:
        dock("stop", "--time", "60", cid)
    state = ins(cid)["State"]
    require(not state["Running"] and not state.get("Restarting"), "Player did not stop")
    if clean:
        require(not state.get("OOMKilled") and state["ExitCode"] in (0, 143),
                "unclean Player shutdown")


def ready(cid, image, aliases):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        x = ins(cid)
        require(x["Id"] == cid and x["Name"] == "/" + LIVE and x["Image"] == image
                and x["State"]["Running"], "unexpected Player identity or exit")
        if healthy(x):
            networks = x["NetworkSettings"]["Networks"]
            require(set(networks) == set(aliases) and all(
                networks[k]["IPAddress"] and set(v) <= set(networks[k].get("Aliases") or [])
                for k, v in aliases.items()), "runtime network alias drift")
            return
        time.sleep(2)
    raise RuntimeError("Player health timeout")


def rollback(m, j):
    old, new = pair(m)
    save(j, "ROLLBACK")
    stop(new["Id"], False)
    if new["Name"] == "/" + LIVE:
        dock("rename", new["Id"], TEMP)
    if old["Name"] != "/" + LIVE:
        dock("rename", old["Id"], LIVE)
    if not ins(old["Id"])["State"]["Running"]:
        dock("start", old["Id"])
    ready(old["Id"], m["old_image_id"], j["aliases"])
    dock("update", "--restart=" + restart_arg(m["restart"]), old["Id"])
    require(ins(old["Id"])["HostConfig"]["RestartPolicy"] == m["restart"], "rollback restart policy drift")
    routes()
    served(j["old_hashes"])
    require(not ins(new["Id"])["State"]["Running"]
            and ins(new["Id"])["HostConfig"]["RestartPolicy"] == NO, "candidate still active")
    save(j, "ROLLED_BACK")
    # Restore availability even if an unrelated protected service has changed.
    protected(m)


def switch(m, j):
    old, new = pair(m)
    require(old["Name"] == "/" + LIVE and new["Name"] == "/" + TEMP, "cutover names drift")
    protected(m)
    quiet()
    require(settings() == j["settings"], "settings drift before switch")
    save(j, "SWITCHING")
    try:
        stop(old["Id"], True)
        dock("rename", old["Id"], backup(m))
        dock("rename", new["Id"], LIVE)
        dock("start", new["Id"])
        ready(new["Id"], m["candidate_image_id"], j["aliases"])
        routes()
        served(m["asset_hashes"])
        protected(m)
        require(settings() == j["settings"], "DB revision or Autopilot settings changed")
        retained = ins(old["Id"])
        require(retained["Name"] == "/" + backup(m) and not retained["State"]["Running"]
                and retained["HostConfig"]["RestartPolicy"] == NO, "rollback container drift")
        dock("update", "--restart=" + restart_arg(m["restart"]), new["Id"])
        active = ins(new["Id"])
        require(healthy(active) and active["HostConfig"]["RestartPolicy"] == m["restart"],
                "final Player health or policy drift")
        save(j, "DEPLOYED")
    except BaseException:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            rollback(m, j)
        except BaseException:
            if j.get("phase") != "ROLLED_BACK":
                save(j, "MANUAL_RECOVERY_REQUIRED")
        raise


def interrupted(*_):
    raise KeyboardInterrupt()


def self_test():
    from unittest.mock import patch, Mock, call
    from contextlib import ExitStack
    from copy import deepcopy
    g = sys.modules[__name__]
    old = {"Id": "old", "Name": "/" + LIVE}
    new = {"Id": "new", "Name": "/" + TEMP}
    m = {"old_container_id": "old", "old_image_id": "old-img",
         "candidate_image_id": "new-img", "restart": NO, "asset_hashes": {"a": "h"}}
    j = {"aliases": {}, "settings": ["s"], "old_hashes": {"a": "oldhash"}}
    retained = {"Name": "/" + backup(m), "State": {"Running": False},
                "HostConfig": {"RestartPolicy": NO}}
    active = {"State": {"Running": True, "Health": {"Status": "healthy"}},
              "HostConfig": {"RestartPolicy": NO}}
    for scenario in ("success", "identity", "startup", "health", "hash", "interrupt", "rollback_failure"):
        state = deepcopy(j)
        with ExitStack() as stack:
            mocks = {}
            for name in ("pair", "protected", "quiet", "settings", "save", "stop", "dock",
                         "ready", "routes", "served", "ins", "rollback"):
                mocks[name] = stack.enter_context(patch.object(g, name))
            stack.enter_context(patch.object(signal, "signal"))
            mocks["pair"].return_value = (old, new)
            mocks["settings"].return_value = ["s"]
            mocks["ins"].side_effect = [retained, active]
            mocks["save"].side_effect = lambda jj, phase: jj.update(phase=phase)
            if scenario == "identity":
                mocks["pair"].side_effect = RuntimeError("identity")
            if scenario in ("startup", "rollback_failure"):
                mocks["dock"].side_effect = [None, None, RuntimeError("start")]
            if scenario == "health":
                mocks["ready"].side_effect = RuntimeError("health")
            if scenario == "hash":
                mocks["served"].side_effect = RuntimeError("hash")
            if scenario == "interrupt":
                mocks["ready"].side_effect = KeyboardInterrupt()
            if scenario == "rollback_failure":
                mocks["rollback"].side_effect = RuntimeError("rollback")
            try:
                switch(m, state)
            except (RuntimeError, KeyboardInterrupt):
                require(scenario != "success", "unexpected self-test failure")
            else:
                require(scenario == "success", "expected self-test failure")
            if scenario == "success":
                require(state["phase"] == "DEPLOYED" and not mocks["rollback"].called,
                        "success phase incorrect")
                require(mocks["dock"].call_args_list == [
                    call("rename", "old", backup(m)), call("rename", "new", LIVE),
                    call("start", "new"), call("update", "--restart=no", "new")],
                    "switch command ordering changed")
            elif scenario == "identity":
                require(not mocks["stop"].called and not mocks["dock"].called
                        and not mocks["rollback"].called, "identity failure mutated state")
            else:
                require(mocks["rollback"].call_count == 1, "failed switch did not invoke rollback")
                if scenario == "rollback_failure":
                    require(state["phase"] == "MANUAL_RECOVERY_REQUIRED", "recovery phase missing")
        print("SELF_TEST_PASS=" + scenario)
    with ExitStack() as stack:
        mocks = {name: stack.enter_context(patch.object(g, name)) for name in
                 ("pair", "save", "stop", "dock", "ins", "ready", "routes", "served", "protected")}
        old_backup = dict(old, Name="/" + backup(m))
        new_live = dict(new, Name="/" + LIVE)
        mocks["pair"].return_value = (old_backup, new_live)
        mocks["ins"].side_effect = [
            {"State": {"Running": False}}, {"HostConfig": {"RestartPolicy": NO}},
            {"State": {"Running": False}, "HostConfig": {"RestartPolicy": NO}},
            {"State": {"Running": False}, "HostConfig": {"RestartPolicy": NO}}]
        rollback(m, deepcopy(j))
        require(mocks["dock"].call_args_list == [
            call("rename", "new", TEMP), call("rename", "old", LIVE),
            call("start", "old"), call("update", "--restart=no", "old")],
            "rollback command ordering changed")
        require(mocks["save"].call_args.args[1] == "ROLLED_BACK", "rollback phase missing")
    print("SELF_TEST_PASS=restore_old")
    print("SELF_TESTS_PASS=8 (mocked orchestration; not live Docker or financial tests)")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("self-test", "preflight", "deploy", "rollback"))
    args = parser.parse_args()
    if args.mode == "self-test":
        self_test()
        return
    os.umask(0o077)
    require(os.geteuid() == 0, "root only")
    if args.mode == "deploy":
        require(os.getenv("DAVARNA_PR79_CUTOVER_APPROVAL") == APPROVAL, "explicit deployment approval required")
    if args.mode == "rollback":
        require(os.getenv("DAVARNA_PR79_CUTOVER_APPROVAL") == ROLLBACK, "explicit rollback approval required")
    with open("/root/davarna-release.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGINT, interrupted)
        signal.signal(signal.SIGTERM, interrupted)
        m, stage_sha = load_stage()
        if args.mode == "rollback":
            j = json.loads(private(JOURNAL))
            require(j["stage_sha"] == stage_sha and j["phase"] in
                    ("DEPLOYED", "SWITCHING", "ROLLBACK", "MANUAL_RECOVERY_REQUIRED"),
                    "rollback journal state or identity mismatch")
            require(set(j["old_hashes"]) == set(m["asset_hashes"])
                    and all(re.fullmatch(r"[a-f0-9]{64}", h) for h in j["old_hashes"].values()),
                    "rollback hash manifest invalid")
            rollback(m, j)
        else:
            j = preflight(m, stage_sha)
            if args.mode == "preflight":
                print("PREFLIGHT=PASS\nPRODUCTION_CHANGED=false")
            else:
                switch(m, j)
                print("PR79_PLAYER_ONLY_DEPLOYED=true")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        # Never print unexpected exceptions; JSON/Docker diagnostics may contain secrets.
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        print("STOPPED: " + reason, file=sys.stderr)
        sys.exit(1)
