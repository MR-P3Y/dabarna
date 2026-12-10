#!/usr/bin/env python3
"""Exercise the shutdown release on an isolated local Docker engine."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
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
import json, sys, urllib.error, urllib.request
role = sys.argv[1]
def check(path, expected):
    try:
        with urllib.request.urlopen("http://127.0.0.1:8000" + path, timeout=3) as r:
            assert r.status == expected, (path, r.status, expected)
            return r.read()
    except urllib.error.HTTPError as e:
        assert e.code == expected, (path, e.code, expected)
assert json.loads(check("/health/db", 200))["ok"]
check("/mini-api/me/active-games", 404 if role == "core" else 401)
check("/mini-api/admin/autopilot/runtime", 401 if role == "core" else 404)
if role == "player":
    assert b'lang="fa" dir="rtl"' in check("/mini/index.html", 200)
    assert b'lang="en" dir="ltr"' in check("/mini/en.html", 200)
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
    docker("run", "--rm", "--pull=never", "--network=none", "--mount", mount, "-w", "/src",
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


def candidates(path):
    manifest = json.loads(path.read_text(encoding="utf-8"))
    project = "davarna-shutdown-staging-" + uuid.uuid4().hex[:12]
    with ExitStack() as stack:
        network = docker("network", "create", "--internal", project).strip()
        stack.callback(docker, "network", "rm", network)
        redis = start(stack, network, REDIS, "--network-alias", "qa-redis",
                      command=["redis-server", "--save", "", "--appendonly", "no"])
        wait_ready(redis, ["redis-cli", "ping"])
        version = docker("exec", redis, "redis-server", "--version")
        if "v=7.4.7 " not in version:
            raise RuntimeError("wrong staging Redis version")
        services = {}
        for role in ("core", "player"):
            candidate = manifest["images"][role]
            base = f"dabarna-backend:pr72-{role}-8a843d57dbf9"
            if docker("image", "inspect", "-f", "{{.Id}}", base).strip() != candidate["base_id"]:
                raise RuntimeError(f"{role}: recorded base image missing or changed")
            before, after = (
                docker("run", "--rm", "--pull=never", "--network=none", "--entrypoint", "python",
                       image, "-c", HASH_ASSETS)
                for image in (candidate["base_id"], candidate["id"])
            )
            if before != after:
                raise RuntimeError(f"{role}: static assets changed")
            cid = start(stack, network, candidate["id"], "--init", "--stop-timeout", "120",
                        *env_args({**SETTINGS, "REDIS_URL": "redis://qa-redis:6379/0"}))
            process = json.loads(docker("inspect", cid))[0]
            if [process["Path"], *process["Args"]] not in (
                ["python", "-m", "app.server"], ["/usr/bin/tini", "--", "python", "-m", "app.server"],
                ["/sbin/tini", "--", "python", "-m", "app.server"],
            ):
                raise RuntimeError(f"{role}: ineffective server command")
            wait_ready(cid, ["python", "-c",
                             'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8000/health/db", timeout=2)'])
            docker("exec", cid, "python", "-c", PROBE, role)
            docker("exec", cid, "python", "-c", "import sys; assert sys.version_info[:2] == (3, 13)")
            services[role] = cid
            print(f"{role}: image, route, static asset and startup contracts passed")
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor() as pool:
            list(pool.map(lambda cid: docker("stop", "-t", "120", cid, timeout=130), [redis, *services.values()]))
        print(f"Concurrent Redis/backend stop wall time: {time.monotonic() - started:.3f}s")
        for role, cid in services.items():
            state = json.loads(docker("inspect", cid))[0]["State"]
            logs = subprocess.run(["docker", "logs", cid], text=True, capture_output=True, check=True, timeout=10)
            output = logs.stdout + logs.stderr
            if (state["ExitCode"] not in (0, 143) or "Application shutdown complete." not in output
                    or "Traceback" in output):
                raise RuntimeError(f"{role}: graceful shutdown contract failed")


def mysql_migrations():
    # The migration suite validates the pinned revision in a new, empty schema.
    image = "mysql:8.0"
    project = "davarna-shutdown-mysql-" + uuid.uuid4().hex[:12]
    with ExitStack() as stack:
        network = docker("network", "create", "--internal", project).strip()
        stack.callback(docker, "network", "rm", network)
        cid = start(stack, network, image, "--network-alias", "davarna-mysql",
                    *env_args({"MYSQL_ROOT_PASSWORD": "staging-only", "MYSQL_DATABASE": "davarna_fresh_release_regression",
                               "MYSQL_USER": "regression", "MYSQL_PASSWORD": "staging-only"}),
                    command=["--log-bin-trust-function-creators=ON"])
        wait_ready(cid, ["mysql", "--protocol=TCP", "-h127.0.0.1", "-uregression", "-pstaging-only", "-e", "SELECT 1"], 120)
        docker("run", "--rm", "--pull=never", "--network", network,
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
    parser.add_argument("--candidates", type=Path, help="build-only candidate manifest")
    args = parser.parse_args()
    if not (args.build_test_image or args.test is not None or args.mysql_migrations or args.candidates):
        parser.error("select an isolated validation step")
    if args.build_test_image:
        build_tests()
    if args.test is not None:
        suite(args.test, args.source_root.resolve())
    if args.mysql_migrations:
        mysql_migrations()
    if args.candidates:
        candidates(args.candidates)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            print(exc.stderr)
        raise SystemExit(exc.returncode) from None
