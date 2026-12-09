#!/usr/bin/env python3
"""Compare PR72 Compose drafts to production without starting any containers."""
import hashlib
import json
import os
import subprocess as sp
import sys
import tempfile
import uuid
from pathlib import Path

os.umask(0o077)

def run(*args):
    return sp.check_output(args, text=True, stderr=sp.PIPE)

def inspect(name):
    return json.loads(run("docker", "inspect", name))[0]

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

def compose(project, file, *args):
    return run("docker", "compose", "--env-file", "/dev/null", "-p", project, "-f", str(file), *args)

def env(cfg):
    values = cfg.get("Env") or []
    out = dict(v.split("=", 1) for v in values)
    require(len(out) == len(values), "duplicate environment keys")
    return out

def noncompose(labels):
    return {k:v for k,v in (labels or {}).items() if not k.startswith("com.docker.compose.")}

def snapshot():
    out = {}
    for name in ("davarna-backend", "davarna-player-ui-pr70", "davarna-bot",
                 "davarna-mysql", "davarna-redis", "node",
                 "peymoonnet-bot", "peymoonnet-backend", "peymoonnet-db"):
        x = inspect(name)
        require(x["State"]["Running"], name + ": not running")
        require(x["State"].get("Health", {}).get("Status", "none") in ("healthy", "none"),
                name + ": unhealthy")
        out[name] = (x["Id"], x["State"]["StartedAt"])
    return out

def image_inspect(tag):
    return json.loads(run("docker", "image", "inspect", tag))[0]

def unused(project):
    return not run("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=" + project).strip()

root = Path(sys.argv[1]).resolve()
require(root.parent == Path("/root") and root.name.startswith("pr72-compose-"), "invalid candidate root")
require(root.is_dir() and not root.stat().st_mode & 0o077, "candidate directory not private")

targets = [
    ("davarna-backend", "davarna-core-prod", "backend",
     "dabarna-backend:pr72-core-8a843d57dbf9",
     "sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0",
     "c1f887bc5ab7f91db42e066e1fc624059cb91ded936fb0f8ee3ed3654bdf036e"),
    ("davarna-player-ui-pr70", "davarna-player-prod", "davarna-player-ui-pr70",
     "dabarna-backend:pr72-player-8a843d57dbf9",
     "sha256:9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2",
     "5b7470d6dbf26dd7a3bd27f83ef694da21588e8633274c0ea087574fdf428137"),
]

