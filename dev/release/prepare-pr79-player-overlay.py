#!/usr/bin/env python3
"""PR79 build-only release gate: exact PR78 live Player -> reviewed PR79 overlay.

NEVER deploys, restarts or writes any financial data. Aborts on drift.
Run on NODE2 as root after fetching PR79; explicitly approve build-only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

REPO = Path("/opt/davarna-v2")
PR78 = "d1f29e4426b304f44161da01dd945721ab1212c9"
PR79 = os.getenv("DAVARNA_PR79_REF", "")
EXPECTED = {
    "backend/app/static/mini/app.js",
    "backend/app/static/mini/app.en.js",
    "backend/app/static/mini/index.html",
    "backend/app/static/mini/en.html",
    "backend/app/static/mini/styles.css",
    "dev/qa/simple-wallet-browser.mjs",
    "dev/qa/dashboard-lifecycle-browser.mjs",
    ".github/workflows/pr79-mini-qa.yml",
    "dev/release/prepare-pr79-player-overlay.py",
}
ASSETS = sorted(p for p in EXPECTED if p.startswith("backend/app/static/mini/"))
LIVE_NAME = "davarna-player-ui-pr70"
# PR78 was staged at the audited source ref before its release-tooling commit.
# Check both known, pinned journal names; never guess an arbitrary runtime.
JOURNAL_REFS = (
    "547fe7bab4c92491cd05b9caa7b69ea58511ac3f",
    PR78,
)
LIVE_JOURNALS = tuple(
    Path(f"/root/davarna-live-tourna-{ref[:12]}/cutover.json")
    for ref in JOURNAL_REFS
)
MANIFEST = Path(f"/root/pr79-player-prepared-{PR79[:12]}.json")


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError("BLOCKED: " + message)


def shell(*args: str, cwd: Path | None = None) -> bytes:
    return subprocess.check_output(args, cwd=cwd or REPO, timeout=120)


def git(*args: str) -> bytes:
    return shell("git", *args)


def docker(*args: str) -> bytes:
    return shell("docker", *args)


def digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def inspect(name: str) -> dict:
    return json.loads(docker("container", "inspect", name))[0]


def image(name: str) -> dict:
    return json.loads(docker("image", "inspect", name))[0]


def main() -> None:
    os.umask(0o077)
    require(os.geteuid() == 0, "root only")
    require(os.getenv("DAVARNA_PR79_BUILD_APPROVAL") == "BUILD_PR79_PLAYER_ONLY_NO_DEPLOY",
            "explicit build-only opt-in missing")
    require(bool(re.fullmatch(r"[a-f0-9]{40}", PR79)), "invalid pinned PR79 ref")
    require(PR79 != PR78, "PR79 and PR78 refs must differ")
    git("cat-file", "-e", PR79 + "^{commit}")
    git("cat-file", "-e", PR78 + "^{commit}")
    git("merge-base", "--is-ancestor", PR78, PR79)
    changed = set(git("diff", "--name-only", PR78, PR79).decode().splitlines())
    require(changed == EXPECTED, f"source scope drift: {sorted(changed ^ EXPECTED)}")
    current = inspect(LIVE_NAME)
    matches = []
    for journal_path in LIVE_JOURNALS:
        if not journal_path.is_file():
            continue
        data = json.loads(journal_path.read_text())
        if data.get("phase") != "DEPLOYED" or data.get("ref") not in JOURNAL_REFS:
            continue
        player = data.get("targets", {}).get("player", {})
        if (player.get("new") == current["Id"] and
                player.get("image") == current["Image"]):
            matches.append((journal_path, data))
    require(len(matches) == 1, "expected exactly one matching PR78 DEPLOYED release journal")
    journal_path, journal = matches[0]
    player_info = journal["targets"]["player"]
    health = current["State"].get("Health", {}).get("Status")
    require(current["State"]["Running"] and not current["State"].get("Restarting")
            and health in (None, "healthy"),
            "live Player not ready")
    for role, name in (("core", "davarna-backend"), ("bot", "davarna-bot")):
        if role in journal.get("targets", {}):
            require(inspect(name)["Image"] == journal["targets"][role]["image"],
                    f"{role} unexpected image")
    for m in current["Mounts"]:
        mount = str(m.get("Destination", ""))
        require(not (mount == "/app/app/static/mini" or
                     mount.startswith("/app/app/static/mini/")),
                "bind mount shadows Player overlay")

    base_name = current["Config"]["Image"]
    require(bool(base_name) and image(base_name)["Id"] == current["Image"],
            "live Player base tag was changed")
    target_tag = "dabarna-backend:pr79-simple-wallet-player-" + PR79[:12]
    require(not MANIFEST.exists(), "staging manifest already exists; investigate first")

    print("PASS: live PR78 Player matches exact release journal:", journal_path)
    print("PASS: PR79 diff contains exactly five Player assets, two QA files, CI workflow and release tool")
    originals = {name: inspect(name)["Id"] for name in
                 ("davarna-backend", LIVE_NAME, "davarna-bot")}
    original_starts = {name: inspect(name)["State"]["StartedAt"] for name in originals}

    with tempfile.TemporaryDirectory(prefix="pr79-player-", dir="/tmp") as workdir:
        work = Path(workdir)
        dockerfile = [f"FROM {base_name}"]
        hashes: dict[str, str] = {}
        for idx, source in enumerate(ASSETS):
            destination = "/app/" + source.removeprefix("backend/")
            # Three-way merge retains any differences between tracked PR78
            # and the EXACT image currently in production. Conflicts block.
            ancestor = git("show", f"{PR78}:{source}")
            feature = git("show", f"{PR79}:{source}")
            live = docker("run", "--rm", "--pull=never", "--network=none",
                          "--read-only", "--cap-drop", "ALL",
                          "--entrypoint", "cat", base_name, destination)
            for name, blob in (("live", live), ("ancestor", ancestor), ("feature", feature)):
                (work / name).write_bytes(blob)
            merged = subprocess.run(
                ["git", "merge-file", "-p", "live", "ancestor", "feature"],
                cwd=work, capture_output=True, timeout=30
            )
            require(merged.returncode == 0, f"three-way merge conflict: {source}")
            output = merged.stdout
            if source.endswith(("/app.js", "/app.en.js")):
                require(b"pendingBankDeposit" in output and b"pendingWithdrawRequest" in output
                        and b"game-rule-brief" in output, "new safety logic absent")
            if source.endswith(".html"):
                require(output.count(b"simple-wallet=3") == 2,
                        f"browser cache version absent: {source}")
            if source.endswith("styles.css"):
                require(b".game-rule-brief" in output, "missing game-rule style")
            meta = docker("run", "--rm", "--pull=never", "--network=none",
                          "--read-only", "--cap-drop", "ALL",
                          "--entrypoint", "stat", base_name, "-c", "%u:%g %a", destination
                          ).decode().strip().split()
            require(len(meta) == 2, "file metadata could not be read")
            (work / str(idx)).write_bytes(output)
            hashes[destination] = digest(output)
            dockerfile.append(f"COPY --chown={meta[0]} --chmod=0{meta[1]} {idx} {destination}")
        (work / "Dockerfile").write_text("\n".join(dockerfile) + "\n")

        # No -P, no compose, no network pull, no running app, no DB.
        docker("build", "--pull=false", "--network=none",
               "-t", target_tag, str(work))
        built = image(target_tag)
        orig = image(base_name)
        layers = orig["RootFS"]["Layers"]
        require(built["RootFS"]["Layers"][:len(layers)] == layers,
                "candidate is not layered on the exact live Player image")
        for destination, expected_sha in hashes.items():
            body = docker("run", "--rm", "--pull=never", "--network=none",
                          "--read-only", "--cap-drop", "ALL",
                          "--entrypoint", "cat", target_tag, destination)
            require(digest(body) == expected_sha, f"image content mismatch: {destination}")
            print(f"PASS: {destination}")

    for name in originals:
        live = inspect(name)
        require(live["Id"] == originals[name] and
                live["State"]["StartedAt"] == original_starts[name],
                f"production service was changed unexpectedly: {name}")
    record = {
        "status": "NON_DEPLOYED",
        "source_ref": PR79,
        "pr78_ref": PR78,
        "old_player_container_id": current["Id"],
        "old_player_image_id": current["Image"],
        "candidate_tag": target_tag,
        "candidate_image_id": image(target_tag)["Id"],
        "asset_hashes": hashes,
        "backend_bot_database_untouched": True,
    }
    MANIFEST.write_text(json.dumps(record, indent=2, ensure_ascii=False))
    MANIFEST.chmod(0o600)
    print("===== PR79 NON-DEPLOYED PLAYER CANDIDATE READY =====")
    print("SOURCE=" + PR79)
    print("CANDIDATE=" + target_tag)
    print("MANIFEST=" + str(MANIFEST))
    print("PRODUCTION_CHANGED=false")
    print("CRYPTO_OR_FINANCE_OPERATIONS=false")
    print("NEXT=run isolated and live-read-only browser/route acceptance BEFORE any cutover")


if __name__ == "__main__":
    main()
