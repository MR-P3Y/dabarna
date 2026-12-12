#!/usr/bin/env python3
"""Build and stage the exact three PR77 overlays. No production cutover actions."""
import argparse
import hashlib
import importlib.util
import json
import os
import subprocess
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
BASE = "c5c35ec257609450907a3dea290f30d815d8e0d5"
FEATURE = "a2aea1b59823589574deee91d9f0f34edbedd547"
spec = importlib.util.spec_from_file_location("pr75", Path(__file__).with_name("validate-pr75-auth-release.py"))
qa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qa)
docker, run, require = qa.docker, qa.run, qa.require

ROLES = {
    "core": ("davarna-backend", "dabarna-backend:pr75-auth-core-99e817210fa0",
             "sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889"),
    "player": ("davarna-player-ui-pr70", "dabarna-backend:pr76-dashboard-3a64a9ca6e84",
               "sha256:306bb6c2d364f4074b59444e6576febb7c115741a96301fb40a0f326f9c6f7cb"),
    "bot": ("davarna-bot", "dabarna-bot:hotfix-include-counts-20261208",
            "sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a"),
}
PLAYER_ENTRY_SHA = "a44e135f6e2fed49647be1172d8960bb4da0a5004c3134c8f5ce42f979415af4"
MIGRATION = "backend/alembic/versions/20261211_0016_draw_intervals.py"
STATIC = "backend/app/static/mini/"
COLD = Path("/root/davarna-reconstructed-rollbacks-20261210/manifest.json")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inspect(cid):
    return json.loads(docker("container", "inspect", cid))[0]


def git_file(ref, name):
    return run("git", "show", f"{ref}:{name}").replace(b"\r\n", b"\n")


def runtime_sources(role, ref):
    paths = run("git", "diff", "--name-only", BASE, ref, "--", "backend/app", "davarna-bot/bot").decode().splitlines()
    if role == "bot":
        return [p for p in paths if p.startswith("davarna-bot/bot/")]
    if role == "player":
        # locales/en.json is the input to build-mini-locales.mjs, not a
        # shipped runtime asset. app.en.js imports the generated locale-en.mjs.
        # Keep the source dictionary in Git, preserve the production packaging,
        # and continue to require every deployed runtime file for the overlay.
        source_dictionary = STATIC + "locales/en.json"
        if source_dictionary in paths:
            print("player: source-only locale dictionary excluded; generated locale module included", flush=True)
            require(STATIC + "locale-en.mjs" in paths, "generated locale module missing from overlay")
        return [p for p in paths if p.startswith("backend/app/") and
                not p.endswith("/game_auto_draw_worker.py") and p != source_dictionary]
    return [p for p in paths if p.startswith("backend/app/") and not p.startswith(STATIC)] + [MIGRATION]


def image_path(source):
    return "/app/" + source.split("/", 1)[1]


