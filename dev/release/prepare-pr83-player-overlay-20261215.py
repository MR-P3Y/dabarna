#!/usr/bin/env python3
"""Build a PR80–83 Player overlay, without deploying or starting an application."""
from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
import importlib.util

REPO = Path("/opt/davarna-v2")
BASE = "ca40e29e105770903af7ca7ad2a7a758ea51b703"
SOURCE = "9031a2e7a18298941e15c1ba5bd35153302db085"
TAG = "dabarna-backend:pr83-player-" + SOURCE[:12]
MANIFEST = Path("/root/pr83-player-prepared-" + SOURCE[:12] + ".json")
spec = importlib.util.spec_from_file_location("prior_cutover", Path(__file__).with_name("cutover-pr79-player-only-20261214.py"))
prior = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)
require, dock, ins = prior.require, prior.dock, prior.ins
ASSETS = prior.stage.ASSETS
SOURCES = {"backend/app/static/mini/" + n for n in ASSETS}
EXPECTED = SOURCES | {".github/workflows/pr79-mini-qa.yml", "dev/qa/card-stability-browser.mjs"}

def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args], timeout=60)

def image(name):
    return json.loads(dock("image", "inspect", name))[0]

def isolated(tag, entry, *args):
    return dock("run", "--rm", "--pull=never", "--network=none", "--read-only",
                "--cap-drop", "ALL", "--no-healthcheck", "--entrypoint", entry, tag, *args)

def snapshot():
    result = {}
    for name in (prior.LIVE, *prior.stage.OTHER):
        x = ins(name)
        require(prior.healthy(x), "service unhealthy: " + name)
        result[name] = (x["Id"], x["Image"], x["State"]["StartedAt"])
    return result

def main():
    os.umask(0o077)
    require(os.geteuid() == 0, "root only")
    require(os.getenv("DAVARNA_PR83_BUILD_APPROVAL") == "BUILD_EXACT_PR83_PLAYER_ONLY_NO_DEPLOY", "explicit build-only approval required")
    with open("/root/davarna-release.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        git("merge-base", "--is-ancestor", BASE, SOURCE)
        changed = set(git("diff", "--name-only", BASE, SOURCE).decode().splitlines())
        require(changed == EXPECTED, "release diff outside exact reviewed scope")
        require(not MANIFEST.exists(), "candidate manifest already exists")
        require(TAG not in dock("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").decode().splitlines(), "candidate image tag already exists")
        m, stage_sha = prior.load_stage()
        j = json.loads(prior.private(prior.JOURNAL))
        require(j["phase"] == "DEPLOYED" and j["stage_sha"] == stage_sha, "PR79 cutover journal mismatch")
        current = ins(prior.LIVE)
        before = snapshot()
        require(current["Id"] == m["candidate_container_id"] and current["Image"] == m["candidate_image_id"], "live Player is not exact PR79")
        old_hashes = prior.asset_hashes(current["Id"])
        require(old_hashes == m["asset_hashes"], "live PR79 asset drift")
        prior.routes()
        prior.served(old_hashes)
        for mount in current["Mounts"]:
            dest = str(mount["Destination"]).rstrip("/")
            require(not (dest == "/app/app/static/mini" or dest.startswith("/app/app/static/mini/") or "/app/app/static/mini".startswith(dest + "/") or dest == ""), "mount shadows asset path")
        base_tag = current["Config"]["Image"]
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@-]*", base_tag) and image(base_tag)["Id"] == current["Image"], "base tag drift")
        base_image = image(base_tag)
        with tempfile.TemporaryDirectory(prefix="pr83-player-") as directory:
            work = Path(directory)
            lines = ["FROM " + base_tag]
            hashes = {}
            for i, name in enumerate(ASSETS):
                path = prior.PREFIX + name
                source = "backend/app/static/mini/" + name
                old = isolated(base_tag, "cat", path)
                require(prior.digest(old) == old_hashes[path], "base image/live asset differs: " + name)
                require(old == git("show", BASE + ":" + source), "PR79 live asset differs from tracked source: " + name)
                new = git("show", SOURCE + ":" + source)
                if name.endswith(".html"):
                    require(new.count(b"cards-sync=1") == 2, "cache marker missing: " + name)
                if name.endswith(".js"):
                    require(all(marker in new for marker in (b"focusEligible", b"showAdminWorkspace", b"setCardsSyncStatus", b"pendingBankDeposit", b"pendingWithdrawRequest")), "feature or safety marker missing: " + name)
                meta = isolated(base_tag, "stat", "-c", "%u:%g %a", path).decode().strip()
                require(re.fullmatch(r"[0-9]+:[0-9]+ [0-7]{3,4}", meta), "asset metadata invalid")
                owner, mode = meta.split()
                (work / str(i)).write_bytes(new)
                hashes[path] = prior.digest(new)
                lines.append(f"COPY --chown={owner} --chmod=0{mode} {i} {path}")
            (work / "Dockerfile").write_text("\n".join(lines) + "\n")
            require(snapshot() == before and image(base_tag)["Id"] == current["Image"], "runtime drift before build")
            dock("build", "--pull=false", "--network=none", "-t", TAG, str(work))
            built = image(TAG)
            layers = base_image["RootFS"]["Layers"]
            require(built["Id"] != current["Image"] and built["RootFS"]["Layers"][:len(layers)] == layers, "candidate not layered on live PR79")
            for path, digest in hashes.items():
                require(prior.digest(isolated(TAG, "cat", path)) == digest, "candidate hash mismatch: " + path)
                print("PASS: " + path, flush=True)
        require(snapshot() == before, "production service drift during build")
        require(prior.asset_hashes(current["Id"]) == old_hashes, "live assets changed")
        prior.routes()
        prior.served(old_hashes)
        record = {"status":"NON_DEPLOYED", "source_ref":SOURCE, "old_player_container_id":current["Id"],
                  "old_player_image_id":current["Image"], "candidate_tag":TAG, "candidate_image_id":built["Id"],
                  "asset_hashes":hashes, "prior_stage_sha256":stage_sha, "protected":before}
        with MANIFEST.open("x") as f:
            json.dump(record, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        print("PR83_BUILD_ONLY=PASS\nSOURCE=" + SOURCE + "\nCANDIDATE=" + TAG + "\nMANIFEST=" + str(MANIFEST))
        print("PRODUCTION_CHANGED=false\nNEXT=separate never-started stage and cutover")

if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print("STOPPED: " + (str(e) if type(e) is RuntimeError else type(e).__name__))
        raise SystemExit(1)
