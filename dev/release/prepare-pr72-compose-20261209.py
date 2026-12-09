#!/usr/bin/env python3
"""PR72: generate root-private independent Compose drafts, without creating or starting containers."""
import hashlib
import json
import os
import subprocess as sp
import tempfile
from pathlib import Path

os.umask(0o077)

def run(*args):
    return sp.check_output(args, text=True, stderr=sp.PIPE)

def inspect(name):
    return json.loads(run("docker", "inspect", name))[0]

def require(ok, message):
    if not ok:
        raise RuntimeError(message)

protected = (
    "davarna-backend", "davarna-player-ui-pr70", "davarna-bot",
    "davarna-mysql", "davarna-redis", "node",
    "peymoonnet-bot", "peymoonnet-backend", "peymoonnet-db",
)

def snapshot():
    out = {}
    for name in protected:
        x = inspect(name)
        require(x["State"]["Running"], f"{name}: not running")
        require(x["State"].get("Health", {}).get("Status", "none") in ("healthy", "none"), f"{name}: unhealthy")
        out[name] = (x["Id"], x["State"]["StartedAt"])
    return out

targets = [
    ("davarna-backend", "davarna-core-prod", "backend",
     "dabarna-backend:pr72-core-8a843d57dbf9",
     "sha256:f62d74c7ed557a9a066409496c3b2f790f33603451c5d21f70b669b6f81787c0"),
    ("davarna-player-ui-pr70", "davarna-player-prod", "davarna-player-ui-pr70",
     "dabarna-backend:pr72-player-8a843d57dbf9",
     "sha256:9eb0358a7f2e122fb264a029283145c7dcb6c2558edc472e9d064bb94a793de2"),
]

def escape(obj):
    if isinstance(obj, str):
        return obj.replace("$", "$$")
    if isinstance(obj, list):
        return [escape(v) for v in obj]
    if isinstance(obj, dict):
        return {k: escape(v) for k, v in obj.items()}
    return obj

def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    path.chmod(0o600)

before = snapshot()
root = Path(tempfile.mkdtemp(prefix="pr72-compose-", dir="/root"))
print("CANDIDATE_ROOT=" + str(root), flush=True)