def merge(ref, source, deployed, work, *, role=None):
    deployed = deployed.replace(b"\r\n", b"\n")
    ancestor = git_file(BASE, source)
    updated = git_file(ref, source)
    # Player has the reviewed pre-maintenance, pre-card-threshold service.
    # Preserve that split-runtime baseline; apply only the exact PR77 delta.
    if role == "player" and source == "backend/app/services/game_autopilot_config_service.py":
        legacy = git_file("d8b38ba65142cb0ffe5b09eb93a580bed3081791", source)
        if deployed == legacy:
            edits = (
                ("from app.services.game_auto_draw_service import AUTO_DRAW_INTERVALS, FULL_CARD_DRAW_INTERVALS\n", "from app.services.game_auto_draw_service import AUTO_DRAW_INTERVALS\n"),
                ("            \"draw_interval_seconds\": int(row.draw_interval_seconds),\n", "            \"draw_interval_seconds\": int(row.draw_interval_seconds),\n            \"allowed_draw_intervals\": list(AUTO_DRAW_INTERVALS),\n"),
                ("        if \"draw_interval_seconds\" in values and values[\"draw_interval_seconds\"] is not None:\n            draw_interval = _positive_int(\n                values[\"draw_interval_seconds\"],\n                \"draw_interval_seconds\",\n                minimum=2,\n                maximum=15,\n            )\n            allowed = FULL_CARD_DRAW_INTERVALS if row.game_rule == 'FULL_CARD' else AUTO_DRAW_INTERVALS\n            if draw_interval not in allowed:\n                raise HTTPException(\n                    status_code=400,\n                    detail=\"فاصله ۲، ۳ و ۴ ثانیه فقط برای بازی پرکردنی مجاز است.\",\n                )\n            row.draw_interval_seconds = draw_interval\n", "        if \"draw_interval_seconds\" in values and values[\"draw_interval_seconds\"] is not None:\n            draw_interval = _positive_int(\n                values[\"draw_interval_seconds\"],\n                \"draw_interval_seconds\",\n                minimum=1,\n                maximum=15,\n            )\n            if draw_interval not in AUTO_DRAW_INTERVALS:\n                raise HTTPException(\n                    status_code=400,\n                    detail=\"فاصله اعلام اعداد نامعتبر است.\",\n                )\n            row.draw_interval_seconds = draw_interval\n"),
            )
            def apply_draw_delta(data):
                for old, new in edits:
                    old, new = old.encode("utf-8"), new.encode("utf-8")
                    require(data.count(old) == 1, "reviewed Player interval hunk changed")
                    data = data.replace(old, new, 1)
                return data
            require(apply_draw_delta(ancestor) == updated, "PR77 service delta changed since review")
            print("player: exact historical config baseline verified; applied only PR77 interval delta", flush=True)
            return apply_draw_delta(deployed)
    for name, value in (("live", deployed), ("ancestor", ancestor), ("updated", updated)):
        (work / name).write_bytes(value)
    result = subprocess.run(["git", "merge-file", "-p", str(work / "live"),
                             str(work / "ancestor"), str(work / "updated")], capture_output=True, timeout=30)
    require(result.returncode == 0, f"production-specific overlap needs review: {source}")
    return result.stdout


def build(role, ref, original, scratch):
    _, tag, _ = ROLES[role]
    paths = runtime_sources(role, ref)
    require(paths, f"{role}: empty overlay")
    export = scratch / "extract"
    export.mkdir()
    existing = [source for source in paths if source != MIGRATION]
    copies = "\n".join(f"COPY --from=base {image_path(source)} /{i}" for i, source in enumerate(existing))
    (export / "Dockerfile").write_text(f"FROM {tag} AS base\nFROM scratch\n{copies}\n")
    bundle = scratch / "base.tar"
    docker("build", "--pull=false", "--network=none", "--output", f"type=tar,dest={bundle}", str(export))
    overlay = scratch / "overlay"
    overlay.mkdir()
    hashes = {}
    files = []
    with tarfile.open(bundle) as archive:
        members = {member.name.removeprefix("./"): member for member in archive.getmembers()}
        for i, source in enumerate(paths):
            if source == MIGRATION:
                payload, owner, mode = git_file(ref, source), "0:0", "0644"
            else:
                member = members[str(i)]
                require(member.isfile() and not member.mode & 0o7000, f"unreviewed base file mode: {source}")
                payload = merge(ref, source, archive.extractfile(member).read(), scratch, role=role)
                owner, mode = f"{member.uid}:{member.gid}", f"{member.mode:04o}"
            (overlay / str(i)).write_bytes(payload)
            target = image_path(source)
            hashes[target] = sha(payload)
            files.append(f"COPY --chown={owner} --chmod={mode} {i} {target}")
    (overlay / "Dockerfile").write_text(f"FROM {tag}\n" + "\n".join(files) + "\n")
    candidate = f"dabarna-{ 'bot' if role == 'bot' else 'backend' }:pr77-{role}-{ref[:12]}"
    docker("build", "--pull=false", "--network=none", "-t", candidate, str(overlay))
    result = qa.inspect_image(candidate)
    layers = original["RootFS"]["Layers"]
    require(result["RootFS"]["Layers"][:len(layers)] == layers, f"{role}: image lineage mismatch")
    require({k: v for k, v in original["Config"].items() if k != "ArgsEscaped"} ==
            {k: v for k, v in result["Config"].items() if k != "ArgsEscaped"}, f"{role}: image config drift")
    return candidate, result["Id"], hashes


