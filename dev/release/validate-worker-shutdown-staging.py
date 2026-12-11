#!/usr/bin/env python3
"""Exercise the shutdown release on an isolated local Docker engine."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REDIS = "redis:7.4.7-bookworm"
PYTHON = "python:3.13-slim-bookworm"
TEST_IMAGE = "dabarna-worker-shutdown-qa:py313-redis747"
CORE_IMAGE = "dabarna-backend:pr72-core-8a843d57dbf9"
CORE_ID = "sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0"
CORE_LIMITS = ("--memory", "384m", "--memory-swap", "384m", "--cpus", "0.75", "--pids-limit", "96")
REDIS_LIMITS = ("--memory", "64m", "--memory-swap", "64m", "--cpus", "0.25", "--pids-limit", "32")
CRITICAL_LOG = re.compile(
    "auto draw worker cycle failed|automatic number draw failed|autopilot level cycle failed|"
    "game autopilot worker cycle failed|commitment mismatch|sequence exhausted|Traceback"
)

SETTINGS = {
    "DATABASE_URL": "sqlite+pysqlite:///:memory:",
    "REDIS_URL": "redis://127.0.0.1:6379/0",
    "RECEIPTS_DIR": "/tmp/davarna-receipts",
    "MINI_SESSION_SECRET": "isolated-staging-only",
    "TELEGRAM_BOT_TOKEN": "123456:STAGING_ONLY",
    "GAME_AUTO_DRAW_ENABLED": "false",
    "GAME_AUTOPILOT_RUNTIME_ENABLED": "false",
    "CRYPTO_PAYMENTS_ENABLED": "false",
    "CRYPTO_AUTO_CONFIRM_ENABLED": "false",
    "PYTHONDONTWRITEBYTECODE": "1",
}
SUITE = r"""
set -eu
python -c 'import sys; assert sys.version_info[:2] == (3, 13); print(sys.version)'
redis-server --version | grep 'v=7\.4\.7 '
redis-server --bind 127.0.0.1 --port 6379 --save '' --appendonly no --dir /tmp &
pid=$!
server=
trap 'if [ -n "$server" ]; then kill "$server" 2>/dev/null || true; wait "$server" || true; fi; kill "$pid" 2>/dev/null || true; wait "$pid" || true' EXIT
for i in 1 2 3 4 5; do redis-cli ping && break; sleep 1; done
redis-cli ping | grep PONG
python -m app.server >/tmp/davarna-server.log 2>&1 &
server=$!
for i in 1 2 3 4 5; do
    python -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/health/db", timeout=1)' 2>/dev/null && break
    sleep 1
done
python -c 'import urllib.request; assert urllib.request.urlopen("http://127.0.0.1:8000/health/db", timeout=1).status == 200' ||
    { cat /tmp/davarna-server.log; exit 1; }
kill -TERM "$server"
status=0
wait "$server" || status=$?
server=
test "$status" -eq 0 || test "$status" -eq 143
grep -F 'Application shutdown complete.' /tmp/davarna-server.log
if grep -F 'Traceback' /tmp/davarna-server.log; then exit 1; fi
if [ "$#" -eq 0 ]; then
    set -- backend/tests dev/release/test_worker_shutdown_release.py
fi
python -m pytest -q -s -p no:cacheprovider --disable-warnings "$@"
"""
PROBE = r"""
import json, urllib.error, urllib.request
def check(path, expected):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000" + path, timeout=3) as r:
            assert r.status == expected, (path, r.status, expected)
            return r.read()
    except urllib.error.HTTPError as e:
        assert e.code == expected, (path, e.code, expected)
assert json.loads(check("/health/db", 200))["ok"]
check("/mini-api/me/active-games", 404)
check("/mini-api/admin/autopilot/runtime", 401)
"""
HASH_ASSETS = r"""
import hashlib
from pathlib import Path
root = Path("/app/app/static")
digest = hashlib.sha256()
for path in sorted(p for p in root.rglob("*") if p.is_file()):
    digest.update(str(path.relative_to(root)).encode() + b"\x00")
    digest.update(hashlib.sha256(path.read_bytes()).digest())
