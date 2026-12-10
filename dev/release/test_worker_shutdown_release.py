from __future__ import annotations

import importlib.util
import json
import shutil
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name("build-worker-shutdown-candidates.py")
SPEC = importlib.util.spec_from_file_location("shutdown_release", SCRIPT)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)

OLD_CMD = ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
BASE = "dabarna-backend:pr72-core-8a843d57dbf9"
CANDIDATE = "dabarna-backend:worker-shutdown-core-0123456789ab"


@pytest.mark.parametrize("overlap", [False, True])
def test_three_way_overlay_preserves_deployed_edits_and_rejects_conflict(tmp_path, monkeypatch, overlap):
    if not shutil.which("git"):
        pytest.skip("requires Git merge-file")
    module = "app/main.py"
    deployed = tmp_path / "deployed" / module
    deployed.parent.mkdir(parents=True)
    deployed_text = b"router = 'core-only'\n\n\nserver = 'old'\n"
    if overlap:
        deployed_text = deployed_text.replace(b"'old'", b"'different'")
    deployed.write_bytes(deployed_text)
    before = b"router = 'all'\n\n\nserver = 'old'\n"
    after = before.replace(b"'old'", b"'new'")
    monkeypatch.setattr(release, "run", lambda *args: before if release.REVIEW_BASE in args[-1] else after)
    if overlap:
        with pytest.raises(RuntimeError, match="manual review"):
            release.merge_overlay("commit", tmp_path, module)
    else:
        release.merge_overlay("commit", tmp_path, module)
        assert (tmp_path / "overlay" / module).read_bytes() == deployed_text.replace(b"'old'", b"'new'")


def test_effective_compose_must_activate_entrypoint(monkeypatch, tmp_path):
    old = {"services": {"backend": {"image": BASE, "command": OLD_CMD}}}
    # A lingering command override defeats the candidate image CMD.
    new = {"services": {"backend": {"image": CANDIDATE, "command": OLD_CMD, "stop_grace_period": "2m0s"}}}
    monkeypatch.setattr(release, "compose", lambda path, *override: new if override else old)
    with pytest.raises(RuntimeError, match="wrong effective command"):
        release.validate_compose(Path("synthetic.json"), "backend", BASE, CANDIDATE,
                                 {"Cmd": OLD_CMD}, {"Cmd": release.START}, tmp_path / "override.json")


def test_effective_player_listener_is_rejected(monkeypatch, tmp_path):
    player = ["python", "-m", "uvicorn", "player_entry:app", "--lifespan", "off",
              "--host", "0.0.0.0", "--port", "8000"]
    before = {"services": {"backend": {"image": BASE, "command": player}}}
    monkeypatch.setattr(release, "compose", lambda *_: before)
    with pytest.raises(RuntimeError, match="NODE2 Core listener"):
        release.validate_compose(Path("synthetic.json"), "backend", BASE, CANDIDATE,
                                 {"Cmd": OLD_CMD}, {"Cmd": release.START}, tmp_path / "override.json")
    assert not (tmp_path / "override.json").exists()


def test_actual_compose_override_keeps_environment_and_network(tmp_path):
    if not shutil.which("docker"):
        pytest.skip("requires Docker Compose CLI")
    path = tmp_path / "reviewed.json"
    override = tmp_path / "override.json"
    path.write_text(json.dumps({
        "name": "isolated-compose-resolution-test",
        "services": {"backend": {"image": BASE, "command": OLD_CMD, "restart": "unless-stopped",
                                 "environment": {"REDIS_URL": "redis://example.invalid:6379/0",
                                                 "DOLLAR_FIXTURE": "test$$literal"},
                                 "networks": ["existing"]}},
        "networks": {"existing": {"external": True, "name": "fixture-external"}},
    }), encoding="utf-8")
    release.validate_compose(path, "backend", BASE, CANDIDATE, {"Cmd": OLD_CMD}, {"Cmd": release.START}, override)
    resolved = release.compose(path, override)["services"]["backend"]
    assert resolved["command"] == ["python", "-m", "app.server"]
    assert resolved["environment"] == release.compose(path)["services"]["backend"]["environment"]
