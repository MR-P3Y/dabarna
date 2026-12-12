#!/usr/bin/env python3
"""Read-only comparison of future never-started PR77 candidates to live originals."""
import argparse
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("pr77_stage", Path(__file__).with_name("stage-pr77-controlled.py"))
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)

OPTIONAL_EMPTY = {"CapAdd", "CapDrop", "SecurityOpt", "Devices", "DeviceRequests", "GroupAdd", "ExtraHosts",
                  "Dns", "DnsOptions", "DnsSearch", "BlkioWeightDevice", "Ulimits"}


def labels(config):
    return {key: value for key, value in (config.get("Labels") or {}).items()
            if not key.startswith("com.docker.compose.")}


def verify(role, original, candidate, record):
    require = stage.require
    require(original["Id"] == record["original_id"] and original["Image"] == record["base_id"],
            f"{role}: original identity mismatch")
    require(candidate["Id"] != original["Id"] and candidate["Image"] == record["image_id"],
            f"{role}: candidate identity mismatch")
    require(candidate["State"]["Status"] == "created" and candidate["State"]["StartedAt"].startswith("0001-01-01"),
            f"{role}: candidate was already started")
    require([candidate["Path"], *candidate["Args"]] == [original["Path"], *original["Args"]],
            f"{role}: effective executable or arguments drifted")
    old, new = original["Config"], candidate["Config"]
    for field in sorted(old.keys() | new.keys()):
        if field in {"Image", "Hostname", "Env", "Labels"}:
            continue
        require(old.get(field) == new.get(field), f"{role}: Config.{field} differs")
    explicit = old.get("Hostname") if old.get("Hostname") != original["Id"][:12] else candidate["Id"][:12]
    require(new.get("Hostname") == explicit, f"{role}: hostname drift")
    require(stage.environment(old["Env"]) == stage.environment(new["Env"]), f"{role}: env drift")
    require(labels(old) == labels(new), f"{role}: application labels drift")
    require(new["Labels"].get("com.docker.compose.service") == record["service"], f"{role}: wrong Compose service")
    require(stage.mounts(original) == stage.mounts(candidate), f"{role}: runtime mounts differ")
    a_host, b_host = original["HostConfig"], candidate["HostConfig"]
    require(b_host["RestartPolicy"] == {"Name": "no", "MaximumRetryCount": 0},
            f"{role}: candidate must remain unable to restart automatically")
    for field in sorted(a_host.keys() | b_host.keys()):
        if field == "RestartPolicy":
            continue
        a, b = a_host.get(field), b_host.get(field)
        if field == "OomKillDisable" and a in (None, False) and b in (None, False):
            continue
        if field in OPTIONAL_EMPTY and (a, b) in ((None, []), ([], None)):
            continue
        require(a == b, f"{role}: HostConfig.{field} differs")
    networks = original["NetworkSettings"]["Networks"]
    proposed = candidate["NetworkSettings"]["Networks"]
    require(networks.keys() == proposed.keys(), f"{role}: network membership differs")
    for name in networks:
        a, b = networks[name], proposed[name]
        # Docker resolves the endpoint ID when the new container starts.
        network_id = b.get("NetworkID") or stage.docker("network", "inspect", "--format", "{{.Id}}", name).decode().strip()
        require(a.get("NetworkID") == network_id and a.get("IPAMConfig") == b.get("IPAMConfig"),
                f"{role}: network identity or static address differs")
        old_aliases, new_aliases = set(a.get("Aliases") or []), set(b.get("Aliases") or [])
        temp_name = candidate["Name"].lstrip("/")
        require(old_aliases <= new_aliases <= old_aliases | {temp_name}, f"{role}: endpoint aliases differ")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    for role in stage.ROLES:
        parser.add_argument(f"--{role}", required=True, help="full never-started candidate container ID")
    args = parser.parse_args()
    require = stage.require
    manifest = json.loads(args.manifest.read_text())
    require(manifest["ref"] == stage.run("git", "rev-parse", "HEAD").decode().strip(), "release manifest ref changed")
    stage.run("git", "diff-index", "--quiet", "HEAD", "--")
    require(stage.cold_inventory() == manifest["cold_manifest_sha256"], "cold rollback inventory changed")
    require(set(manifest["roles"]) == set(stage.ROLES), "incomplete staging manifest")
    require(stage.sha(Path(stage.qa.PLAYER_SOURCE).read_bytes()) == stage.PLAYER_ENTRY_SHA,
            "Player entrypoint source changed")
    for role, record in manifest["roles"].items():
        require(record["base_id"] == stage.ROLES[role][2], f"{role}: incorrect pinned base")
        folder = args.manifest.parent
        original_file = folder / f"{role}-original.json"
        for file, digest in ((original_file, record["snapshot_sha256"]), (Path(record["compose"]), record["compose_sha256"]),
                             (folder / f"{role}-image.json", record["override_sha256"]),
                             (folder / f"{role}-never-started.json", record["preview_sha256"])):
            require(stage.sha(file.read_bytes()) == digest, f"{role}: reviewed input changed")
        saved = json.loads(original_file.read_text())
        current = stage.inspect(stage.ROLES[role][0])
        for key in ("Id", "Image", "Config", "HostConfig", "Mounts"):
            require(current[key] == saved[key], f"{role}: live original drift")
        require(current["State"]["Running"] and current["State"]["StartedAt"] == saved["State"]["StartedAt"],
                f"{role}: original restarted or stopped")
        cid = getattr(args, role)
        candidate = stage.inspect(cid)
        require(candidate["Id"] == cid, f"{role}: supply the full candidate ID")
        verify(role, current, candidate, record)
        print(f"{role}: verified never-started runtime contract")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
