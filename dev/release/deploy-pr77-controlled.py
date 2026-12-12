#!/usr/bin/env python3
"""Cut over to the PR77 images already validated on NODE2."""
import argparse
import fcntl
import importlib.util
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STAGED_REF = "c8e4f525dc3472e0eb3ae89a87eec132caa15b9c"
MANIFEST = Path("/root/pr77-stage.SzlqXc/review-final/manifest.json")
WORK = Path("/root/pr77-cutover-c8e4f525dc34")
FIRST_WORK = WORK
OLD_REV, NEW_REV = "20261128_0015", "20261211_0016"
ORDER = ("core", "player", "bot")
GRACE = {"core": 120, "player": 60, "bot": 60}
MYSQL = "davarna-mysql"
NETWORK = "davarna_default"
MIGRATOR = "davarna-pr77-ddl-c8e4f525dc34"


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


contract = load("pr77_contract", "verify-pr77-cutover.py")
stage = contract.stage
routes = load("pr77_routes", "deploy-pr72-controlled-20261209.py")
docker, require, inspect, sha = stage.docker, stage.require, stage.inspect, stage.sha

GUARD = """
START TRANSACTION READ ONLY;
SELECT (SELECT COUNT(*) FROM games WHERE status IN ('LOBBY','RUNNING')),
       (SELECT COUNT(*) FROM game_auto_draws WHERE status='RUNNING'),
       (SELECT COUNT(*) FROM deposit_requests WHERE status IS NULL OR status NOT IN ('AWAITING_RECEIPT','APPROVED','REJECTED')),
       (SELECT COUNT(*) FROM withdraw_requests WHERE status IS NULL OR status NOT IN ('PAID','REJECTED')),
       (SELECT COUNT(*) FROM crypto_deposit_requests WHERE status IS NULL OR status NOT IN ('EXPIRED','CANCELLED')),
       (SELECT COUNT(*) FROM game_autopilot_configs),
       (SELECT COUNT(*) FROM app_settings WHERE k='game_autopilot_maintenance'
           AND JSON_UNQUOTE(JSON_EXTRACT(v_json,'$.paused'))='true');
SELECT level, enabled, draw_interval_seconds FROM game_autopilot_configs ORDER BY level;
COMMIT;
"""

DDL = r"""
import importlib.util
import json
import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

mode, database, uuid = sys.argv[1:]
journal = Path("/pr77-journal/ddl.json")
os.environ["DATABASE_URL"] = Path("/pr77-db-url").read_text().strip()
os.environ["DAVARNA_PR77_DDL_JOURNAL"] = str(journal)
spec = importlib.util.spec_from_file_location(
    "pr77_ddl", "/app/alembic/versions/20261211_0016_draw_intervals.py")
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)
engine = create_engine(os.environ["DATABASE_URL"], hide_parameters=True, connect_args={"connect_timeout": 10})
with engine.begin() as conn:
    if conn.dialect.name != "mysql" or tuple(conn.execute(text("SELECT DATABASE(), @@server_uuid")).one()) != (database, uuid):
        raise RuntimeError("DB identity mismatch")
    if mode == "preflight":
        before = migration._snapshot(conn)
        if before["versions"] != [migration.down_revision] or before["precision"] != 0:
            raise RuntimeError("unexpected pre-migration schema")
        migration._creation_preflight(conn, before["triggers"])
        for name in migration.TARGETS:
            migration._ddl(before["triggers"][name], before["triggers"])
    elif mode in ("original", "restore"):
        migration.recover(conn, json.loads(journal.read_text()), verify_only=mode == "original")
    elif mode == "verify":
        migration.verify_upgrade(conn, json.loads(journal.read_text()))
engine.dispose()
if mode in ("preflight", "upgrade"):
    from app.core.config import DATABASE_URL
    if DATABASE_URL != os.environ["DATABASE_URL"] or DATABASE_URL != Path("/pr77-db-url").read_text().strip():
        raise RuntimeError("application configuration overrode the approved DBA connection")
    config = Config("/app/alembic.ini")
    if mode == "preflight":
        command.current(config)
    else:
        command.upgrade(config, migration.revision)
"""