print(digest.hexdigest())
"""


def docker(*args, capture=True, timeout=600, check=True):
    return subprocess.run(["docker", *args], timeout=timeout, check=check, text=True,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None).stdout


def env_args(settings):
    return [arg for key, value in settings.items() for arg in ("-e", f"{key}={value}")]


def build_tests():
    with tempfile.TemporaryDirectory(prefix="davarna-staging-deps-") as directory:
        path = Path(directory)
        shutil.copyfile(ROOT / "backend/requirements.txt", path / "requirements.txt")
        (path / "Dockerfile").write_text(
            f"FROM {REDIS} AS redis\nFROM {PYTHON}\n"
            "COPY --from=redis /usr/local/bin/redis-server /usr/local/bin/redis-cli /usr/local/bin/\n"
            "COPY requirements.txt /tmp/requirements.txt\n"
            "RUN pip install --no-cache-dir -r /tmp/requirements.txt pytest==9.1.1\n",
            encoding="utf-8",
        )
        docker("build", "--pull=false", "-t", TEST_IMAGE, str(path), capture=False)


def suite(test_paths, source_root):
    mount = f"type=bind,source={source_root},target=/src,readonly"
    docker("run", "--rm", "--pull=never", "--network=none", *CORE_LIMITS, "--mount", mount, "-w", "/src",
           *env_args({**SETTINGS, "PYTHONPATH": "/src/backend"}), TEST_IMAGE,
           "sh", "-ec", SUITE, "suite", *test_paths, capture=False)


def remove_container(container_id):
    docker("rm", "-f", "-v", container_id, check=False)


def start(stack, network, image, *flags, command=()):
    cid = docker("create", "--pull=never", "--network", network, *flags, image, *command).strip()
    stack.callback(remove_container, cid)
    docker("start", cid)
    return cid


def wait_ready(cid, command, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            return docker("exec", cid, *command, timeout=8)
        except subprocess.CalledProcessError:
            time.sleep(0.25)
    raise RuntimeError(f"disposable service failed readiness: {cid[:12]}")


def check_shutdown(cid, started, expected_marker=None):
    status = docker("wait", cid, timeout=120).strip()
    logs = subprocess.run(["docker", "logs", cid], text=True, capture_output=True, check=True, timeout=10)
    output = logs.stdout + logs.stderr
    if (status not in ("0", "143") or "Application shutdown complete." not in output
            or CRITICAL_LOG.search(output) or (expected_marker and expected_marker not in output)):
        print(output)
        raise RuntimeError("Core graceful shutdown contract failed")
    print(f"Core SIGTERM to exit: {time.monotonic() - started:.3f}s")


def disposable_redis(stack):
    project = "davarna-shutdown-staging-" + uuid.uuid4().hex[:12]
    network = docker("network", "create", "--internal", project).strip()
    stack.callback(docker, "network", "rm", network)
    redis = start(stack, network, REDIS, *REDIS_LIMITS, "--network-alias", "qa-redis",
                  command=["redis-server", "--save", "", "--appendonly", "no"])
    wait_ready(redis, ["redis-cli", "ping"])
    version = docker("exec", redis, "redis-server", "--version")
    if "v=7.4.7 " not in version:
        raise RuntimeError("wrong staging Redis version")
    return network, redis


def active_workers(image, *, source=False):
    settings = {**SETTINGS, "REDIS_URL": "redis://qa-redis:6379/0",
                "DATABASE_URL": "sqlite+pysqlite:////tmp/davarna-worker-fixture.db",
                "DAVARNA_WORKER_FIXTURE": "DISPOSABLE_ONLY"}
    for flag in ("GAME_AUTO_DRAW_ENABLED", "GAME_AUTOPILOT_RUNTIME_ENABLED",
                 "CRYPTO_PAYMENTS_ENABLED", "CRYPTO_AUTO_CONFIRM_ENABLED"):
        settings[flag] = "true"
    source_flags = []
    if source:
        source_flags = ["--mount", f"type=bind,source={ROOT / 'backend'},target=/app,readonly"]
    probe = Path(__file__).with_name("worker_shutdown_active_probe.py")
    marker = "/tmp/davarna-worker-fixture"
    with ExitStack() as stack:
        network, redis = disposable_redis(stack)
        cid = start(stack, network, image, *CORE_LIMITS, *source_flags,
                    "--init", "--stop-timeout", "120", "-w", "/app",
                    "--mount", f"type=bind,source={probe},target=/fixture.py,readonly",
                    "--entrypoint", "python", *env_args({**settings, "PYTHONPATH": "/app"}),
                    command=["/fixture.py"])
        try:
            wait_ready(cid, ["sh", "-ec", f"test -f {marker}/auto-draw && test -f {marker}/autopilot && test -f {marker}/crypto"])
            started = time.monotonic()
            docker("kill", "--signal", "TERM", cid)
            wait_ready(cid, ["test", "-f", f"{marker}/shutdown"], seconds=5)
            docker("stop", "-t", "5", redis, timeout=8)
            docker("exec", cid, "touch", f"{marker}/release")
            check_shutdown(cid, started, "FIXTURE_ALL_WORKERS_FINISHED_BEFORE_REDIS_CLOSE")
            print("Enabled auto-draw, autopilot and crypto drained with disposable Redis offline")
        except Exception:
            print(docker("logs", cid, check=False))
            raise


def candidates(path):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if not manifest.get("compose_verified") or set(manifest["images"]) != {"core"}:
        raise RuntimeError("requires a Core-only manifest with validated Compose")
    candidate = manifest["images"]["core"]
    if (candidate["base_id"] != CORE_ID
            or docker("image", "inspect", "-f", "{{.Id}}", CORE_IMAGE).strip() != CORE_ID):
        raise RuntimeError("recorded Core base image missing or changed")
    if candidate["tag"] != "dabarna-backend:worker-shutdown-core-" + manifest["ref"][:12]:
        raise RuntimeError("candidate tag differs from release ref")
    if docker("image", "inspect", "-f", "{{.Id}}", candidate["tag"]).strip() != candidate["id"]:
        raise RuntimeError("candidate tag no longer points at the verified image")
    before, after = (
        docker("run", "--rm", "--pull=never", "--network=none", *CORE_LIMITS, "--entrypoint", "python",
               image, "-c", HASH_ASSETS)
        for image in (candidate["base_id"], candidate["id"])
    )
    if before != after:
        raise RuntimeError("Core static assets changed")
    with ExitStack() as stack:
        network, _ = disposable_redis(stack)
        cid = start(stack, network, candidate["id"], *CORE_LIMITS, "--init", "--stop-timeout", "120",
                    *env_args({**SETTINGS, "REDIS_URL": "redis://qa-redis:6379/0"}))
        process = json.loads(docker("inspect", cid))[0]
        if [process["Path"], *process["Args"]] not in (
            ["python", "-m", "app.server"], ["/usr/bin/tini", "--", "python", "-m", "app.server"],
            ["/sbin/tini", "--", "python", "-m", "app.server"],
        ):
            raise RuntimeError("ineffective Core command")
        wait_ready(cid, ["python", "-c", PROBE])
        docker("exec", cid, "python", "-c", "import sys; assert sys.version_info[:2] == (3, 13)")
        started = time.monotonic()
        docker("stop", "-t", "120", cid, timeout=130)
        check_shutdown(cid, started)
        print("Core effective command, route, static asset and startup contracts passed")
    active_workers(candidate["id"])


def mysql_migrations():
    # The migration suite validates the pinned revision in a new, empty schema.
    image = "mysql:8.0"
    project = "davarna-shutdown-mysql-" + uuid.uuid4().hex[:12]
    with ExitStack() as stack:
        network = docker("network", "create", "--internal", project).strip()
        stack.callback(docker, "network", "rm", network)
        cid = start(stack, network, image, "--memory", "512m", "--memory-swap", "512m", "--cpus", "0.75",
                    "--network-alias", "davarna-mysql",
                    *env_args({"MYSQL_ROOT_PASSWORD": "staging-only", "MYSQL_DATABASE": "davarna_fresh_release_regression",
                               "MYSQL_USER": "regression", "MYSQL_PASSWORD": "staging-only"}),
                    command=["--log-bin-trust-function-creators=ON"])
        wait_ready(cid, ["mysql", "--protocol=TCP", "-h127.0.0.1", "-uregression", "-pstaging-only", "-e", "SELECT 1"], 120)
        docker("run", "--rm", "--pull=never", "--network", network, *CORE_LIMITS,
               "--mount", f"type=bind,source={ROOT},target=/src,readonly", "-w", "/src/backend",
               *env_args({**SETTINGS, "PYTHONPATH": "/src/backend",
                          "DAVARNA_FRESH_MIGRATION_TEST": "I_ACK_DISPOSABLE_DB",
                          "DATABASE_URL": "mysql+pymysql://regression:staging-only@davarna-mysql/davarna_fresh_release_regression"}),
               TEST_IMAGE, "python", "-m", "pytest", "-q", "-p", "no:cacheprovider",
               "tests/test_fresh_migrations_mysql.py", capture=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-test-image", action="store_true")
    parser.add_argument("--test", nargs="*", help="source suite or selected test paths")
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument("--mysql-migrations", action="store_true")
    parser.add_argument("--active-source", action="store_true", help="run enabled workers on the local source test image")
    parser.add_argument("--candidates", type=Path, help="build-only candidate manifest")
    args = parser.parse_args()
    if not (args.build_test_image or args.test is not None or args.mysql_migrations or args.candidates or args.active_source):
        parser.error("select an isolated validation step")
    if args.build_test_image:
        build_tests()
    if args.test is not None:
        suite(args.test, args.source_root.resolve())
    if args.mysql_migrations:
        mysql_migrations()
    if args.active_source:
        active_workers(TEST_IMAGE, source=True)
    if args.candidates:
        candidates(args.candidates)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr)
        raise SystemExit(exc.returncode) from None
