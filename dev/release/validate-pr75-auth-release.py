#!/usr/bin/env python3
"""Build and validate two minimal PR75 overlays without starting production services."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "707fe30a43cc1efdb9eead79f59830a4a9e04a03"
PR75 = "08612c6a01d06c7debd99e9943f37f63e117409f"
REDIS = "redis:7.4.7-bookworm"
PLAYER_SOURCE = "/root/davarna-v2-release-backups/pr70-ui-96e1d04-20261128/player_entry.py"
MODULES = ("app/core/mini_security.py", "app/utils/tg_webapp.py")
LIMITS = ("--memory", "384m", "--memory-swap", "384m", "--cpus", "0.75", "--pids-limit", "96")
ROLES = {
    "core": (
        "dabarna-backend:worker-shutdown-core-533855bc9eac",
        "sha256:e3008f16d3cb6abae843b09e1a608a512780e134eca2d79b5018748d9e079f26",
        ["python", "-m", "app.server"],
    ),
    "player": (
        "dabarna-backend:pr72-player-8a843d57dbf9",
        "sha256:9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2",
        ["python", "-m", "uvicorn", "player_entry:app", "--lifespan", "off",
         "--host", "0.0.0.0", "--port", "8000"],
    ),
}
ENV = {
    "DATABASE_URL": "sqlite+pysqlite:////fixture/auth.sqlite",
    "REDIS_URL": "redis://qa-redis:6379/0",
    "MINI_SESSION_SECRET": "offline-session-fixture",
    "TELEGRAM_BOT_TOKEN": "123456:offline-auth-fixture",
    "TELEGRAM_INITDATA_MAX_AGE_SECONDS": "86400",
    "TELEGRAM_INITDATA_HEADER": "X-Tg-Init-Data",
    "RECEIPTS_DIR": "/tmp/davarna-receipts",
    "GAME_AUTO_DRAW_ENABLED": "false",
    "GAME_AUTOPILOT_RUNTIME_ENABLED": "false",
    "CRYPTO_PAYMENTS_ENABLED": "false",
    "CRYPTO_AUTO_CONFIRM_ENABLED": "false",
    "PYTHONDONTWRITEBYTECODE": "1",
}
SEED = """
from app import main
from app.core.config import DATABASE_URL
from app.core.db import engine, SessionLocal
from app.models.game import Game, GameCard, GameCalledNumber
from app.models.settings import AppSetting
from app.models.user import User
assert DATABASE_URL == "sqlite+pysqlite:////fixture/auth.sqlite"
for model in (User, Game, GameCard, GameCalledNumber, AppSetting):
    model.__table__.create(engine)
with SessionLocal() as db:
    db.add(User(id=42, tg_user_id=770042))
    db.commit()