def private_file(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o077, f"not a private root-owned file: {path.name}")
    return path


def sql(statement):
    return docker("exec", MYSQL, "sh", "-ec",
                  'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot "$MYSQL_DATABASE" -N -B -e "$1"',
                  "pr77-readonly", statement, sensitive=True).decode().splitlines()


def guard():
    head, *lanes = sql(GUARD)
    require(head.split() == ["0", "0", "0", "0", "0", "3", "1"],
            "maintenance, idle state or pending transactions changed")
    by_level = {}
    for row in lanes:
        level, enabled, interval = row.split("\t")
        require(enabled == "0" and interval in {"2", "3", "4", "5", "8", "10", "15"},
                "enabled lane or interval incompatible with application rollback")
        by_level[level] = interval
    require(set(by_level) == {"LOW", "MEDIUM", "HIGH"}, "unexpected lane inventory")
    return by_level


def protected_rows():
    tables = ("users", "wallets", "wallet_txs", "roles", "user_roles", "app_settings",
              "game_autopilot_configs", "deposit_requests")
    rows = sql("CHECKSUM TABLE " + ", ".join(tables) + " EXTENDED")
    require(len(rows) == len(tables) and all(row.split("\t")[-1].isdigit() for row in rows),
            "protected table checksums unavailable")
    return rows


def other_containers():
    ids = docker("ps", "-aq", "--no-trunc").decode().split()
    snapshots = json.loads(docker("inspect", *ids))
    protected = set(routes.OTHERS) - {"davarna-bot"}
    require(protected <= {x["Name"].lstrip("/") for x in snapshots}, "protected service missing")
    return {x["Id"]: [x["Name"], x["Image"], x["State"]["Running"], x["State"]["StartedAt"],
                       x["HostConfig"]["RestartPolicy"]]
            for x in snapshots if x["Name"].lstrip("/") in protected or "rollback" in x["Name"]
            and "-rollback-pr77-" not in x["Name"]}