def environment(values):
    return dict(item.split("=", 1) for item in values)


def mounts(container):
    return sorted((entry["Type"], entry["Source"], entry["Destination"], not entry["RW"],
                   entry.get("Propagation") or "rprivate") for entry in container["Mounts"])


def compose_review(role, live, image, path, empty, output, candidate, hashes):
    before = qa.compose(path, empty)
    require(len(before["services"]) == 1, f"{role}: expected single-service Compose")
    name, base, _ = ROLES[role]
    service, settings = next(iter(before["services"].items()))
    require(settings.get("image") in (base, "docker.io/library/" + base) and "build" not in settings and
            settings.get("container_name") == name, f"{role}: reviewed Compose identity mismatch")
    cfg = live["Config"]
    command = [live["Path"], *live["Args"]]
    require(qa.effective_command(settings, image["Config"]) == command, f"{role}: command drift")
    require(str(settings.get("user") or image["Config"].get("User") or "") == (cfg.get("User") or ""),
            f"{role}: runtime user drift")
    env = environment(image["Config"].get("Env") or [])
    env.update(settings.get("environment") or {})
    require(env == environment(cfg["Env"]), f"{role}: runtime environment drift")
    expected = []
    for v in settings.get("volumes", []):
        require(v["type"] == "bind", f"{role}: unexpected mount type")
        expected.append((v["type"], v["source"], v["target"], v.get("read_only", False),
                         v.get("bind", {}).get("propagation") or "rprivate"))
        require(all(not PurePosixPath(target).is_relative_to(v["target"]) for target in hashes),
                f"{role}: production mount shadows overlay")
    require(sorted(expected) == mounts(live), f"{role}: mount drift")
    if role == "player":
        require(any(kind == "bind" and source == qa.PLAYER_SOURCE and target == "/app/player_entry.py" and readonly
                    for kind, source, target, readonly, _ in expected), "Player entrypoint bind drift")
    if role in qa.ROLES:
        require(command == qa.ROLES[role][2], f"{role}: reviewed app command changed")
    override = output / f"{role}-image.json"
    override.write_text(json.dumps({"services": {service: {"image": candidate}}}, indent=2))
    resolved = qa.compose(path, empty, override)
    replace = resolved["services"][service]
    require(replace.get("image") in (candidate, "docker.io/library/" + candidate), "image override ignored")
    replace["image"] = settings["image"]
    require(resolved == before, f"{role}: Compose override changed more than image")
    require(all(network.get("external") is True for network in before.get("networks", {}).values()),
            f"{role}: reviewed Compose networks must reference existing external networks")
    networks = {key: {"aliases": endpoint.get("Aliases") or []}
                for key, network in before.get("networks", {}).items()
                for actual, endpoint in live["NetworkSettings"]["Networks"].items()
                if network.get("name") == actual}
    require(len(networks) == len(live["NetworkSettings"]["Networks"]),
            f"{role}: reviewed network does not match live endpoints")
    preview = output / f"{role}-never-started.json"
    configured = {"container_name": f"{name}-pr77-candidate", "restart": "no", "networks": networks}
    preview.write_text(json.dumps({"services": {service: configured}}, indent=2))
    return service, override, preview, cfg.get("User") or ""


