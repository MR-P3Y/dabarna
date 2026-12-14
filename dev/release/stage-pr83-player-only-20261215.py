#!/usr/bin/env python3
"""Stage a never-started PR83 Player container from the exact live PR79 Compose contract.

ZERO production cutover. No API/Bot/MySQL restarts, no payments or DB writes.
Fail closed on any runtime drift; no automatic cleanup of evidence on failure.
"""
from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import re
import json
import os
import subprocess
from pathlib import Path

SOURCE = "9031a2e7a18298941e15c1ba5bd35153302db085"
PR77 = Path("/root/pr77-stage.SzlqXc/review-final/manifest.json")
PREPARED = Path("/root/pr83-player-prepared-9031a2e7a182.json")
OLD_JOURNAL = Path("/root/davarna-pr79-player-release-1f00c56d114b/cutover.json")
WORK = Path("/root/davarna-pr83-player-release-9031a2e7a182")
STAGED = WORK / "stage.json"
NAME = "davarna-player-ui-pr70"
TEMP = "davarna-player-ui-pr70-pr83-stage-9031a2e"
PROJECT = "davarna-pr83-player-9031a2e"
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
    require(path.is_file() and not path.is_symlink() and path.stat().st_uid == 0, "required private release file invalid: " + path.name)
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


# Reuse the previously deployed PR79 provenance checker without invoking its CLI.
spec = importlib.util.spec_from_file_location(
    "prior_cutover", Path(__file__).with_name("cutover-pr79-player-only-20261214.py"))
prior = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)


def previous_release(prepared):
    old, stage_sha = prior.load_stage()
    raw = read_private(OLD_JOURNAL)
    journal = json.loads(raw)
    require(journal["phase"] == "DEPLOYED" and journal["stage_sha"] == stage_sha
            and prepared["prior_stage_sha256"] == stage_sha
            and prepared["old_player_container_id"] == old["candidate_container_id"]
            and prepared["old_player_image_id"] == old["candidate_image_id"],
            "PR79 release provenance mismatch")
    return old, sha(raw)


def main():
    os.umask(0o077)
    require(os.geteuid() == 0, "root only")
    require(os.getenv("DAVARNA_PR83_STAGE_APPROVAL") == "CREATE_NEVER_STARTED_PLAYER_ONLY",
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
                "PR83 manifest source/status drift")
        require(set(m["asset_hashes"]) == {prior.PREFIX + x for x in ASSETS}
                and all(re.fullmatch(r"[a-f0-9]{64}", h) for h in m["asset_hashes"].values()),
                "invalid candidate asset hash manifest")
        require(m["candidate_tag"] == "dabarna-backend:pr83-player-" + SOURCE[:12], "candidate tag drift")
        candidate_img = json.loads(dock("image", "inspect", m["candidate_tag"]))[0]
        require(candidate_img["Id"] == m["candidate_image_id"], "candidate image drift")
        original = ins(NAME)
        require(original["Id"] == m["old_player_container_id"] and
                original["Image"] == m["old_player_image_id"], "live PR79 Player drift")
        require(original["State"]["Running"] and
                original["State"].get("Health", {}).get("Status") == "healthy",
                "live Player unhealthy")
        old_release, prior_journal_sha = previous_release(m)
        require(prior.asset_hashes(original["Id"]) == old_release["asset_hashes"], "live PR79 asset drift")
        prior.routes()
        prior.served(old_release["asset_hashes"])
        protected = {name: {
            "id": ins(name)["Id"], "image": ins(name)["Image"],
            "started": ins(name)["State"]["StartedAt"],
        } for name in OTHER}
        for name in OTHER:
            require(ins(name)["State"]["Running"] and
                    ins(name)["State"].get("Health", {}).get("Status") == "healthy",
                    "protected service unhealthy: " + name)
        build_inventory = {name: [item["id"], item["image"], item["started"]]
                           for name, item in protected.items()}
        build_inventory[NAME] = [original["Id"], original["Image"], original["State"]["StartedAt"]]
        require(build_inventory == m["protected"], "runtime changed since approved build")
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
        require(prior.asset_hashes(cand["Id"]) == m["asset_hashes"], "staged asset hash mismatch")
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
            "prior_journal_sha256": prior_journal_sha,
        }
        STAGED.write_text(json.dumps(record, ensure_ascii=False, indent=2))
        os.chmod(STAGED, 0o600)
        print("PASS: verified old PR79 Player and protected four service identities")
        print("PASS: never-started PR83 Player matches command/env/mounts/ports/networks")
        print("PASS: exact source image and five asset hashes are pinned")
        print("===== PR83 PLAYER CANDIDATE STAGED, NEVER STARTED =====")
        print("JOURNAL=" + str(STAGED))
        print("CANDIDATE=" + TEMP)
        print("PRODUCTION_CHANGED=false")
        print("NEXT=separate reviewed production cutover and rollback script")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("STOPPED: " + (str(exc) if type(exc) is RuntimeError else type(exc).__name__))
        raise SystemExit(1)