def save(journal, phase):
    journal["phase"] = phase
    pending = WORK / "cutover.pending"
    with pending.open("w", encoding="utf-8") as file:
        json.dump(journal, file, indent=2)
        file.flush()
        os.fsync(file.fileno())
    os.replace(pending, WORK / "cutover.json")
    fd = os.open(WORK, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print(f"PHASE={phase}", flush=True)


def checked_manifest():
    require(MANIFEST.parent.stat().st_uid == 0 and not MANIFEST.parent.stat().st_mode & 0o077,
            "staging manifest directory must be private")
    manifest = json.loads(private_file(MANIFEST).read_text())
    require(manifest["ref"] == STAGED_REF and set(manifest["roles"]) == set(ORDER),
            "manifest is not the approved staged release")
    require(stage.cold_inventory() == manifest["cold_manifest_sha256"], "reconstructed rollbacks changed")
    require(sha(Path(stage.qa.PLAYER_SOURCE).read_bytes()) == stage.PLAYER_ENTRY_SHA, "Player bind source changed")
    for role, record in manifest["roles"].items():
        require(record["base_id"] == stage.ROLES[role][2], f"{role}: wrong release base")
        require(re.fullmatch(r"sha256:[a-f0-9]{64}", record["image_id"]) and
                record["image_id"] != record["base_id"], f"{role}: invalid candidate ID")
        for path, digest in (
            (Path(record["compose"]), record["compose_sha256"]),
            (MANIFEST.parent / f"{role}-image.json", record["override_sha256"]),
            (MANIFEST.parent / f"{role}-never-started.json", record["preview_sha256"]),
            (MANIFEST.parent / f"{role}-original.json", record["snapshot_sha256"]),
        ):
            require(sha(private_file(path).read_bytes()) == digest, f"{role}: staged artifact changed")
    return manifest


def assert_unchanged(journal, manifest):
    require(journal["manifest_sha"] == sha(MANIFEST.read_bytes()), "approved manifest changed")
    require(other_containers() == journal["others"], "existing rollback or protected runtime changed")
    require(stage.cold_inventory() == manifest["cold_manifest_sha256"], "reconstructed rollbacks changed")
    require(sha(Path(stage.qa.PLAYER_SOURCE).read_bytes()) == stage.PLAYER_ENTRY_SHA, "Player bind source changed")


def original(role, record, *, allow_restart=False):
    current = inspect(stage.ROLES[role][0])
    saved = json.loads((MANIFEST.parent / f"{role}-original.json").read_text())
    require(current["Id"] == record["original_id"] and current["Image"] == record["base_id"],
            f"{role}: current original differs from manifest")
    for key in ("Id", "Image", "Config", "HostConfig", "Mounts"):
        require(current[key] == saved[key], f"{role}: live runtime drift")
    require(current["State"]["Running"] and (allow_restart or current["State"]["StartedAt"] == saved["State"]["StartedAt"]),
            f"{role}: original restarted or stopped")
    return current


def migration(mode, journal, db_url):
    image = journal["targets"]["core"]["image"]
    database, uuid = journal["database"]
    flags = ["--mount", f"type=bind,source={db_url},target=/pr77-db-url,readonly"]
    journal_mount = f"type=bind,source={WORK / 'ddl'},target=/pr77-journal"
    flags += ["--mount", journal_mount if mode == "upgrade" else journal_mount + ",readonly"]
    docker("run", "--rm", "--name", MIGRATOR, "--pull=never", "--network", NETWORK, "--user", "0:0", "--read-only",
           "--cap-drop=ALL", "--security-opt=no-new-privileges", "-e", "PYTHONDONTWRITEBYTECODE=1",
           "-e", "REDIS_URL=redis://127.0.0.1:1/0",
           *stage.qa.LIMITS, *flags, "--workdir", "/app", "--entrypoint", "python",
           image, "-c", DDL, mode, database, uuid, sensitive=True, timeout=600)


def restart_policy(snapshot):
    policy = snapshot["HostConfig"]["RestartPolicy"]
    name = policy["Name"] or "no"
    count = policy["MaximumRetryCount"]
    require(name in {"no", "always", "unless-stopped", "on-failure"} and
            (name == "on-failure" or count == 0), "unrecognized restart policy")
    return f"{name}:{count}" if count else name


def candidate_prepare(role, target, record, old):
    require(stage.qa.inspect_image(record["tag"])["Id"] == target["image"], f"{role}: candidate tag drift")
    require(not docker("ps", "-aq", "--filter", "label=com.docker.compose.project=" + target["project"]).strip(),
            f"{role}: candidate project already in use")
    resolved = stage.qa.compose(Path(record["compose"]), Path("/dev/null"),
                                MANIFEST.parent / f"{role}-image.json",
                                MANIFEST.parent / f"{role}-never-started.json")
    require(set(resolved["services"]) == {record["service"]} and
            not resolved["services"][record["service"]].get("depends_on") and
            all(n.get("external") is True for n in resolved.get("networks", {}).values()),
            f"{role}: staged Compose must affect only this service and use existing networks")
    docker("compose", "--env-file", "/dev/null", "-p", target["project"],
           "-f", record["compose"], "-f", str(MANIFEST.parent / f"{role}-image.json"),
           "-f", str(MANIFEST.parent / f"{role}-never-started.json"),
           "create", "--no-build", "--pull", "never", record["service"], sensitive=True)
    created = inspect(target["temporary"])
    require(created["Config"]["Labels"].get("com.docker.compose.project") == target["project"],
            f"{role}: unexpected candidate project")
    contract.verify(role, old, created, record)
    target["new"] = created["Id"]


def stop(cid, role, *, require_clean):
    docker("update", "--restart=no", cid)
    if inspect(cid)["State"]["Running"]:
        docker("stop", "--time", str(GRACE[role]), cid, timeout=GRACE[role] + 25)
    state = inspect(cid)["State"]
    require(not state["Running"] and not state["Restarting"], f"{role}: container still active")
    if require_clean:
        require(not state["OOMKilled"] and state["ExitCode"] in (0, 143),
                f"{role}: unclean termination")


def wait_ready(cid, role, expected_name, expected_image, aliases):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        live = inspect(cid)
        state = live["State"]
        require(live["Name"] == "/" + expected_name and live["Image"] == expected_image and state["Running"],
                f"{role}: unexpected image, name or process exit")
        health = state.get("Health", {}).get("Status")
        if health == "healthy" or (health is None and role != "bot"):
            endpoints = live["NetworkSettings"]["Networks"]
            require(set(aliases) == set(endpoints) and all(
                endpoints[name]["IPAddress"] and set(values) <= set(endpoints[name].get("Aliases") or [])
                for name, values in aliases.items()), f"{role}: runtime aliases changed")
            if role == "core":
                try:
                    healthy = json.loads(routes.curl_body("http://127.0.0.1:18080/health/db")).get("ok") is True
                except (RuntimeError, ValueError):
                    healthy = False
                if healthy:
                    return
            else:
                return
        time.sleep(2)
    raise RuntimeError(f"{role}: readiness timeout")


def app_checks(manifest, *, candidate):
    routes.check_routes()
    if candidate:
        for path, digest in manifest["roles"]["player"]["hashes"].items():
            prefix = "/app/app/static/mini/"
            if not path.startswith(prefix):
                continue
            served = routes.curl_body("http://127.0.0.1:18670/mini/" + path.removeprefix(prefix))
            require(sha(served) == digest, f"Player asset checksum mismatch: {Path(path).name}")


def rollback(journal, manifest, db_url):
    save(journal, "ROLLBACK_STOPPING_CANDIDATES")
    for role in reversed(ORDER):
        target = journal["targets"][role]
        old = inspect(target["old"])
        require(old["Image"] == manifest["roles"][role]["base_id"] and
                old["Name"] in ("/" + target["name"], "/" + target["backup"]), f"{role}: original identity changed")
        if target["new"]:
            candidate = inspect(target["new"])
            require(candidate["Image"] == target["image"] and
                    candidate["Name"] in ("/" + target["name"], "/" + target["temporary"]),
                    f"{role}: candidate identity changed")
            stop(target["new"], role, require_clean=False)
            if candidate["Name"] != "/" + target["temporary"]:
                docker("rename", target["new"], target["temporary"])
    assert_unchanged(journal, manifest)
    if journal["ddl"] != "not_started":
        require(not docker("ps", "-aq", "--filter", f"name=^/{MIGRATOR}$").strip(),
                "migration helper still exists; keep writers stopped")
        require(not any(inspect(t["old"])["State"]["Running"] for t in journal["targets"].values()),
                "original writers unexpectedly running")
        require(guard() == journal["speeds"], "maintenance or draw speeds differ from baseline")
        revision = sql("SELECT version_num FROM alembic_version")
        if revision == [NEW_REV]:
            migration("verify", journal, db_url)
        else:
            require(revision == [OLD_REV], "unknown schema revision; keep writers stopped")
            private_file(WORK / "ddl/ddl.json")
            migration("restore", journal, db_url)
            migration("original", journal, db_url)
        if not journal["application_started"]:
            require(protected_rows() == journal["protected_rows"], "protected data changed during migration")
    else:
        require(sql("SELECT version_num FROM alembic_version") == [OLD_REV], "schema changed before migration")
    for role in ORDER:
        target = journal["targets"][role]
        old = inspect(target["old"])
        if old["Name"] != "/" + target["name"]:
            docker("rename", target["old"], target["name"])
        if not old["State"]["Running"]:
            docker("start", target["old"])
        wait_ready(target["old"], role, target["name"], manifest["roles"][role]["base_id"], target["aliases"])
        docker("update", "--restart=" + target["restart"], target["old"])
    app_checks(manifest, candidate=False)
    assert_unchanged(journal, manifest)
    save(journal, "ROLLED_BACK")


def deploy(manifest, db_url, *, retry=False):
    require(not WORK.exists(), "cutover directory already exists; inspect the saved journal before continuing")
    originals = {role: original(role, manifest["roles"][role], allow_restart=retry) for role in ORDER}
    mysql = inspect(MYSQL)
    core_endpoint = originals["core"]["NetworkSettings"]["Networks"][NETWORK]
    require(mysql["State"]["Running"] and
            mysql["NetworkSettings"]["Networks"][NETWORK]["NetworkID"] == core_endpoint["NetworkID"],
            "Core and MySQL are no longer on the reviewed network")
    require(sql("SELECT version_num FROM alembic_version") == [OLD_REV], "unexpected starting Alembic revision")
    database = sql("SELECT DATABASE(),@@server_uuid")
    require(len(database) == 1 and len(database[0].split("\t")) == 2, "cannot identify production database")
    journal = {"manifest_sha": sha(MANIFEST.read_bytes()), "database": database[0].split("\t"),
               "speeds": guard(), "others": other_containers(), "targets": {},
               "ddl": "not_started", "application_started": False}
    for role in ORDER:
        record, old = manifest["roles"][role], originals[role]
        name = old["Name"].lstrip("/")
        preview = json.loads((MANIFEST.parent / f"{role}-never-started.json").read_text())
        temp = preview["services"][record["service"]]["container_name"]
        require(temp == name + "-pr77-candidate", f"{role}: unexpected preview container name")
        require(stage.qa.inspect_image(record["image_id"])["Id"] == record["image_id"], f"{role}: image missing")
        journal["targets"][role] = {
            "old": old["Id"], "new": None, "image": record["image_id"], "name": name, "temporary": temp,
            "backup": f"{name}-rollback-pr77-{old['Id'][:12]}", "project": f"davarna-pr77-{role}" + ("-retry1" if retry else ""),
            "restart": restart_policy(old), "aliases": {
                key: endpoint.get("Aliases") or [] for key, endpoint in old["NetworkSettings"]["Networks"].items()
            },
        }
    taken = set(docker("ps", "-a", "--format", "{{.Names}}").decode().split())
    require(MIGRATOR not in taken and not taken.intersection(
        t[k] for t in journal["targets"].values() for k in ("backup", "temporary")),
            "a reserved name is already in use")
    app_checks(manifest, candidate=False)
    WORK.mkdir(mode=0o700)
    (WORK / "ddl").mkdir(mode=0o700)
    save(journal, "PREFLIGHT")
    migration("preflight", journal, db_url)
    for role in ORDER:
        candidate_prepare(role, journal["targets"][role], manifest["roles"][role], originals[role])
        save(journal, f"PREPARED_{role.upper()}")
    checked_manifest()
    assert_unchanged(journal, manifest)
    for role in ORDER:
        original(role, manifest["roles"][role], allow_restart=retry)
    require(guard() == journal["speeds"], "maintenance or speeds changed before shutdown")
    try:
        save(journal, "QUIESCING_WRITERS")
        for role in reversed(ORDER):
            stop(journal["targets"][role]["old"], role, require_clean=True)
        require(guard() == journal["speeds"], "maintenance or speeds changed after shutdown")
        journal["protected_rows"] = protected_rows()
        journal["ddl"] = "in_progress"
        save(journal, "MIGRATING")
        try:
            migration("upgrade", journal, db_url)
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            save(journal, "MIGRATION_PROCESS_UNCERTAIN")
            raise
        migration("verify", journal, db_url)
        journal["ddl"] = "verified"
        require(protected_rows() == journal["protected_rows"] and guard() == journal["speeds"],
                "protected records or settings changed during migration")
        save(journal, "SCHEMA_VERIFIED")
        for role in ORDER:
            target = journal["targets"][role]
            require(not inspect(target["old"])["State"]["Running"], f"{role}: original restarted")
            docker("rename", target["old"], target["backup"])
            docker("rename", target["new"], target["name"])
        journal["application_started"] = True
        save(journal, "STARTING_CANDIDATES")
        for role in ORDER:
            target = journal["targets"][role]
            docker("start", target["new"])
            wait_ready(target["new"], role, target["name"], target["image"], target["aliases"])
            if role == "player":
                app_checks(manifest, candidate=True)
            save(journal, f"READY_{role.upper()}")
        require(guard() == journal["speeds"], "maintenance or speeds changed after startup")
        assert_unchanged(journal, manifest)
        for role in ORDER:
            target = journal["targets"][role]
            retained = inspect(target["old"])
            require(retained["Name"] == "/" + target["backup"] and not retained["State"]["Running"]
                    and restart_policy(retained) == "no", f"{role}: original rollback container changed")
            docker("update", "--restart=" + target["restart"], target["new"])
            active = inspect(target["new"])
            require(active["State"]["Running"] and restart_policy(active) == target["restart"],
                    f"{role}: final health or restart policy changed")
        save(journal, "DEPLOYED")
    except BaseException:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if journal["phase"] != "MIGRATION_PROCESS_UNCERTAIN":
            try:
                rollback(journal, manifest, db_url)
            except Exception:
                save(journal, "MANUAL_RECOVERY_REQUIRED")
        raise


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    global WORK
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="exact reviewed cutover script commit")
    parser.add_argument("--db-url-file", type=Path, required=True, help="private root-owned DBA URL file")
    parser.add_argument("--approve-production-cutover", action="store_true")
    parser.add_argument("--rollback-app", action="store_true", help="restore originals after successful deployment")
    parser.add_argument("--retry-after-pre-ddl-rollback", action="store_true")
    args = parser.parse_args()
    require(os.geteuid() == 0 and args.approve_production_cutover, "root and explicit production approval are required")
    require(re.fullmatch(r"[a-f0-9]{40}", args.ref) and
            stage.run("git", "rev-parse", "HEAD").decode().strip() == args.ref, "checkout is not at the pinned cutover ref")
    stage.run("git", "diff-index", "--quiet", "HEAD", "--")
    stage.run("git", "merge-base", "--is-ancestor", STAGED_REF, args.ref)
    private_file(args.db_url_file)
    os.umask(0o077)
    with open("/root/davarna-release.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGINT, interrupted)
        signal.signal(signal.SIGTERM, interrupted)
        manifest = checked_manifest()
        if args.retry_after_pre_ddl_rollback:
            prior = json.loads(private_file(FIRST_WORK / "cutover.json").read_text())
            require(prior["phase"] == "ROLLED_BACK" and prior["ddl"] == "not_started"
                    and prior["manifest_sha"] == sha(MANIFEST.read_bytes())
                    and all(prior["targets"][role]["old"] == manifest["roles"][role]["original_id"] for role in ORDER)
                    and not (FIRST_WORK / "ddl/ddl.json").exists(), "first attempt is not a verified pre-DDL rollback")
            WORK = FIRST_WORK.with_name(FIRST_WORK.name + "-retry1")
        if args.rollback_app:
            journal = json.loads(private_file(WORK / "cutover.json").read_text())
            require(journal["phase"] == "DEPLOYED", "journal requires explicit incident review")
            assert_unchanged(journal, manifest)
            require(guard() == journal["speeds"], "maintenance or speeds changed; review rollback compatibility")
            rollback(journal, manifest, args.db_url_file.absolute())
        else:
            deploy(manifest, args.db_url_file.absolute(), retry=args.retry_after_pre_ddl_rollback)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        # Docker/SQL diagnostics may contain credentials. The last durable phase is the recovery boundary.
        reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
        raise SystemExit(f"PR77 cutover stopped ({reason}). If created, inspect {WORK / 'cutover.json'}") from None