def stage(role, image, candidate, hashes, user, scratch):
    user_args = ["--user", user] if user else []
    output = docker("run", "--rm", "--pull=never", "--network=none", "--read-only",
                    *qa.LIMITS, *user_args, "--entrypoint", "sha256sum", candidate, *hashes)
    require(dict((name, digest) for digest, name in (line.split(None, 1) for line in output.decode().splitlines()))
            == hashes, f"{role}: runtime user could not verify overlay bytes")
    if role == "core":
        heads = docker("run", "--rm", "--pull=never", "--network=none", "--read-only", *qa.LIMITS,
                       *user_args, "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "python",
                       candidate, "-m", "alembic", "heads")
        require(heads.strip() == b"20261211_0016 (head)", "Core candidate migration head failed")
    if role == "bot":
        code = ("from bot.routers import admin_games, cards; "
                "from bot.keyboards.admin_games import admin_autopilot_speed_kb; "
                "assert sum(len(row) for row in admin_autopilot_speed_kb('LOW', [*range(1,11),15],1).inline_keyboard)==12")
        docker("run", "--rm", "--pull=never", "--network=none", "--read-only",
               *qa.LIMITS, *user_args, "-e", "TELEGRAM_BOT_TOKEN=123456:STAGING_ONLY",
               "-e", "API_BASE_URL=http://127.0.0.1:1", "-e", "PYTHONDONTWRITEBYTECODE=1",
               "--entrypoint", "python", candidate, "-c", code)
        print("bot: runtime-user import and speed keyboard passed; Telegram polling stayed off")
    else:
        skip = [str(PurePosixPath(p).relative_to("/app/app/static/mini"))
                for p in hashes if p.startswith("/app/app/static/mini/")]
        assets = qa.HASH_ASSETS
        qa.HASH_ASSETS = assets.replace("if p.is_file()", f"if p.is_file() and str(p.relative_to(root)) not in {skip!r}")
        # PR75 Core was approved under its real runtime identity; unlike
        # the non-root Player, it need not have the same literal file mode.
        # Compare inherited auth bytes, ownership and mode to the exact
        # approved base, and read both files under the actual runtime user.
        auth_metadata = """import hashlib, json, os, stat
from pathlib import Path
out = {}
for name in ('/app/app/core/mini_security.py', '/app/app/utils/tg_webapp.py'):
    p = Path(name)
    st = p.stat()
    data = p.read_bytes()
    assert data and stat.S_ISREG(st.st_mode), name
    assert not (stat.S_IMODE(st.st_mode) & 0o7022), name
    out[name] = [stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid, hashlib.sha256(data).hexdigest()]
print(json.dumps(out, sort_keys=True))
"""
        baseline = json.loads(docker("run", "--rm", "--pull=never", "--network=none",
                                     "--read-only", *qa.LIMITS, *user_args,
                                     "--entrypoint", "python", image, "-c", auth_metadata))
        actual = json.loads(docker("run", "--rm", "--pull=never", "--network=none",
                                   "--read-only", *qa.LIMITS, *user_args,
                                   "--entrypoint", "python", candidate, "-c", auth_metadata))
        require(actual == baseline and len(actual) == 2, f"{role}: inherited auth file contract changed")
        if role == "player":
            require(all(item[0] == 0o644 for item in actual.values()), "Player auth file mode drift")
        print(f"{role}: inherited auth files match exact base (mode, uid, gid, SHA-256)", flush=True)
        probe = auth_metadata.replace("print(json.dumps(out, sort_keys=True))",
            "assert out == " + repr(baseline) + ", 'inherited auth contract mismatch'\nprint('AUTH_FILE_PERMISSIONS=PASS')")
        try:
            qa.stage(role, image, candidate, "/app/player_entry.py" if role == "player" else None, user, scratch,
                     auth_permission_probe=probe)
        finally:
            qa.HASH_ASSETS = assets


