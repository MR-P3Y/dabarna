from copy import deepcopy
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("verify", Path(__file__).with_name("verify-pr77-cutover.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def containers():
    old = {"Id": "a" * 64, "Image": "sha256:old", "Name": "/davarna",
           "Path": "python", "Args": ["-m", "app.server"],
           "Config": {"User": "65534:65534", "Hostname": "a" * 12,
                      "Env": ["A=fixture"], "Labels": {"com.docker.compose.service": "backend"}},
           "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}, "OomKillDisable": None,
                          "SecurityOpt": ["no-new-privileges"]},
           "Mounts": [{"Type": "bind", "Source": "/reviewed/file", "Destination": "/app/file", "RW": False}],
           "NetworkSettings": {"Networks": {"fixture": {"NetworkID": "fixture",
                                                        "Aliases": ["davarna", "backend"]}}}}
    candidate = deepcopy(old)
    candidate.update(Id="b" * 64, Image="sha256:new", Name="/davarna-pr77-candidate",
                     State={"Status": "created", "StartedAt": "0001-01-01T00:00:00Z"})
    candidate["Config"]["Hostname"] = "b" * 12
    candidate["HostConfig"].update(RestartPolicy={"Name": "no", "MaximumRetryCount": 0}, OomKillDisable=False)
    candidate["NetworkSettings"]["Networks"]["fixture"]["Aliases"].append("davarna-pr77-candidate")
    return old, candidate, {"original_id": old["Id"], "base_id": old["Image"],
                            "image_id": candidate["Image"], "service": "backend"}


def test_verified_runtime_accepts_only_expected_serialization_changes():
    check.verify("core", *containers())


@pytest.mark.parametrize("section,key,value", [
    ("Config", "User", "root"),
    ("Config", "Env", ["A=wrong"]),
    ("HostConfig", "SecurityOpt", []),
    ("HostConfig", "RestartPolicy", {"Name": "always", "MaximumRetryCount": 0}),
    ("State", "StartedAt", "2026-12-12T00:00:00Z"),
])
def test_runtime_guard_refuses_candidate_drift(section, key, value):
    old, candidate, record = containers()
    candidate[section][key] = value
    with pytest.raises(RuntimeError):
        check.verify("core", old, candidate, record)


def test_never_started_network_resolves_to_existing_live_network(monkeypatch):
    old, candidate, record = containers()
    candidate["NetworkSettings"]["Networks"]["fixture"]["NetworkID"] = ""
    monkeypatch.setattr(check.stage, "docker", lambda *args: b"fixture\n")
    check.verify("core", old, candidate, record)
    monkeypatch.setattr(check.stage, "docker", lambda *args: b"wrong-network\n")
    with pytest.raises(RuntimeError, match="network identity"):
        check.verify("core", old, candidate, record)