"""
HASH_ASSETS = """
import hashlib, json
from pathlib import Path
root = Path("/app/app/static/mini")
assert root.is_dir()
print(json.dumps({str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in sorted(root.rglob("*")) if p.is_file()}, sort_keys=True))
"""


def run(*args, sensitive=False, timeout=300):
    result = subprocess.run(args, cwd=ROOT, capture_output=True, timeout=timeout)
    if result.returncode:
        detail = "diagnostic withheld" if sensitive else result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"{' '.join(map(str, args[:3]))} failed: {detail}")
    return result.stdout


def docker(*args, **kwargs):
    return run("docker", *args, **kwargs)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def inspect_image(tag):
    return json.loads(docker("image", "inspect", tag))[0]


def compose(path, empty_env, *extra):
    files = [arg for file in (path, *extra) for arg in ("-f", str(file))]
    return json.loads(docker("compose", "--env-file", str(empty_env), *files,
                             "config", "--format", "json", sensitive=True))


def effective_command(service, config):
    entry = service.get("entrypoint")
    cmd = service.get("command")
    if entry is None:
        entry = config.get("Entrypoint") or []
    # Compose clears an image CMD when a non-null entrypoint overrides it.
    if cmd is None:
        cmd = [] if service.get("entrypoint") is not None else (config.get("Cmd") or [])
    require(isinstance(entry, list) and isinstance(cmd, list), "unreviewed command representation")
    return [*entry, *cmd]


def compose_contract(role, path, empty_env, image, candidate, override):
    base, _, command = ROLES[role]
    original = compose(path, empty_env)
    require(len(original["services"]) == 1, f"{role}: expected a single reviewed service")
    service, settings = next(iter(original["services"].items()))
    require(settings.get("image") in (base, "docker.io/library/" + base), f"{role}: base image mismatch")
    require("build" not in settings, f"{role}: unexpected Compose build directive")
    require(effective_command(settings, image["Config"]) == command, f"{role}: effective command mismatch")
    module_paths = [PurePosixPath("/app") / module for module in MODULES]
    for volume in settings.get("volumes", []):
        target = PurePosixPath(volume["target"])
        require(all(not path.is_relative_to(target) for path in module_paths),
                f"{role}: a Compose mount would shadow the authentication overlay")

    mount = None
    if role == "player":
        entry = [m for m in settings.get("volumes", [])
                 if m.get("source") == PLAYER_SOURCE and m.get("target", "").endswith("/player_entry.py")]
        require(len(entry) == 1 and entry[0].get("type") == "bind" and entry[0].get("read_only") is True,
                "Player private entrypoint bind mismatch")
        mount = entry[0]["target"]

    override.write_text(json.dumps({"services": {service: {"image": candidate}}}, indent=2) + "\n",
                        encoding="utf-8")
    resolved = compose(path, empty_env, override)
    replacement = resolved["services"][service]
    require(replacement.get("image") in (candidate, "docker.io/library/" + candidate),
            f"{role}: override did not resolve to candidate")
    require(effective_command(replacement, image["Config"]) == command, f"{role}: replacement command mismatch")
    replacement["image"] = settings["image"]
    require(resolved == original, f"{role}: effective Compose drift beyond image")
    runtime_user = str(settings.get("user") or image["Config"].get("User") or "")
    return mount, runtime_user


def build(role, ref, original, scratch):
    base, image_id, _ = ROLES[role]
    require(original["Id"] == image_id and original.get("Os") == "linux", f"{role}: unexpected base image")
    export = scratch / "extract"
    export.mkdir()
    copies = "\n".join(f"COPY --from=base /app/{module} /{module}" for module in MODULES)
    (export / "Dockerfile").write_text(f"FROM {base} AS base\nFROM scratch\n{copies}\n", encoding="utf-8")
    deployed = scratch / "deployed"
    docker("build", "--pull=false", "--network=none", "--output",
           f"type=local,dest={deployed}", str(export))
    overlay = scratch / "overlay"
    for module in MODULES:
        expected = run("git", "show", f"{BASELINE}:backend/{module}").replace(b"\r\n", b"\n")
        actual = (deployed / module).read_bytes().replace(b"\r\n", b"\n")
        require(actual == expected, f"{role}: unreviewed pre-PR75 source in {module}")
        print(f"{role} {module} canonical base SHA-256 {hashlib.sha256(actual).hexdigest()}")
        target = overlay / module
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(run("git", "show", f"{ref}:backend/{module}"))
    copies = "\n".join(f"COPY --chmod=0644 {module} /app/{module}" for module in MODULES)
    (overlay / "Dockerfile").write_text(f"FROM {base}\n{copies}\n", encoding="utf-8")
    tag = f"dabarna-backend:pr75-auth-{role}-{ref[:12]}"
    docker("build", "--pull=false", "--network=none", "-t", tag, str(overlay))
    candidate = inspect_image(tag)
    layers = original["RootFS"]["Layers"]
    require(candidate["RootFS"]["Layers"][:len(layers)] == layers, f"{role}: image lineage drift")
    def runtime(metadata):
        return {key: value for key, value in metadata["Config"].items() if key != "ArgsEscaped"}
    require(runtime(candidate) == runtime(original), f"{role}: inherited image configuration drift")
    return tag, candidate["Id"]


def wait_for(*command, seconds=25):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            return docker(*command, timeout=5)
        except RuntimeError:
            time.sleep(0.25)
    raise RuntimeError("isolated service did not become ready")


def stage(role, old_id, candidate, mount, runtime_user, scratch, *, auth_permission_probe=None):
    _, _, command = ROLES[role]
    arguments = [arg for key, value in ENV.items() for arg in ("-e", f"{key}={value}")]
    user_args = ["--user", runtime_user] if runtime_user else []
    # The source checkout is intentionally root-private. Bind only a public
    # read-only copy of the offline probe into the isolated container.
    probe_script = scratch / "pr75_auth_probe.py"
    probe_script.write_bytes(Path(__file__).with_name("pr75_auth_probe.py").read_bytes())
    probe_script.chmod(0o444)
    identity = docker("run", "--rm", "--pull=never", "--network=none",
                      *LIMITS, *user_args, "--entrypoint", "python", candidate,
                      "-c", "import os; print(os.getuid(), os.getgid())").decode().split()
    uid, gid = map(int, identity)
    if role == "player":
        require(uid != 0, "Player staging must use the non-root production identity")
    permission_probe = auth_permission_probe or """import os, stat
