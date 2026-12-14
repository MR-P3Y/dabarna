#!/usr/bin/env python3
"""Stage a never-started PR79 Player container from the exact live PR78 Compose contract.

ZERO production cutover. No API/Bot/MySQL restarts, no payments or DB writes.
Fail closed on any runtime drift; no automatic cleanup of evidence on failure.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
from pathlib import Path

SOURCE = "1f00c56d114b865a0d8683173aa74e9b1afda2b9"
PR77 = Path("/root/pr77-stage.SzlqXc/review-final/manifest.json")
PREPARED = Path("/root/pr79-player-prepared-1f00c56d114b.json")
OLD_JOURNAL = Path("/root/davarna-live-tourna-547fe7bab4c9/cutover.json")
WORK = Path("/root/davarna-pr79-player-release-1f00c56d114b")
STAGED = WORK / "stage.json"
NAME = "davarna-player-ui-pr70"
TEMP = "davarna-player-ui-pr70-pr79-stage-1f00c56d"
PROJECT = "davarna-pr79-player-1f00c56d"
OTHER = ("davarna-backend", "davarna-bot", "davarna-mysql", "davarna-redis")
ASSETS = ("app.js", "app.en.js", "index.html", "en.html", "styles.css")


def require(ok, message):
    if not ok:
        raise RuntimeError("BLOCKED: " + message)


def run(*args, sensitive=False):
    # Never echo Compose config or Docker environment (includes secrets).
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=100, check=False)
    if proc.returncode:
        # Docker errors sometimes embed environment variables; never print them automatically.
        raise RuntimeError("BLOCKED: command failed: " + args[0] + " " + args[1] +
                           " (exit " + str(proc.returncode) + "); inspect privately")
    return proc.stdout


def dock(*args):
    return run("docker", *args)


def ins(container):
    return json.loads(dock("inspect", container))[0]


def sha(b):
    return hashlib.sha256(b).hexdigest()


def read_private(path):
    require(path.is_file() and path.is_file(), "required release file missing: " + path.name)
    require(path.stat().st_mode & 0o077 == 0, "private journal permissions too permissive")
    return path.read_bytes()


def mounts(obj):
    return sorted((m["Type"], m["Source"], m["Destination"], not m["RW"],
                   m.get("Propagation") or "rprivate") for m in obj["Mounts"])


def env(obj):
    return dict(item.split("=", 1) for item in obj["Config"]["Env"])


def labels(obj):
    return {k: v for k, v in (obj["Config"].get("Labels") or {}).items()
            if not k.startswith("com.docker.compose.")}


def assert_compatible(old, cand, image_id, service):
    require(cand["Id"] != old["Id"] and cand["Image"] == image_id, "candidate image or identity drift")
    require(cand["State"]["Status"] == "created" and not cand["State"]["Running"],
            "candidate must never have started")
    require(str(cand["State"]["StartedAt"]).startswith("0001-01-01"), "candidate was previously started")
    require([cand["Path"], *cand["Args"]] == [old["Path"], *old["Args"]], "entrypoint/command drift")
    require(env(old) == env(cand), "runtime environment drift")
    require(mounts(old) == mounts(cand), "runtime mounts drift")
    require(labels(old) == labels(cand), "app labels drift")
    require(cand["Config"]["Labels"].get("com.docker.compose.service") == service,
            "compose service differs")
    for key in old["Config"].keys() | cand["Config"].keys():
        if key in ("Image", "Hostname", "Env", "Labels"):
            continue
        require(old["Config"].get(key) == cand["Config"].get(key), "container Config." + key + " drift")
    old_host, new_host = old["HostConfig"], cand["HostConfig"]
    require(new_host["RestartPolicy"]["Name"] == "no", "candidate restart policy must be no")
    optional = {"CapAdd", "CapDrop", "SecurityOpt", "Devices", "DeviceRequests",
                "GroupAdd", "ExtraHosts", "Dns", "DnsOptions", "DnsSearch", "BlkioWeightDevice", "Ulimits"}
    for key in old_host.keys() | new_host.keys():
        if key == "RestartPolicy":
            continue
        a, b = old_host.get(key), new_host.get(key)
        if key == "OomKillDisable" and a in (None, False) and b in (None, False):
            continue
        if key in optional and {str(a), str(b)} == {"None", "[]"}:
            continue
        require(a == b, "container HostConfig." + key + " drift")
    old_net, new_net = old["NetworkSettings"]["Networks"], cand["NetworkSettings"]["Networks"]
    require(set(old_net) == set(new_net), "network memberships drift")
    for network in old_net:
        o, n = old_net[network], new_net[network]
        actual_net = n.get("NetworkID") or dock(
            "network", "inspect", "-f", "{{.Id}}", network).decode().strip()
        require(o.get("NetworkID") == actual_net and o.get("IPAMConfig") == n.get("IPAMConfig"),
                "network ID/static IP drift")
        original_aliases = set(o.get("Aliases") or [])
        new_aliases = set(n.get("Aliases") or [])
        require(original_aliases <= new_aliases <= original_aliases | {TEMP},
                "network aliases drift")


def main():
    os.umask(0o077)
    require(os.geteuid() == 0, "root only")
    require(os.getenv("DAVARNA_PR79_STAGE_APPROVAL") == "CREATE_NEVER_STARTED_PLAYER_ONLY",
            "explicit nondeployed stage approval required")
    with open("/root/davarna-release.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not WORK.exists(), "stage dir already exists; inspect existing stage before retry")
        require(not run("docker", "ps", "-aq", "--filter", "name=^/" + TEMP + "$").strip(),
                "candidate name already present")
        require(not dock("ps", "-aq", "--filter", "label=com.docker.compose.project=" + PROJECT).strip(),
                "staging Compose project already present")
        m = json.loads(read_private(PREPARED))
        require(m["source_ref"] == SOURCE and m["status"] == "NON_DEPLOYED",
                "PR79 manifest source/status drift")
        require(len(m["asset_hashes"]) == 5 and all(
            "/app/app/static/mini/" + x in m["asset_hashes"] for x in ASSETS
        ), "incomplete asset hash manifest")
        candidate_img = json.loads(dock("image", "inspect", m["candidate_tag"]))[0]
        require(candidate_img["Id"] == m["candidate_image_id"], "candidate image drift")
        original = ins(NAME)
        require(original["Id"] == m["old_player_container_id"] and
                original["Image"] == m["old_player_image_id"], "live PR78 Player drift")
        require(original["State"]["Running"] and
                original["State"].get("Health", {}).get("Status") == "healthy",
                "live Player unhealthy")
        old_release = json.loads(read_private(OLD_JOURNAL))
        require(old_release["phase"] == "DEPLOYED" and
                old_release["ref"] == "547fe7bab4c92491cd05b9caa7b69ea58511ac3f" and
                old_release["targets"]["player"]["new"] == original["Id"] and
                old_release["targets"]["player"]["image"] == original["Image"],
                "PR78 deployed journal drift")
        protected = {name: {
            "id": ins(name)["Id"], "image": ins(name)["Image"],
            "started": ins(name)["State"]["StartedAt"],
        } for name in OTHER}
        for name in OTHER:
            require(ins(name)["State"]["Running"] and
                    ins(name)["State"].get("Health", {}).get("Status") == "healthy",
                    "protected service unhealthy: " + name)
        pr77 = json.loads(read_private(PR77))
        player = pr77["roles"]["player"]
        source_compose = Path(player["compose"])
        preview = PR77.parent / "player-never-started.json"
        require(sha(read_private(source_compose)) == player["compose_sha256"],
                "original reviewed Compose template was modified")
        require(sha(read_private(preview)) == player["preview_sha256"],
                "original reviewed Compose preview was modified")
        preview_config = json.loads(preview.read_text())
        require(len(preview_config["services"]) == 1, "not a single-service Player Compose")
        service = player["service"]
        require(service in preview_config["services"], "unexpected Player service")
        # No credentials are emitted. Preserve all Compose properties except image,
        # container name, and aliases (identical to PR78 creation method).
        base = json.loads(run("docker", "compose", "--env-file", "/dev/null",
                              "-f", str(source_compose), "-f", str(preview),
                              "config", "--format", "json"))
        require(set(base["services"]) == {service}, "Compose targets more than Player")
        endpoints = original["NetworkSettings"]["Networks"]
        aliases = {
            key: {"aliases": endpoints[value["name"]].get("Aliases") or []}
            for key, value in base.get("networks", {}).items()
        }
        require(len(aliases) == len(endpoints), "unexpected Docker network count")
        require(all(v.get("external") is True for v in base["networks"].values()),
                "new or nonexternal network disallowed")
        override = preview_config
        override["services"][service].update({
            "image": m["candidate_tag"], "container_name": TEMP,
            "networks": aliases,
        })
        WORK.mkdir(mode=0o700)
        override_path = WORK / "override.json"
        override_path.write_text(json.dumps(override))
        os.chmod(override_path, 0o600)
        resolved = json.loads(run("docker", "compose", "--env-file", "/dev/null",
                                  "-f", str(source_compose), "-f", str(override_path),
                                  "config", "--format", "json"))
        require(set(resolved["services"]) == {service}, "overlay adds services")
        require(all(v.get("external") is True for v in resolved["networks"].values()),
                "overlay adds nonexternal networks")
        require("build" not in resolved["services"][service], "unexpected image build")
        require(str(resolved["services"][service]["image"]).endswith(m["candidate_tag"]),
                "overlay candidate image mismatch")
        # Docker Compose CREATE only, never start. No service is stopped.
        run("docker", "compose", "--env-file", "/dev/null", "-p", PROJECT,
            "-f", str(source_compose), "-f", str(override_path),
            "create", "--no-build", "--pull", "never", service, sensitive=True)
        cand = ins(TEMP)
        assert_compatible(original, cand, candidate_img["Id"], service)
        require(all(ins(name)["Id"] == item["id"] and
                    ins(name)["State"]["StartedAt"] == item["started"]
                    for name, item in protected.items()), "a protected service changed")
        require(ins(NAME)["Id"] == original["Id"] and
                ins(NAME)["State"]["StartedAt"] == original["State"]["StartedAt"],
                "live Player changed during preparation")
        record = {
            "phase": "STAGED", "source": SOURCE, "candidate_image_id": candidate_img["Id"],
            "candidate_image_tag": m["candidate_tag"], "candidate_container_id": cand["Id"],
            "candidate_name": TEMP, "old_container_id": original["Id"],
            "old_image_id": original["Image"], "old_name": NAME,
            "old_started": original["State"]["StartedAt"],
            "restart": original["HostConfig"]["RestartPolicy"],
            "protected": protected, "asset_hashes": m["asset_hashes"],
            "source_compose": str(source_compose), "override": str(override_path),
            "project": PROJECT, "service": service,
            "release_manifest_sha256": sha(read_private(PREPARED)),
        }
        STAGED.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        os.chmod(STAGED, 0o600)
        print("PASS: verified old PR78 Player and protected four service identities")
        print("PASS: never-started PR79 Player matches command/env/mounts/ports/networks")
        print("PASS: exact source image and five asset hashes are pinned")
        print("===== PR79 PLAYER CANDIDATE STAGED, NEVER STARTED =====")
        print("JOURNAL=" + str(STAGED))
        print("CANDIDATE=" + TEMP)
        print("PRODUCTION_CHANGED=false")
        print("NEXT=separate reviewed production cutover and rollback script")


if __name__ == "__main__":
    main()
