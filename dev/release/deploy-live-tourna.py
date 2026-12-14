#!/usr/bin/env python3
"""Stage and roll out the live Tourna overlay on the existing PR77 split images."""
import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import importlib.util
spec = importlib.util.spec_from_file_location("pr77_release", HERE / "deploy-pr77-controlled.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)

stage = release.stage
docker, require, inspect, sha = release.docker, release.require, release.inspect, release.sha
BASE = "fa10448f87c095a00767f6ad45cc8f7e39ff423e"
ROLES = ("core", "player")
SOURCES = {
    "core": ("app/routers/mini_router.py",),
    "player": tuple("app/static/mini/" + p for p in ("app.js", "app.en.js", "index.html", "en.html", "styles.css")),
}
PR77 = Path("/root/pr77-stage.SzlqXc/review-final/manifest.json")
PR77_JOURNAL = Path("/root/pr77-cutover-c8e4f525dc34-retry1/cutover.json")


def live_baseline(manifest):
    deployed = json.loads(release.private_file(PR77_JOURNAL).read_text())
    require(deployed["phase"] == "DEPLOYED" and deployed["manifest_sha"] == sha(PR77.read_bytes()),
            "PR77 release journal or manifest differs")
    result = {}
    for role, record in manifest["roles"].items():
        old = inspect(stage.ROLES[role][0])
        require(old["Image"] == record["image_id"] and old["Id"] == deployed["targets"][role]["new"]
                and old["State"]["Running"] and old["State"]["Health"]["Status"] == "healthy",
                f"{role}: exact PR77 live original unavailable")
        result[role] = old
    require(stage.cold_inventory() == manifest["cold_manifest_sha256"], "cold rollback drift")
    require(sha(Path(stage.qa.PLAYER_SOURCE).read_bytes()) == stage.PLAYER_ENTRY_SHA, "Player bind drift")
    require(release.sql("SELECT version_num FROM alembic_version") == [release.NEW_REV], "DB revision drift")
    return result


def build(role, ref, live, source_image, scratch):
    files, hashes = [], {}
    runtime_changes = {row[2:] for row in docker("diff", live["Id"]).decode().splitlines()}
    require(not runtime_changes.intersection("/app/" + name for name in SOURCES[role]),
            f"{role}: writable-layer source changes require review")
    for i, name in enumerate(SOURCES[role]):
        dest = "/app/" + name
        read = ("run", "--rm", "--pull=never", "--network=none", "--read-only", "--user", "0:0")
        original = docker(*read, "--entrypoint", "cat", live["Image"], dest)
        metadata = docker(*read, "--entrypoint", "stat", live["Image"], "-c", "%u:%g %a", dest).decode().split()
        owner, mode = metadata
        ancestor = stage.git_file(BASE, "backend/" + name)
        update = stage.git_file(ref, "backend/" + name)
        for label, content in (("live", original), ("ancestor", ancestor), ("feature", update)):
            (scratch / label).write_bytes(content)
        merged = subprocess.run(["git", "merge-file", "-p", "live", "ancestor", "feature"],
                                cwd=scratch, capture_output=True, timeout=30)
        require(merged.returncode == 0, f"{role}: deployed source overlaps edit to {name}")
        hashes[dest] = sha(merged.stdout)
        (scratch / str(i)).write_bytes(merged.stdout)
        files.append(f"COPY --chown={owner} --chmod=0{mode} {i} {dest}")
    require(stage.qa.inspect_image(source_image)["Id"] == live["Image"], "production tag changed")
    (scratch / "Dockerfile").write_text(f"FROM {source_image}\n" + "\n".join(files) + "\n")
    tag = f"dabarna-backend:live-tourna-{role}-{ref[:12]}"
    docker("build", "--pull=false", "--network=none", "-t", tag, str(scratch))
    before = stage.qa.inspect_image(live["Image"])
    candidate = stage.qa.inspect_image(tag)
    layers = before["RootFS"]["Layers"]
    require(candidate["RootFS"]["Layers"][:len(layers)] == layers, f"{role}: incorrect image ancestry")
    require({k: v for k, v in before["Config"].items() if k != "ArgsEscaped"} ==
            {k: v for k, v in candidate["Config"].items() if k != "ArgsEscaped"}, f"{role}: image runtime drift")
    return tag, candidate["Id"], hashes


def check_assets(hashes):
    for path, digest in hashes.items():
        name = path.removeprefix("/app/app/static/mini/")
        for base in ("http://127.0.0.1:18670", "https://davarna.peymoonnet.de"):
            public = base.startswith("https:")
            url = f"{base}/mini/{name}" + (f"?tourna={digest[:16]}" if public else "")
            require(sha(release.routes.curl_body(url, public)) == digest, f"served file mismatch: {name}")


def targets(work, ref, manifest, originals):
    records = {}
    for role in ROLES:
        record = manifest["roles"][role]
        old = originals[role]
        path = Path(record["compose"])
        preview = PR77.parent / f"{role}-never-started.json"
        files = [(path, record["compose_sha256"]), (preview, record["preview_sha256"])]
        require(all(sha(release.private_file(p).read_bytes()) == digest for p, digest in files),
                f"{role}: original Compose inputs changed")
        with tempfile.TemporaryDirectory(prefix=f"tourna-{role}-") as tmp:
            scratch = Path(tmp)
            tag, cid, hashes = build(role, ref, old, record["tag"], scratch)
            stage.stage(role, old["Image"], cid, hashes, old["Config"]["User"], scratch)
        name = old["Name"].lstrip("/")
        temp = f"{name}-tourna-{ref[:8]}"
        project = f"davarna-tourna-{role}-{ref[:8]}"
        config = json.loads(preview.read_text())
        production = stage.qa.compose(path, Path("/dev/null"), preview)
        endpoints = old["NetworkSettings"]["Networks"]
        networks = {key: {"aliases": endpoints[value["name"]].get("Aliases") or []}
                    for key, value in production.get("networks", {}).items()}
        config["services"][record["service"]].update(image=tag, container_name=temp, networks=networks)
        override = work / f"{role}-override.json"
        override.write_text(json.dumps(config))
        require(not docker("ps", "-aq", "--filter", "label=com.docker.compose.project=" + project).strip(),
                f"{role}: project already used")
        compose = stage.qa.compose(path, Path("/dev/null"), override)
        require(set(compose["services"]) == {record["service"]} and
                all(x.get("external") is True for x in compose.get("networks", {}).values()),
                f"{role}: Compose must only reference existing networks and this service")
        docker("compose", "--env-file", "/dev/null", "-p", project, "-f", str(path),
               "-f", str(override), "create", "--no-build", "--pull", "never", record["service"], sensitive=True)
        candidate = inspect(temp)
        release.contract.verify(role, old, candidate, {
            "original_id": old["Id"], "base_id": old["Image"], "image_id": cid, "service": record["service"],
        })
        records[role] = {
            "old": old["Id"], "new": candidate["Id"], "name": name, "temporary": temp, "old_image": old["Image"],
            "backup": f"{name}-rollback-tourna-{old['Id'][:12]}", "image": cid, "hashes": hashes,
            "restart": release.restart_policy(old), "aliases": {
                key: value.get("Aliases") or [] for key, value in old["NetworkSettings"]["Networks"].items()
            },
        }
        release.save({"ref": ref, "targets": records}, f"PREPARED_{role.upper()}")
    return records


def settings():
    return release.sql("""
        SELECT level,enabled,draw_interval_seconds FROM game_autopilot_configs ORDER BY level;
        SELECT k,v_json FROM app_settings WHERE k='game_autopilot_maintenance';
    """)


def require_quiet_games():
    rows = release.sql("""
        SELECT COUNT(*) FROM games g WHERE g.status='RUNNING' OR (
            g.status='LOBBY' AND (
                g.autopilot_ready_at IS NOT NULL OR g.scheduled_start_at <= UTC_TIMESTAMP() + INTERVAL 3 MINUTE
            )
        );
        SELECT COUNT(*) FROM game_auto_draws WHERE status='RUNNING';
    """)
    require(rows == ["0", "0"], "a running, ready or imminently scheduled game is present")


def guarded_assets(journal, manifest):
    original_ids = {t["old"] for t in journal["targets"].values()}
    protected = {cid: values for cid, values in release.other_containers().items() if cid not in original_ids}
    require(protected == journal["protected"], "protected containers changed")
    bot = inspect("davarna-bot")
    require((bot["Id"], bot["State"]["StartedAt"]) == tuple(journal["bot"]), "Bot runtime changed")
    require(stage.cold_inventory() == manifest["cold_manifest_sha256"], "rollback inventory changed")
    require(sha(Path(stage.qa.PLAYER_SOURCE).read_bytes()) == stage.PLAYER_ENTRY_SHA, "Player bind source changed")
    require(settings() == journal["settings"], "maintenance or current speeds changed")


def rollback(journal):
    release.save(journal, "ROLLBACK")
    for role in reversed(ROLES):
        t = journal["targets"][role]
        new = inspect(t["new"])
        require(new["Image"] == t["image"] and new["Name"] in ("/" + t["name"], "/" + t["temporary"]),
                f"{role}: cannot identify candidate")
        release.stop(t["new"], role, require_clean=False)
        if new["Name"] == "/" + t["name"]:
            docker("rename", t["new"], t["temporary"])
    for role in ROLES:
        t = journal["targets"][role]
        old = inspect(t["old"])
        require(old["Image"] == t["old_image"] and old["Name"] in ("/" + t["name"], "/" + t["backup"]),
                f"{role}: cannot identify prior version")
        if old["Name"] != "/" + t["name"]:
            docker("rename", t["old"], t["name"])
        if not old["State"]["Running"]:
            docker("start", t["old"])
        release.wait_ready(t["old"], role, t["name"], t["old_image"], t["aliases"])
        docker("update", "--restart=" + t["restart"], t["old"])
    release.routes.check_routes()
    release.save(journal, "ROLLED_BACK")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--mode", required=True, choices=["prepare", "deploy", "rollback"])
    parser.add_argument("--staged-ref", help="reuse a staged ancestor with identical application files")
    args = parser.parse_args()
    require(os.geteuid() == 0 and args.ref == stage.run("git", "rev-parse", "HEAD").decode().strip(),
            "run from the pinned root checkout")
    stage.run("git", "diff-index", "--quiet", "HEAD", "--")
    staging_ref = args.staged_ref or args.ref
    if args.staged_ref:
        require(args.mode != "prepare" and len(staging_ref) == 40 and staging_ref.isalnum(),
                "invalid prior staging ref")
        stage.run("git", "merge-base", "--is-ancestor", staging_ref, args.ref)
        stage.run("git", "diff", "--quiet", staging_ref, args.ref, "--", "backend/app")
    work = Path(f"/root/davarna-live-tourna-{staging_ref[:12]}")
    release.WORK = work
    os.umask(0o077)
    with open("/root/davarna-release.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        signal.signal(signal.SIGTERM, release.interrupted)
        manifest = json.loads(release.private_file(PR77).read_text())
        if args.mode == "rollback":
            journal = json.loads(release.private_file(work / "cutover.json").read_text())
            require(journal["phase"] == "DEPLOYED" and journal["ref"] == staging_ref, "no completed release to roll back")
            guarded_assets(journal, manifest)
            rollback(journal)
            return
        originals = live_baseline(manifest)
        observed_settings = settings()
        if args.mode == "prepare":
            work.mkdir(mode=0o700)
            records = targets(work, args.ref, manifest, originals)
            bot = originals["bot"]
            journal = {"ref": args.ref, "targets": records, "settings": observed_settings, "protected": release.other_containers(),
                       "bot": [bot["Id"], bot["State"]["StartedAt"]]}
            guarded_assets(journal, manifest)
            release.save(journal, "STAGED")
            return

        journal = json.loads(release.private_file(work / "cutover.json").read_text())
        require(journal["ref"] == staging_ref and journal["phase"] == "STAGED", "staging is not complete")
        guarded_assets(journal, manifest)
        for role, t in journal["targets"].items():
            old = originals[role]
            require(t["old"] == old["Id"] and inspect(t["new"])["Name"] == "/" + t["temporary"],
                    f"{role}: cutover identity changed")
            release.contract.verify(role, old, inspect(t["new"]), {
                "original_id": t["old"], "base_id": t["old_image"], "image_id": t["image"],
                "service": manifest["roles"][role]["service"],
            })
        release.routes.check_routes()
        require_quiet_games()
        try:
            release.save(journal, "SWITCHING")
            for role in ROLES:
                t = journal["targets"][role]
                release.stop(t["old"], role, require_clean=True)
                if role == "core":
                    require_quiet_games()
                docker("rename", t["old"], t["backup"])
                docker("rename", t["new"], t["name"])
                docker("start", t["new"])
                release.wait_ready(t["new"], role, t["name"], t["image"], t["aliases"])
            release.routes.check_routes()
            check_assets(journal["targets"]["player"]["hashes"])
            guarded_assets(journal, manifest)
            for t in journal["targets"].values():
                docker("update", "--restart=" + t["restart"], t["new"])
            release.save(journal, "DEPLOYED")
        except BaseException:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            signal.signal(signal.SIGINT, signal.SIG_IGN)
            rollback(journal)
            raise


if __name__ == "__main__":
    main()