for name in ('/app/app/core/mini_security.py', '/app/app/utils/tg_webapp.py'):
    assert stat.S_IMODE(os.stat(name).st_mode) == 0o644, name
    with open(name, 'rb') as f:
        assert f.read(), name
print('AUTH_FILE_PERMISSIONS=PASS')
"""
    print(docker("run", "--rm", "--pull=never", "--network=none",
                 *LIMITS, *user_args, "--entrypoint", "python", candidate,
                 "-c", permission_probe).decode().strip())
    print(f"{role}: staging UID={uid} GID={gid}", flush=True)
    old, new = (
        json.loads(docker("run", "--rm", "--pull=never", "--network=none",
                          *LIMITS, *user_args, "--entrypoint", "python", image, "-c", HASH_ASSETS))
        for image in (old_id, candidate)
    )
    require(bool(old) and old == new, f"{role}: Mini static asset drift")
    database = scratch / "database"
    database.mkdir()
    os.chown(database, uid, gid)
    database.chmod(0o700)
    binds = ["--mount", f"type=bind,source={database},target=/fixture"]
    docker("run", "--rm", "--pull=never", "--network=none", *LIMITS, *user_args, *binds, *arguments,
           "--entrypoint", "python", candidate, "-c", SEED)
    stage_bind = []
    if mount:
        entry = scratch / "player_entry.py"
        entry.write_bytes(Path(PLAYER_SOURCE).read_bytes())
        entry.chmod(0o444)
        stage_bind = ["--mount", f"type=bind,source={entry},target={mount},readonly"]
    stage_bind += ["--mount", f"type=bind,source={probe_script},target=/pr75_auth_probe.py,readonly"]
    with ExitStack() as clean:
        network = docker("network", "create", "--internal", "davarna-pr75-" + uuid.uuid4().hex[:12]).decode().strip()
        clean.callback(docker, "network", "rm", network)
        redis = docker("run", "-d", "--pull=never", "--network", network, "--network-alias", "qa-redis",
                       "--memory", "64m", "--memory-swap", "64m", "--cpus", "0.25", REDIS,
                       "redis-server", "--save", "", "--appendonly", "no").decode().strip()
        clean.callback(docker, "rm", "-f", "-v", redis)
        require(wait_for("exec", redis, "redis-cli", "ping").strip() == b"PONG", "Redis readiness failed")
        require(b"v=7.4.7 " in docker("exec", redis, "redis-server", "--version"), "Redis version mismatch")

        cid = docker("create", "--pull=never", "--network", network, *LIMITS, *user_args, *binds, *stage_bind, *arguments,
                     "--init", "--stop-timeout", "120", "--entrypoint", command[0], candidate,
                     *command[1:]).decode().strip()
        clean.callback(docker, "rm", "-f", "-v", cid)
        container = json.loads(docker("inspect", cid))[0]
        require([container["Path"], *container["Args"]] == command, f"{role}: staging executable mismatch")
        docker("start", cid)
        wait_for("exec", cid, "python", "/pr75_auth_probe.py", role, "--ready")
        print(docker("exec", cid, "python", "/pr75_auth_probe.py", role).decode().strip())
        started = time.monotonic()
        docker("stop", "-t", "120", cid, timeout=130)
        state = json.loads(docker("inspect", cid))[0]["State"]
        logs = subprocess.run(["docker", "logs", cid], capture_output=True, check=True, timeout=15)
        log_text = logs.stdout + logs.stderr
        require(state["ExitCode"] in (0, 143) and not state["OOMKilled"] and b"Traceback" not in log_text,
                f"{role}: non-graceful stop or unexpected traceback")
        if role == "core":
            require(b"Application shutdown complete." in log_text, "Core skipped lifespan shutdown")
        print(f"{role}: stop completed in {time.monotonic() - started:.3f}s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="exact reviewed commit SHA checked out")
    parser.add_argument("--core-compose", required=True, type=Path)
    parser.add_argument("--player-compose", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--build-only", action="store_true")
    parser.add_argument("--repair-player-from", type=Path,
                        help="reuse the previously validated Core; rebuild and stage only Player")
    args = parser.parse_args()
    require(not (args.repair_player_from and args.build_only), "Player repair requires full isolated staging")
    require(args.ref == run("git", "rev-parse", "HEAD").decode().strip(), "checkout is not at pinned ref")
    run("git", "diff-index", "--quiet", "HEAD", "--")
    run("git", "merge-base", "--is-ancestor", PR75, args.ref)
    originals = {role: inspect_image(values[0]) for role, values in ROLES.items()}
    for role, metadata in originals.items():
        require(metadata["Id"] == ROLES[role][1], f"{role}: incorrect base image ID")
    if not args.build_only:
        inspect_image(REDIS)
    os.umask(0o077)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {"ref": args.ref, "images": {}}
    roles = tuple(originals)
    if args.repair_player_from:
        previous = json.loads(args.repair_player_from.read_text())
        previous_ref = "99e817210fa08ad1018ed554d094384df4c1ddf8"
        core = {"tag":"dabarna-backend:pr75-auth-core-99e817210fa0",
                "id":"sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889",
                "base_id":ROLES["core"][1]}
        require(previous.get("ref")==previous_ref and previous.get("staging_passed") is True
                and previous["images"]["core"]==core, "unexpected prior staging manifest")
        require(inspect_image(core["tag"])["Id"]==core["id"], "prior Core image changed")
        for role, name in (("core","davarna-backend"), ("player","davarna-player-ui-pr70")):
            live=json.loads(docker("inspect",name))[0]
            require(live["Image"]==ROLES[role][1] and live["State"]["Running"]
                    and live["State"].get("Health",{}).get("Status")=="healthy",
                    f"{role}: live rollback baseline changed")
        for module in MODULES:
            require(run("git","show",f"{previous_ref}:backend/{module}") ==
                    run("git","show",f"{args.ref}:backend/{module}"), "auth source differs from approved PR75")
        manifest["images"]["core"]=core
        roles=("player",)
        print("CORE_PREVIOUS_STAGING_RETAINED=YES",flush=True)
    for role in roles:
        original=originals[role]
        with tempfile.TemporaryDirectory(prefix=f"davarna-pr75-{role}-") as directory:
            scratch = Path(directory)
            empty_env = scratch / "empty.env"
            empty_env.touch()
            tag, candidate = build(role, args.ref, original, scratch)
            mount, runtime_user = compose_contract(role, getattr(args, f"{role}_compose").resolve(), empty_env, original, tag,
                                                   args.output / f"{role}-image-override.json")
            if args.repair_player_from:
                live = json.loads(docker("inspect","davarna-player-ui-pr70"))[0]
                require(runtime_user == str(live["Config"].get("User") or ""), "Player Compose user differs from live")
            if not args.build_only:
                stage(role, original["Id"], candidate, mount, runtime_user, scratch)
            manifest["images"][role] = {"tag": tag, "id": candidate, "base_id": original["Id"]}
    manifest["staging_passed"] = not args.build_only
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("PR75 build-only checks passed" if args.build_only else "PR75 isolated staging passed")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
