#!/usr/bin/env python3
"""Build a narrow overlay on each reviewed PR72 image, then check Compose overrides.

Run on an isolated Docker engine with the original images preloaded. This script
does not start containers, pull images, deploy, migrate, or seed a database.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

REVIEW_BASE = "9fb721b2392ad797d975d9710c1c1e545d66d608"
SOURCE = "8409b73b0370ce28b72de507222120da272881c2"
ROOT = Path(__file__).resolve().parents[2]
START = ["python", "-m", "app.server"]
STOP_GRACE = "120s"
LAYERS = {
    "core": ("backend", "f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0"),
    "player": ("davarna-player-ui-pr70", "9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2"),
}
EXISTING = (
    "app/core/redis_client.py",
    "app/main.py",
    "app/services/crypto_chain_service.py",
    "app/services/crypto_worker.py",
    "app/services/game_auto_draw_worker.py",
    "app/services/game_autopilot_worker.py",
)
NEW = ("app/core/worker_shutdown.py", "app/server.py")
ENTRYPOINTS = ([], ["/usr/bin/tini", "--"], ["/sbin/tini", "--"])


def run(*args, sensitive=False):
    result = subprocess.run(args, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
    if result.returncode:
        if sensitive:
            raise RuntimeError("Compose configuration failed; inspect privately")
        raise RuntimeError(f"{' '.join(map(str, args[:3]))} failed: {result.stderr.decode(errors='replace')}")
    return result.stdout


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def image(tag):
    return json.loads(run("docker", "image", "inspect", tag))[0]


def compose(path, *overrides):
    with tempfile.TemporaryDirectory(prefix="davarna-compose-env-") as directory:
        env = Path(directory) / "empty.env"
        env.touch()
        args = ["docker", "compose", "--env-file", str(env), "-f", str(path)]
        for override in overrides:
            args += ["-f", str(override)]
        return json.loads(run(*args, "config", "--format", "json", sensitive=True))


def require_entrypoint(value):
    require((value or []) in ENTRYPOINTS, "unreviewed entrypoint; cannot verify effective Python command")


def require_legacy_listener(command):
    args = shlex.split(command) if isinstance(command, str) else list(command or [])
    if len(args) == 3 and args[:2] in (["sh", "-c"], ["/bin/sh", "-c"]):
        args = shlex.split(args[2].rsplit("&&", 1)[-1])
    if args and args[0] == "exec":
        args = args[1:]
    if args[:3] == ["python", "-m", "uvicorn"]:
        args = args[2:]
    require(args == ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"],
            "previous listener or Uvicorn options require manual review")


def validate_compose(path, service, base, candidate, base_config, candidate_config, output):
    before = compose(path)
    require(set(before["services"]) == {service}, "reviewed Compose must describe one existing service")
    old_service = before["services"][service]
    require(old_service.get("image") in (base, "docker.io/library/" + base), "Compose is not based on the reviewed image")
    require("build" not in old_service, "existing Compose contains a build override")
    require_entrypoint(old_service.get("entrypoint") if old_service.get("entrypoint") is not None
                       else base_config.get("Entrypoint"))
    require_legacy_listener(old_service.get("command") if old_service.get("command") is not None
                            else base_config.get("Cmd"))

    payload = {"services": {service: {"image": candidate, "command": START, "stop_grace_period": STOP_GRACE}}}
    output.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    resolved = compose(path, output)
    new_service = resolved["services"][service]
    command = new_service.get("command")
    require((candidate_config.get("Cmd") if command is None else command) == START, "wrong effective command")
    require_entrypoint(new_service.get("entrypoint") if new_service.get("entrypoint") is not None
                       else candidate_config.get("Entrypoint"))
    require(new_service.get("image") in (candidate, "docker.io/library/" + candidate), "wrong effective image")
    require(new_service.get("stop_grace_period") == STOP_GRACE or
            new_service.get("stop_grace_period") == "2m0s", "wrong effective stop grace period")
    for key in ("image", "command", "stop_grace_period"):
        old_service.pop(key, None)
        new_service.pop(key, None)
    require(before == resolved, "unexpected effective Compose change")
    if service == "davarna-player-ui-pr70":
        env = new_service.get("environment") or {}
        true = ("1", "true", "yes", "on")
        require(str(env.get("GAME_AUTO_DRAW_ENABLED", "true")).lower() not in true
                and str(env.get("GAME_AUTOPILOT_RUNTIME_ENABLED", "false")).lower() not in true
                and (str(env.get("CRYPTO_PAYMENTS_ENABLED", "false")).lower() not in true
                     or str(env.get("CRYPTO_AUTO_CONFIRM_ENABLED", "true")).lower() not in true),
                "player worker flags require review")


def merge_overlay(ref, root, module):
    deployed = root / "deployed" / module
    ancestor = root / "ancestor"
    updated = root / "updated"
    target = root / "overlay" / module
    target.parent.mkdir(parents=True, exist_ok=True)
    ancestor.write_bytes(run("git", "show", f"{REVIEW_BASE}:backend/{module}").replace(b"\r\n", b"\n"))
    updated.write_bytes(run("git", "show", f"{ref}:backend/{module}").replace(b"\r\n", b"\n"))
    deployed.write_bytes(deployed.read_bytes().replace(b"\r\n", b"\n"))
    result = subprocess.run(["git", "merge-file", "-p", str(deployed), str(ancestor), str(updated)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
    require(result.returncode == 0, f"{module}: overlapping production changes; manual review required")
    target.write_bytes(result.stdout)
    print(f"  {module}: deployed changes {'preserved by three-way merge' if deployed.read_bytes() != ancestor.read_bytes() else 'match Git base'}")


def build(role, base, ref, original):
    with tempfile.TemporaryDirectory(prefix=f"davarna-{role}-build-") as directory:
        work = Path(directory)
        copies = "\n".join(f"COPY --from=base /app/{module} /{module}" for module in EXISTING)
        absences = " && ".join(f"test ! -e /app/{module} && test ! -L /app/{module}" for module in NEW)
        (work / "Dockerfile").write_text(
            f"FROM {base} AS base\nRUN {absences}\nFROM scratch\n{copies}\n", encoding="utf-8"
        )
        run("docker", "build", "--pull=false", "--network=none",
            "--output", f"type=local,dest={work / 'deployed'}", str(work))
        for module in EXISTING:
            merge_overlay(ref, work, module)
        for module in NEW:
            output = work / "overlay" / module
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(run("git", "show", f"{ref}:backend/{module}"))
        candidate = f"dabarna-backend:worker-shutdown-{role}-{ref[:12]}"
        overlay = work / "overlay"
        copies = "\n".join(f"COPY {module} /app/{module}" for module in EXISTING + NEW)
        command = json.dumps(START)
        (overlay / "Dockerfile").write_text(f"FROM {base}\n{copies}\nCMD {command}\n", encoding="utf-8")
        run("docker", "build", "--pull=false", "--network=none", "-t", candidate, str(overlay))
        result = image(candidate)
    base_layers = original["RootFS"]["Layers"]
    require(result["RootFS"]["Layers"][:len(base_layers)] == base_layers, "candidate does not inherit reviewed image")
    a, b = original["Config"], result["Config"]
    require(b.get("Cmd") == START, "candidate image command mismatch")
    require(original.get("Os") == result.get("Os") == "linux", "only Linux image contracts are reviewed")
    # BuildKit sets the legacy ArgsEscaped field when replacing the CMD.
    # On Linux the effective executable and arguments are checked in staging.
    allowed = {"Cmd", "ArgsEscaped"}
    require({k: v for k, v in a.items() if k not in allowed} ==
            {k: v for k, v in b.items() if k not in allowed}, "candidate image metadata drift")
    return candidate, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--core-compose", type=Path)
    parser.add_argument("--player-compose", type=Path)
    parser.add_argument("--output", type=Path, required=True, help="new directory for candidate manifest and overlays")
    args = parser.parse_args()
    require(bool(args.core_compose) == bool(args.player_compose), "provide both reviewed Compose inputs or neither")
    ref = run("git", "rev-parse", "--verify", f"{args.ref}^{{commit}}").decode().strip()
    require(re.fullmatch(r"[a-f0-9]{40}", ref), "invalid commit SHA")
    run("git", "merge-base", "--is-ancestor", SOURCE, ref)
    originals = {}
    for role, (_, digest) in LAYERS.items():
        tag = f"dabarna-backend:pr72-{role}-8a843d57dbf9"
        metadata = image(tag)
        require(metadata["Id"] == f"sha256:{digest}", f"{role}: mismatched PR72 image ID")
        require_entrypoint(metadata["Config"].get("Entrypoint"))
        originals[role] = (tag, metadata)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {"ref": ref, "compose_verified": bool(args.core_compose), "images": {}}
    for role, (service, _) in LAYERS.items():
        tag, original = originals[role]
        candidate, result = build(role, tag, ref, original)
        compose_path = getattr(args, f"{role}_compose")
        if compose_path:
            validate_compose(compose_path.resolve(), service, tag, candidate,
                             original["Config"], result["Config"], args.output / f"{role}-override.json")
        manifest["images"][role] = {"tag": candidate, "id": result["Id"], "base_id": original["Id"]}
        print(f"{role}: {candidate} {result['Id']}")
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("Compose verified" if args.core_compose else "Compose verification pending")
    print("Build-only complete")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(str(exc)) from None