before = snapshot()
all_differences = []
reviewed = []
# These specific Docker API fields are optional lists. Only None versus []
# is equivalent; any non-empty difference must still fail.
empty_list_fields = {
    "BlkioDeviceReadBps", "BlkioDeviceReadIOps",
    "BlkioDeviceWriteBps", "BlkioDeviceWriteIOps",
    "BlkioWeightDevice", "Devices", "DnsOptions", "DnsSearch",
    "ExtraHosts", "Ulimits",
}
try:
    for name, project, service, image, image_id, checksum in targets:
        print("===== " + name + " =====", flush=True)
        path = root / project
        original_file = path / "compose.json"
        require(hashlib.sha256(original_file.read_bytes()).hexdigest() == checksum, name + ": Compose checksum changed")
        saved = json.loads((path / "original.json").read_text())
        old = inspect(name)
        for key in ("Id", "Image", "Config", "HostConfig", "Mounts"):
            require(old[key] == saved[key], name + ": live snapshot changed: " + key)
        require(old["State"]["StartedAt"] == saved["State"]["StartedAt"], name + ": live restart")
        require(unused(project), name + ": destination project already has containers")
        img = image_inspect(image)
        require(img["Id"] == image_id, name + ": candidate image changed")
        cfg, host = old["Config"], old["HostConfig"]
        # Retain the original validated draft. The review copy changes only
        # the explicitly configured hostname, if there is one.
        raw_draft = json.loads(original_file.read_text())
        custom_hostname = cfg.get("Hostname") if cfg.get("Hostname") != old["Id"][:12] else None
        if custom_hostname:
            raw_draft["services"][service]["hostname"] = custom_hostname.replace("$", "$$")
            print("CUSTOM_HOSTNAME_PRESERVED=YES")
        file = path / "compose-reviewed.json"
        payload = json.dumps(raw_draft, indent=2).encode("utf-8")
        if file.exists():
            require(not file.is_symlink() and file.read_bytes() == payload, name + ": existing review draft differs")
        else:
            with file.open("xb") as stream:
                stream.write(payload)
        file.chmod(0o600)
        resolved = json.loads(compose(project, file, "config", "--format", "json"))
        svc = resolved["services"][service]
        if custom_hostname:
            require(svc.get("hostname") == custom_hostname, name + ": resolved hostname differs")
        require(svc["environment"] == env(cfg), name + ": resolved environment differs")
        require(svc["container_name"] == name, name + ": container name differs")
        require(svc["image"] in (image, "docker.io/library/" + image), name + ": resolved image differs")
        require(set(svc["networks"]) == {"production"}, name + ": network selection differs")
        require(resolved["networks"]["production"]["external"] is True, name + ": network is not external")
        require(resolved["networks"]["production"]["name"] == "davarna_default", name + ": network name differs")
        endpoint = old["NetworkSettings"]["Networks"]["davarna_default"]
        require(not endpoint.get("IPAMConfig"), name + ": static IP configuration requires review")
        expected_aliases = set(endpoint.get("Aliases") or [])
        actual_aliases = set(svc["networks"]["production"].get("aliases") or [])
        require(expected_aliases == actual_aliases, name + ": requested aliases differ")
        extra = {service, name} - expected_aliases
        if extra:
            print("COMPOSE_AUTOMATIC_ALIAS_ADDITIONS=" + ",".join(sorted(extra)))
            require(extra == {name} and service == name, name + ": unexpected additional alias")
            # This is the existing container's own name, not a new unrelated
            # service alias; the final deployment must check the actual endpoint.
            print("EXISTING_CONTAINER_NAME_ALIAS_ONLY=YES")

        expected_ports = sorted(
            (int(port.split("/")[0]), port.split("/")[1], b["HostIp"], str(b["HostPort"]))
            for port, bindings in (host.get("PortBindings") or {}).items()
            for b in bindings or []
        )
        actual_ports = sorted(
            (int(p["target"]), p.get("protocol", "tcp"), p.get("host_ip", ""), str(p["published"]))
            for p in svc.get("ports", [])
        )
        require(expected_ports == actual_ports, name + ": resolved port bindings differ")

        expected_mounts = sorted(
            (m["Type"], m["Source"], m["Destination"], not m["RW"], m.get("Propagation") or "rprivate")
            for m in old["Mounts"] if m["Type"] == "bind"
        )
        require(len(expected_mounts) == len(old["Mounts"]), name + ": non-bind mount requires review")
        actual_mounts = sorted(
            (m["type"], m["source"], m["target"], m.get("read_only", False), m.get("bind", {}).get("propagation") or "rprivate")
            for m in svc.get("volumes", [])
        )
        require(expected_mounts == actual_mounts, name + ": resolved bind mounts differ")
        require(all(m.get("bind", {}).get("create_host_path") is False for m in svc.get("volumes", [])),
                name + ": bind path creation not disabled")
        print("RESOLVED_NETWORK_PORTS_BINDS_ENV=PASS")
        print("PRODUCTION_SNAPSHOT_MATCH=PASS")

        # Use the same raw draft except for isolation. No production network,
        # bind mount or host port is attached to the never-started test.
        trial_project = "pr72check" + uuid.uuid4().hex[:12]
        trial_name = trial_project + "-test"
        require(unused(trial_project), "test project collision")
        raw = json.loads(file.read_text())
        raw["name"] = trial_project
        raw.pop("networks", None)
        trial = raw["services"][service]
        for k in ("networks", "ports", "volumes"):
            trial.pop(k, None)
        trial["network_mode"] = "none"
        trial["container_name"] = trial_name
        cid = None
        with tempfile.TemporaryDirectory(prefix="pr72-offline-", dir="/root") as tmp:
            trial_file = Path(tmp) / "compose.json"
            trial_file.write_text(json.dumps(raw))
            try:
                compose(trial_project, trial_file, "create", "--no-build", service)
                test = inspect(trial_name)
                cid = test["Id"]
                require(cid not in {v[0] for v in before.values()}, "test ID conflicts with production")
                require(test["Config"]["Labels"].get("com.docker.compose.project") == trial_project, "test ownership mismatch")
                require(test["State"]["Status"] == "created" and not test["State"]["Running"], "test unexpectedly started")
                require(test["Image"] == image_id, "test image mismatch")
                require(test["HostConfig"]["NetworkMode"] == "none", "test network not isolated")
                require(not test["HostConfig"].get("PortBindings"), "test has host port bindings")
                require(not test["Mounts"], "test has unexpected mounts")

                newcfg, newhost = test["Config"], test["HostConfig"]
                diffs = []
                if env(cfg) != env(newcfg):
                    diffs.append("Config.Env")
                expected_labels = noncompose(img["Config"].get("Labels"))
                expected_labels.update(noncompose(cfg.get("Labels")))
                if noncompose(newcfg.get("Labels")) != expected_labels:
                    diffs.append("Config.Labels")
                expected_hostname = custom_hostname or test["Id"][:12]
                if newcfg.get("Hostname") != expected_hostname:
                    diffs.append("Config.Hostname")
                # Docker run -d and Compose create use different client
                # attachment flags. Detached docker start does not attach.
                # Accept only the observed class of detached-output change;
                # logging driver, TTY, stdin and every other field stay strict.
                detached_output_difference = (
                    name == "davarna-player-ui-pr70"
                    and all(cfg.get(k) is False and newcfg.get(k) is True
                            for k in ("AttachStdout", "AttachStderr"))
                    and all(cfg.get(k) is False and newcfg.get(k) is False
                            for k in ("Tty", "OpenStdin", "StdinOnce", "AttachStdin"))
                    and host.get("LogConfig") == newhost.get("LogConfig")
                )
                for k in sorted(set(cfg) | set(newcfg)):
                    if k in {"Image", "Hostname", "Env", "Labels"} or cfg.get(k) == newcfg.get(k):
                        continue
                    if k in {"AttachStdout", "AttachStderr"} and detached_output_difference:
                        print("DETACHED_OUTPUT_FLAG_ONLY=" + k + ":false->true")
                        continue
                    if k in {"AttachStdout", "AttachStderr", "Tty", "OpenStdin", "StdinOnce", "AttachStdin"}:
                        print("BOOLEAN_DIFFERENCE=" + k + ":" + str(cfg.get(k)) + "->" + str(newcfg.get(k)))
                    diffs.append("Config." + k)
                for k in sorted(set(host) | set(newhost)):
                    if k in {"NetworkMode", "PortBindings", "Binds", "Mounts"}:
                        continue
                    a, b = host.get(k), newhost.get(k)
                    if k == "OomKillDisable" and not a and not b:
                        continue
                    if a != b:
                        if k in empty_list_fields and ((a is None and b == []) or (a == [] and b is None)):
                            print("EMPTY_LIST_REPRESENTATION_ONLY=" + k)
                            continue
                        # Report shape only, never raw DNS/host/secret values.
                        if k in empty_list_fields:
                            def shape(value):
                                if value is None:
                                    return "null"
                                if isinstance(value, (list, dict)):
                                    return type(value).__name__ + "(" + str(len(value)) + ")"
                                return type(value).__name__
                            print("REVIEW_FIELD_SHAPE=" + k + ":" + shape(a) + "->" + shape(b))
                        diffs.append("HostConfig." + k)
                if diffs:
                    for k in diffs:
                        print("DIFFERENT=" + k)
                    all_differences.extend(name + ":" + k for k in diffs)
                else:
                    print("OFFLINE_RUNTIME_CONTRACT=PASS")
                    reviewed.append({"service": name, "project": project,
                                     "compose_path": str(file),
                                     "compose_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
                                     "image_id": image_id, "original_id": old["Id"]})
                print("NEVER_STARTED=YES")
            finally:
                # A failed create may still leave a container. Delete only
                # stopped containers with the unique test name/project.
                found = run("docker", "ps", "-aq", "--filter", "name=^/" + trial_name + "$").split()
                for ident in found:
                    x = inspect(ident)
                    require(x["Config"]["Labels"].get("com.docker.compose.project") == trial_project, "cleanup ownership mismatch")
                    require(x["Id"] not in {v[0] for v in before.values()} and not x["State"]["Running"], "unsafe cleanup refused")
                    run("docker", "rm", "-v", x["Id"])
        print("OFFLINE_CONTAINER_CLEANUP=PASS")
    require(not all_differences, "runtime differences require review")
    require(len(reviewed) == len(targets), "incomplete review")
    require(snapshot() == before, "protected containers changed")
    for item in reviewed:
        print("REVIEWED_SERVICE=" + item["service"])
        print("REVIEWED_COMPOSE_PATH=" + item["compose_path"])
        print("REVIEWED_COMPOSE_SHA256=" + item["compose_sha256"])
    print("PR72_COMPOSE_OFFLINE_CHECK=PASS")
except Exception as exc:
    print("PR72_COMPOSE_OFFLINE_CHECK=FAILED")
    print("ERROR_TYPE=" + type(exc).__name__)
    if isinstance(exc, RuntimeError):
        print(str(exc))
    raise SystemExit(1) from None
finally:
    require(snapshot() == before, "PRODUCTION_CHECK=REVIEW_REQUIRED")
    print("PRODUCTION_CONTAINERS_UNCHANGED=YES")
    print("DEPLOYMENT=PENDING")