def cold_inventory():
    content = COLD.read_bytes()
    records = json.loads(content)
    require(len(records) == 3, "unexpected reconstructed rollback inventory")
    for record in records:
        container = inspect(record["id"])
        require(container["Name"] == "/" + record["container"] and container["Image"] == record["image_id"] and
                not container["State"]["Running"] and container["HostConfig"]["RestartPolicy"]["Name"] == "no" and
                sha(Path(record["compose"]).read_bytes()) == record["compose_sha256"], "cold rollback drift")
    return sha(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="exact reviewed PR77 head SHA")
    for role in ROLES:
        parser.add_argument(f"--{role}-compose", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    require(args.ref == run("git", "rev-parse", "HEAD").decode().strip(), "checkout is not at pinned ref")
    run("git", "diff-index", "--quiet", "HEAD", "--")
    run("git", "merge-base", "--is-ancestor", FEATURE, args.ref)
    os.umask(0o077)
    images = {}
    for role, (_, tag, image_id) in ROLES.items():
        images[role] = qa.inspect_image(tag)
        require(images[role]["Id"] == image_id and images[role]["Os"] == "linux", f"{role}: incorrect exact base")
    qa.inspect_image(qa.REDIS)
    live = {role: inspect(name) for role, (name, _, _) in ROLES.items()}
    for role, (_, _, iid) in ROLES.items():
        require(live[role]["Image"] == iid and live[role]["State"]["Running"], f"{role}: live identity drift")
        changes = docker("diff", live[role]["Id"]).decode().splitlines()
        paths = {line[2:] for line in changes}
        for line in changes:
            path = line[2:]
            if line.startswith("C ") and any(other.startswith(path + "/") for other in paths):
                continue  # Docker also reports ancestors of individual changed entries.
            require(not (path.startswith(("/app/app/", "/app/bot/", "/app/alembic/")) and
                         "__pycache__" not in path and not path.endswith((".pyc", ".pyo"))),
                    f"{role}: live writable-layer code changes require separate review")
    require(sha(Path(qa.PLAYER_SOURCE).read_bytes()) == PLAYER_ENTRY_SHA, "Player entrypoint source changed")
    cold = cold_inventory()
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {"ref": args.ref, "cold_manifest_sha256": cold, "roles": {}}
    for role, original in images.items():
        with tempfile.TemporaryDirectory(prefix=f"pr77-{role}-") as directory:
            scratch = Path(directory)
            empty = scratch / "empty.env"
            empty.touch()
            candidate, cid, hashes = build(role, args.ref, original, scratch)
            path = getattr(args, f"{role}_compose").resolve()
            service, override, preview, user = compose_review(role, live[role], original, path, empty, args.output, candidate, hashes)
            stage(role, original["Id"], cid, hashes, user, scratch)
            # Inspection includes secrets. Keep it private for future never-started contract comparison.
            snapshot = args.output / f"{role}-original.json"
            snapshot.write_text(json.dumps(live[role], indent=2))
            manifest["roles"][role] = {"original_id": live[role]["Id"], "base_id": original["Id"],
                                       "snapshot_sha256": sha(snapshot.read_bytes()),
                                       "tag": candidate, "image_id": cid, "service": service,
                                       "compose": str(path), "compose_sha256": sha(path.read_bytes()),
                                       "override_sha256": sha(override.read_bytes()),
                                       "preview_sha256": sha(preview.read_bytes()), "hashes": hashes}
    for role, (name, _, _) in ROLES.items():
        final = inspect(name)
        require(final["Id"] == live[role]["Id"] and final["State"]["StartedAt"] == live[role]["State"]["StartedAt"],
                f"{role}: running service changed during staging")
    require(cold_inventory() == cold, "cold rollback inventory changed during staging")
    require(sha(Path(qa.PLAYER_SOURCE).read_bytes()) == PLAYER_ENTRY_SHA, "Player bind changed during staging")
    migration_spec = importlib.util.spec_from_file_location(
        "pr77_mysql_qa", Path(__file__).with_name("validate-worker-shutdown-staging.py"))
    migration_qa = importlib.util.module_from_spec(migration_spec)
    migration_spec.loader.exec_module(migration_qa)
    migration_qa.mysql_migrations()
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print("PR77 exact-image staging passed; production cutover was not run")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
