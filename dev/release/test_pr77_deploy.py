"""Exercise the cutover state machine using Docker and DB fixtures."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("deploy", Path(__file__).with_name("deploy-pr77-controlled.py"))
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.fixture
def host(monkeypatch, tmp_path):
    files = tmp_path / "manifest.json"
    files.write_text("{}")
    work = tmp_path / "journal"
    monkeypatch.setattr(release, "MANIFEST", files)
    monkeypatch.setattr(release, "WORK", work)
    manifest = {"roles": {}}
    containers = {}
    events = []
    state = {"revision": release.OLD_REV, "error": None, "schema_verified": False}
    for role in release.ORDER:
        name = f"original-{role}"
        image = "sha256:" + ("1" if role == "core" else "2") * 64
        old = {"Id": role, "Name": "/" + name, "Image": f"base-{role}",
               "State": {"Running": True},
               "HostConfig": {"RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0}},
               "NetworkSettings": {"Networks": {release.NETWORK: {"NetworkID": "fixture", "Aliases": [name]}}}}
        containers[role] = old
        manifest["roles"][role] = {"image_id": image, "base_id": old["Image"], "service": role}
        (tmp_path / f"{role}-never-started.json").write_text(
            '{"services":{"%s":{"container_name":"%s-pr77-candidate"}}}' % (role, name))
    containers[release.MYSQL] = containers["core"]

    def docker(*args, **kwargs):
        action, *rest = args
        if action == "ps":
            return b""
        target = containers[rest[0] if action != "update" else rest[1]]
        if action == "rename":
            target["Name"] = "/" + rest[1]
        elif action == "start":
            events.append(("start", rest[0]))
            target["State"]["Running"] = True
        elif action == "update":
            target["HostConfig"]["RestartPolicy"]["Name"] = rest[0].split("=")[1]
        return b""

    def prepare(role, target, record, old):
        cid = target["new"] = "new-" + role
        containers[cid] = {"Name": "/" + target["temporary"], "Image": target["image"],
                           "State": {"Running": False},
                           "HostConfig": {"RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}}}

    def stop(cid, role, **kwargs):
        events.append(("stop", cid))
        containers[cid]["State"]["Running"] = False
        containers[cid]["HostConfig"]["RestartPolicy"]["Name"] = "no"

    def ddl(mode, journal, url):
        events.append(("ddl", mode))
        if mode == "upgrade":
            assert not any(containers[role]["State"]["Running"] for role in release.ORDER)
            (work / "ddl/ddl.json").write_text("{}")
            if state["error"] in ("ddl", "unrecoverable"):
                raise RuntimeError("injected partial DDL")
            if state["error"] == "timeout":
                raise subprocess.TimeoutExpired("migration", 1)
            state["revision"] = release.NEW_REV
        elif mode == "verify":
            state["schema_verified"] = True
        elif mode == "restore" and state["error"] == "unrecoverable":
            raise RuntimeError("recovery failed")

    def readiness(cid, role, *args):
        if cid == "new-player" and state["error"] == "player":
            raise RuntimeError("player unhealthy")

    monkeypatch.setattr(release, "original", lambda role, record, **kwargs: containers[role])
    monkeypatch.setattr(release, "inspect", containers.__getitem__)
    monkeypatch.setattr(release, "docker", docker)
    monkeypatch.setattr(release.stage.qa, "inspect_image", lambda image: {"Id": image})
    monkeypatch.setattr(release, "sql", lambda query: [state["revision"]] if "version_num" in query else ["db\tuuid"])
    monkeypatch.setattr(release, "guard", lambda: {"LOW": "5", "MEDIUM": "8", "HIGH": "10"})
    monkeypatch.setattr(release, "protected_rows", lambda: ["protected"])
    monkeypatch.setattr(release, "other_containers", dict)
    monkeypatch.setattr(release, "assert_unchanged", lambda *args: None)
    monkeypatch.setattr(release, "checked_manifest", lambda: manifest)
    monkeypatch.setattr(release, "app_checks", lambda *args, **kwargs: None)
    monkeypatch.setattr(release, "migration", ddl)
    monkeypatch.setattr(release, "candidate_prepare", prepare)
    monkeypatch.setattr(release, "stop", stop)
    monkeypatch.setattr(release, "wait_ready", readiness)
    monkeypatch.setattr(release, "private_file", lambda path: path)
    monkeypatch.setattr(release.signal, "signal", lambda *args: None)
    return manifest, containers, events, state


def test_cutover_quiesces_then_verifies_then_starts(host):
    manifest, containers, events, state = host
    release.deploy(manifest, Path("/unused"))
    assert events == [
        ("ddl", "preflight"), ("stop", "bot"), ("stop", "player"), ("stop", "core"),
        ("ddl", "upgrade"), ("ddl", "verify"), ("start", "new-core"),
        ("start", "new-player"), ("start", "new-bot"),
    ]
    assert state["schema_verified"]
    assert all(not containers[role]["State"]["Running"] for role in release.ORDER)


def test_failed_player_restores_originals_without_schema_downgrade(host):
    manifest, containers, events, state = host
    state["error"] = "player"
    with pytest.raises(RuntimeError, match="player unhealthy"):
        release.deploy(manifest, Path("/unused"))
    assert [(kind, cid) for kind, cid in events if kind == "start"] == [
        ("start", "new-core"), ("start", "new-player"), ("start", "core"), ("start", "player"), ("start", "bot"),
    ]
    assert ("ddl", "restore") not in events
    assert state["revision"] == release.NEW_REV
    assert all(containers[role]["HostConfig"]["RestartPolicy"]["Name"] == "unless-stopped" for role in release.ORDER)


def test_partial_migration_restores_schema_before_starting_any_original(host):
    manifest, _, events, state = host
    state["error"] = "ddl"
    with pytest.raises(RuntimeError, match="partial DDL"):
        release.deploy(manifest, Path("/unused"))
    assert events[events.index(("ddl", "upgrade")) + 1:] == [
        ("stop", "new-bot"), ("stop", "new-player"), ("stop", "new-core"),
        ("ddl", "restore"), ("ddl", "original"), ("start", "core"), ("start", "player"), ("start", "bot"),
    ]


def test_unknown_migration_process_keeps_writers_stopped(host):
    manifest, containers, events, state = host
    state["error"] = "timeout"
    with pytest.raises(subprocess.TimeoutExpired):
        release.deploy(manifest, Path("/unused"))
    assert not any(kind == "start" for kind, _ in events)
    assert '"phase": "MIGRATION_PROCESS_UNCERTAIN"' in (release.WORK / "cutover.json").read_text()
    assert not any(containers[role]["State"]["Running"] for role in release.ORDER)


def test_failed_schema_recovery_leaves_all_writers_stopped(host):
    manifest, containers, events, state = host
    state["error"] = "unrecoverable"
    with pytest.raises(RuntimeError, match="partial DDL"):
        release.deploy(manifest, Path("/unused"))
    assert ("ddl", "restore") in events
    assert not any(kind == "start" for kind, _ in events)
    assert '"phase": "MANUAL_RECOVERY_REQUIRED"' in (release.WORK / "cutover.json").read_text()
    assert not any(containers[role]["State"]["Running"] for role in release.ORDER)


def test_receipt_waiting_is_passive_but_review_and_unknown_deposits_block(monkeypatch):
    clause = next(line for line in release.GUARD.splitlines() if "FROM deposit_requests" in line)
    assert "status IS NULL OR status NOT IN ('AWAITING_RECEIPT','APPROVED','REJECTED')" in clause
    monkeypatch.setattr(release, "sql", lambda _: ["0 0 1 0 0 3 1"])
    with pytest.raises(RuntimeError, match="pending transactions"):
        release.guard()