try:
    for name, project, service_name, image, image_id in targets:
        live = inspect(name)
        cfg, host = live["Config"], live["HostConfig"]
        require(inspect(image)["Id"] == image_id, name + ": candidate image changed")
        require(host["NetworkMode"] == "davarna_default", name + ": unexpected network")
        require(set(live["NetworkSettings"]["Networks"]) == {"davarna_default"}, name + ": unexpected extra networks")
        require(live["Id"] == before[name][0], name + ": container changed")
        path = root / project
        path.mkdir(mode=0o700)
        write_json(path / "original.json", live)
        env = dict(v.split("=", 1) for v in cfg["Env"])
        require(len(env) == len(cfg["Env"]), name + ": duplicate env key")
        svc = {
            "image": image,
            "pull_policy": "never",
            "container_name": name,
            "restart": host["RestartPolicy"]["Name"],
            "working_dir": cfg["WorkingDir"],
            "environment": env,
            "entrypoint": cfg["Entrypoint"],
            "command": cfg["Cmd"],
            "read_only": host["ReadonlyRootfs"],
            "privileged": host["Privileged"],
            "tty": cfg["Tty"],
            "stdin_open": cfg["OpenStdin"],
            "networks": {"production": {"aliases": live["NetworkSettings"]["Networks"]["davarna_default"].get("Aliases") or []}},
            "ports": [],
            "volumes": [],
            "expose": list(cfg.get("ExposedPorts") or {}),
        }
        if cfg.get("User"):
            svc["user"] = cfg["User"]
        labels = {k:v for k,v in (cfg.get("Labels") or {}).items() if not k.startswith("com.docker.compose.")}
        if labels:
            svc["labels"] = labels
        for key, value in {
            "Memory":"mem_limit", "MemorySwap":"memswap_limit",
            "MemoryReservation":"mem_reservation", "CpuShares":"cpu_shares",
            "PidsLimit":"pids_limit", "ShmSize":"shm_size",
            "CapAdd":"cap_add", "CapDrop":"cap_drop", "SecurityOpt":"security_opt",
            "ExtraHosts":"extra_hosts", "Init":"init",
            "CpuPeriod":"cpu_period", "CpuQuota":"cpu_quota", "CpusetCpus":"cpuset",
            "OomKillDisable":"oom_kill_disable", "OomScoreAdj":"oom_score_adj",
            "Dns":"dns", "DnsOptions":"dns_opt", "DnsSearch":"dns_search",
            "GroupAdd":"group_add", "Sysctls":"sysctls",
        }.items():
            if host.get(key):
                svc[value] = host[key]
        # Docker inspect exposes Tmpfs as {destination: options}; Compose
        # expects a string or list of destination[:options] strings.
        tmpfs = host.get("Tmpfs") or {}
        if tmpfs:
            require(isinstance(tmpfs, dict), name + ": unexpected tmpfs type")
            entries = []
            for destination, options in tmpfs.items():
                require(isinstance(destination, str) and destination.startswith("/") and ":" not in destination,
                        name + ": unsupported tmpfs destination")
                require(isinstance(options, str), name + ": unexpected tmpfs options")
                entries.append(destination + (":" + options if options else ""))
            svc["tmpfs"] = entries
        if host.get("NanoCpus"):
            svc["cpus"] = host["NanoCpus"] / 1e9
        if host.get("Ulimits"):
            svc["ulimits"] = {u["Name"]: {"soft":u["Soft"], "hard":u["Hard"]} for u in host["Ulimits"]}
        if cfg.get("StopSignal"):
            svc["stop_signal"] = cfg["StopSignal"]
        if cfg.get("StopTimeout") is not None:
            svc["stop_grace_period"] = str(cfg["StopTimeout"]) + "s"
        for port, bindings in (host.get("PortBindings") or {}).items():
            target, protocol = port.split("/")
            for binding in bindings or []:
                svc["ports"].append({
                    "target":int(target), "published":binding["HostPort"],
                    "host_ip":binding["HostIp"], "protocol":protocol,
                })
        for mount in live["Mounts"]:
            require(mount["Type"] == "bind", name + ": unexpected non-bind mount")
            require(Path(mount["Source"]).exists(), name + ": missing bind source")
            bind = {"create_host_path": False}
            if mount.get("Propagation") and mount["Propagation"] != "rprivate":
                bind["propagation"] = mount["Propagation"]
            svc["volumes"].append({
                "type":"bind", "source":mount["Source"], "target":mount["Destination"],
                "read_only":not mount["RW"], "bind":bind,
            })
        health = cfg.get("Healthcheck") or {}
        if health:
            h = {"test":health["Test"]}
            for key, value in {"Interval":"interval", "Timeout":"timeout", "StartPeriod":"start_period", "StartInterval":"start_interval"}.items():
                if health.get(key):
                    h[value] = str(health[key]) + "ns"
            if health.get("Retries"):
                h["retries"] = health["Retries"]
            svc["healthcheck"] = h
        logging = host.get("LogConfig") or {}
        if logging.get("Type"):
            svc["logging"] = {"driver":logging["Type"], "options":logging.get("Config") or {}}
        compose = {
            "name":project,
            "services":{service_name:svc},
            "networks":{"production":{"external":True, "name":"davarna_default"}},
        }
        file = path / "compose.json"
        write_json(file, escape(compose))
        try:
            resolved = json.loads(run("docker", "compose", "--env-file", "/dev/null", "-p", project, "-f", str(file), "config", "--format", "json"))
        except sp.CalledProcessError:
            raise RuntimeError(project + ": Compose validation failed (diagnostic withheld to protect secrets)") from None
        actual = resolved["services"][service_name]
        require(actual["environment"] == env, name + ": environment mismatch")
        require(actual["image"] in (image, "docker.io/library/" + image), name + ": image mismatch")
        require(actual["container_name"] == name, name + ": container name mismatch")
        if tmpfs:
            resolved_tmpfs = actual.get("tmpfs") or []
            if isinstance(resolved_tmpfs, str):
                resolved_tmpfs = [resolved_tmpfs]
            require(sorted(resolved_tmpfs) == sorted(svc["tmpfs"]), name + ": tmpfs options mismatch")
            print("TMPFS_MATCH=PASS")
        require(resolved["networks"]["production"]["name"] == "davarna_default", name + ": network mismatch")
        print("SERVICE=" + name)
        print("IMAGE_VERIFIED=PASS")
        print("ENV_MATCH=PASS")
        print("COMPOSE_VALIDATION=PASS")
        print("COMPOSE_PATH=" + str(file))
        print("COMPOSE_SHA256=" + hashlib.sha256(file.read_bytes()).hexdigest())
    require(snapshot() == before, "protected containers changed")
    print("PR72_COMPOSE_DRAFTS=PASS")
    print("PRODUCTION_CONTAINERS_UNCHANGED=YES")
    print("DEPLOYMENT=PENDING")
except Exception as exc:
    # Do not dump arbitrary exception payloads, Compose JSON, or environment.
    print("PR72_COMPOSE_DRAFTS=FAILED")
    print("ERROR_TYPE=" + type(exc).__name__)
    if isinstance(exc, RuntimeError):
        print(str(exc))
    print("REVIEW_PATH=" + str(root))
    raise SystemExit(1) from None
