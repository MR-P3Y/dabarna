#!/usr/bin/env python3
"""Prepare and dry-run the NODE2 audit patch without editing installed files."""
import argparse
import ast
import hashlib
import re
import subprocess
from pathlib import Path

CRITICAL = (
    "auto draw worker cycle failed|automatic number draw failed|autopilot level cycle failed|"
    "game autopilot worker cycle failed|commitment mismatch|sequence exhausted|Traceback"
)
OLD = b'if not enabled: alert("DISABLED_LANE",lvl)'
NEW = b'if not enabled: print(f"DISABLED_LANE level={lvl}")'
RULE = re.compile(rb"(?m)^(?P<indent>[ \t]*)" + re.escape(OLD) + rb"(?P<end>[ \t]*\r?)$")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def patch_source(source, expected_sha):
    if digest(source) != expected_sha:
        raise ValueError("audit SHA-256 differs from the reviewed source")
    if len(RULE.findall(source)) != 1 or source.count(b"DISABLED_LANE") != 1:
        raise ValueError("expected exactly one reviewed DISABLED_LANE rule")
    if source.count(CRITICAL.encode()) != 1:
        raise ValueError("critical log expression differs from the reviewed source")
    return RULE.sub(lambda m: m["indent"] + NEW + m["end"], source)


def dry_run(candidate):
    if candidate.count(NEW) != 1 or candidate.count(CRITICAL.encode()) != 1:
        raise ValueError("unexpected patched source shape")
    branch = compile(ast.parse(NEW.decode()), "<disabled-lane-rule>", "exec")
    for enabled in (False, True):
        messages = []
        exec(branch, {"enabled": enabled, "lvl": "LOW", "print": messages.append})
        expected = [] if enabled else ["DISABLED_LANE level=LOW"]
        if messages != expected:
            raise ValueError("disabled-lane dry run failed")
    match = re.compile(CRITICAL)
    if match.search("auto draw worker: Redis disconnected during shutdown (lock release)"):
        raise ValueError("expected shutdown would match the installed rule")
    for error in CRITICAL.split("|"):
        if not match.search(error):
            raise ValueError("genuine error would not match the installed rule")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", type=Path, required=True, help="reviewed audit copy or installed path, read only")
    parser.add_argument("--sha256", required=True, help="independently reviewed audit file SHA-256")
    parser.add_argument("--output", type=Path, required=True, help="new private directory for backup and candidate")
    args = parser.parse_args()
    source = args.audit.read_bytes()
    candidate = patch_source(source, args.sha256)
    dry_run(candidate)
    subprocess.run(["bash", "-n"], input=candidate, check=True, timeout=15)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
    (args.output / "audit.original.sh").write_bytes(source)
    (args.output / "audit.candidate.sh").write_bytes(candidate)
    print(f"Dry run passed. Backup SHA-256 {digest(source)}")
    print(f"Candidate SHA-256 {digest(candidate)}")
    print("Installed files were not written.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from None
