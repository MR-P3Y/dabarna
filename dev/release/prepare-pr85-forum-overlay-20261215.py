#!/usr/bin/env python3
"""PR84/85 overlay build, no production service stopped/started or replaced."""
import fcntl
import difflib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PurePosixPath

BASE = "a9d74a01e07a6029b1ace3bef62f60289e4b92ea"
SOURCE = "94c09054fabdeba14224a850c901bdea9943d758"
REPO = Path("/opt/davarna-v2")
MANIFEST = Path("/root/pr85-forum-prepared-" + SOURCE[:12] + ".json")
spec = importlib.util.spec_from_file_location("pr83", Path(__file__).with_name("cutover-pr83-player-only-20261215.py"))
prior = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prior)
require, dock, ins = prior.require, prior.dock, prior.ins

BOT_FILES = (
    "keyboards/main_menu.py", "main.py", "routers/admin_games.py", "routers/help.py",
    "routers/start.py", "services/forum_outbox.py", "services/public_rules.py",
    "services/user_forum_navigation.py", "services/user_topics.py", "workers/notifier.py",
)
PLAYER_FILES = ("app.js","app.en.js","index.html","en.html")
FILES = {
    "davarna-backend": {"backend/app/routers/mini_router.py": "/app/app/routers/mini_router.py"},
    "davarna-player-ui-pr70": {"backend/app/static/mini/" + n: "/app/app/static/mini/" + n for n in PLAYER_FILES},
    "davarna-bot": {"davarna-bot/bot/" + n: "/app/bot/" + n for n in BOT_FILES},
}
CORE_SOURCE = "backend/app/routers/mini_router.py"
CORE_DEST = "/app/app/routers/mini_router.py"
CORE_PR78_JOURNAL = Path("/root/davarna-live-tourna-547fe7bab4c9/cutover.json")
CORE_LIVE_SHA = "e570cebdffe628b54f11236e5fc2a95a48b16f671034fd2e703ca212af4445d0"
CORE_BASE_SHA = "cce6ca4bd1fac05252536a4689e90a6eecb14aac8c2c22854a2bb1415a0b91cb"
CORE_FEATURE_SHA = "83b18612aea88db0f0b0870031bf0358f4701d3cbf86c158b75f958f1308633a"
CORE_MERGED_SHA = "bcf898cab5478b33475cebaca95e66b30f833a718e824ae6fa5e481111d15214"
BOT_PR77_MANIFEST = Path("/root/pr77-stage.SzlqXc/review-final/manifest.json")
BOT_PR77_JOURNAL = Path("/root/pr77-cutover-c8e4f525dc34-retry1/cutover.json")
BOT_PR77_REF = "c8e4f525dc3472e0eb3ae89a87eec132caa15b9c"
ADDED = {"davarna-bot/bot/services/forum_outbox.py","davarna-bot/bot/services/public_rules.py"}
QA = {".github/workflows/pr79-mini-qa.yml",".github/workflows/telegram-public-contract.yml",
      "dev/qa/card-stability-browser.mjs","dev/qa/forum-outbox-test.py","dev/qa/telegram-rules-notices-test.py"}

def git(*args):
    return subprocess.check_output(["git","-C",str(REPO),*args], timeout=60)

def image(tag):
    return json.loads(dock("image","inspect",tag))[0]

def snapshot():
    result = {}
    for name in (*FILES,"davarna-mysql","davarna-redis"):
        x = ins(name)
        require(prior.healthy(x),"unhealthy: "+name)
        result[name] = (x["Id"],x["Image"],x["State"]["StartedAt"])
    return result

def isolated(tag, entry, *args):
    return dock("run","--rm","--pull=never","--network=none","--read-only",
                "--cap-drop","ALL","--no-healthcheck","--entrypoint",entry,tag,*args)

def merge_verified_core(current, live, base, feature):
    """Preserve the exact audited PR78 overlay, never accept arbitrary drift."""
    j = json.loads(prior.private(CORE_PR78_JOURNAL))
    require(j["phase"] == "DEPLOYED" and j["ref"] == "547fe7bab4c92491cd05b9caa7b69ea58511ac3f",
            "PR78 deployed journal drift")
    t = j["targets"]["core"]
    require((t["new"],t["image"]) == (current["Id"],current["Image"])
            and t["hashes"][CORE_DEST] == CORE_LIVE_SHA, "PR78 Core provenance mismatch")
    require(tuple(map(prior.digest,(live,base,feature))) == (CORE_LIVE_SHA,CORE_BASE_SHA,CORE_FEATURE_SHA),
            "audited Core input hash drift")
    with tempfile.TemporaryDirectory(prefix="pr85-verified-core-") as directory:
        p = Path(directory)
        for name,data in (("live",live),("base",base),("feature",feature)):
            (p/name).write_bytes(data)
        merged = subprocess.run(["git","merge-file","-p",str(p/"live"),str(p/"base"),str(p/"feature")],
                                capture_output=True,timeout=30)
        require(merged.returncode==0 and prior.digest(merged.stdout)==CORE_MERGED_SHA,
                "Core merge differs from audited dry-run")
        compile(merged.stdout,CORE_SOURCE,"exec")
        print("PASS: verified PR78 Core journal and exact nonconflicting PR85 merge",flush=True)
        return merged.stdout


def bot_provenance(current):
    raw = prior.private(BOT_PR77_MANIFEST)
    m = json.loads(raw)
    j = json.loads(prior.private(BOT_PR77_JOURNAL))
    record, target = m["roles"]["bot"], j["targets"]["bot"]
    require(m["ref"] == BOT_PR77_REF and j["phase"] == "DEPLOYED"
            and j["manifest_sha"] == prior.digest(raw), "PR77 Bot journal/manifest drift")
    require((target["new"],record["image_id"],target["image"])
            == (current["Id"],current["Image"],current["Image"]), "PR77 Bot identity drift")
    print("PASS: exact deployed PR77 Bot image and container identity",flush=True)
    return record["hashes"]


def normalized(data):
    return data.replace(b"\\r\\n",b"\\n")


def audit_bot_file(src,dst,live,base,feature,recorded):
    """Only automatic byte-equivalent newline normalization. Other drift is diagnostic."""
    h = prior.digest(live)
    before, old, updated = map(normalized,(live,base,feature))
    rec = recorded.get(dst)
    require(rec is None or rec == h,"PR77 recorded Bot file hash drift: "+src)
    if live == base:
        print("BOT_AUDIT "+src+" EXACT",flush=True)
        return feature, None
    if before == old:
        print("BOT_AUDIT "+src+" LINE_ENDINGS_ONLY",flush=True)
        return feature, {"kind":"LINE_ENDINGS_ONLY","live":h,"base":prior.digest(base),
                         "feature":prior.digest(feature)}
    print("BOT_AUDIT "+src+" CONTENT_DRIFT",flush=True)
    print("  LIVE_SHA256="+h+" BASE_SHA256="+prior.digest(base)+" FEATURE_SHA256="+prior.digest(feature),flush=True)
    print("  PR77_RECORDED_HASH="+str(rec or "INHERITED_FROM_APPROVED_IMAGE"),flush=True)
    # No source text or configuration printed. Report size and dry-run merge.
    opcodes = difflib.SequenceMatcher(None,old.splitlines(),before.splitlines(),autojunk=False).get_opcodes()
    print("  DIFF_HUNKS="+str(sum(1 for op,*_ in opcodes if op!="equal")),flush=True)
    with tempfile.TemporaryDirectory(prefix="pr85-bot-audit-") as directory:
        p = Path(directory)
        for label,data in (("live",before),("base",old),("feature",updated)):
            (p/label).write_bytes(data)
        merged = subprocess.run(["git","merge-file","-p",str(p/"live"),str(p/"base"),str(p/"feature")],
                                capture_output=True,timeout=30)
        print("  MERGE_EXIT_CODE="+str(merged.returncode),flush=True)
        if merged.returncode==0:
            try:
                compile(merged.stdout,src,"exec")
            except SyntaxError:
                print("  MERGED_PYTHON_SYNTAX=FAIL",flush=True)
            else:
                print("  MERGED_PYTHON_SYNTAX=PASS MERGED_SHA256="+prior.digest(merged.stdout),flush=True)
    return None, {"kind":"CONTENT_DRIFT","live":h,"base":prior.digest(base),"feature":prior.digest(feature)}


def check_runtime():
    bot = ins("davarna-bot")
    core = ins("davarna-backend")
    require(bot["Config"]["WorkingDir"] == "/app","unexpected Bot working directory")
    mounts = [m for m in bot["Mounts"] if m["Destination"] == "/app/storage"]
    require(len(mounts)==1 and mounts[0]["RW"] and mounts[0]["Type"] in ("bind","volume"),
            "Bot storage must be a writable persistent mount")
    # Read-only check from the actual running container; no SQLite opened/created.
    dock("exec","davarna-bot","python","-c",
         "import os; from pathlib import Path; p=Path('/app/storage'); assert p.is_dir() and os.access(p,os.W_OK|os.X_OK); assert not (p/'forum_outbox.sqlite3').exists()")
    print("PASS: persistent Bot storage; no pre-existing PR85 queue",flush=True)
    env = prior.stage.env(bot)
    core_env = prior.stage.env(core)
    require(env.get("TELEGRAM_BOT_TOKEN") and env.get("TELEGRAM_BOT_TOKEN")==core_env.get("TELEGRAM_BOT_TOKEN"),
            "Bot/Core Telegram identity mismatch")
    group = int(env.get("USER_FORUM_CHAT_ID") or 0)
    require(group < 0,"user forum not configured")
    keys = ("USER_TOPIC_ANNOUNCE_ID","USER_TOPIC_GAME_LOW_ID","USER_TOPIC_GAME_MEDIUM_ID",
            "USER_TOPIC_GAME_HIGH_ID","USER_TOPIC_LIVE_NUMBERS_ID","USER_TOPIC_RESULTS_ID","USER_TOPIC_RULES_ID")
    values = [int(env.get(k) or 0) for k in keys]
    require(all(v>0 for v in values) and len(set(values))==len(values),"missing or duplicate user forum topics")
    print("PASS: configured user forum destinations and Bot/Core identity",flush=True)

def main():
    os.umask(0o077)
    require(os.geteuid()==0,"root only")
    require(os.getenv("DAVARNA_PR85_BUILD_APPROVAL")=="BUILD_EXACT_PR85_THREE_IMAGES_NO_DEPLOY","build-only approval required")
    with open("/root/davarna-release.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        git("merge-base","--is-ancestor",BASE,SOURCE)
        actual = set(git("diff","--name-only",BASE,SOURCE).decode().splitlines())
        expected = set().union(*(set(v) for v in FILES.values())) | QA
        require(actual==expected,"release scope differs from reviewed diff")
        require(not MANIFEST.exists(),"prepared manifest exists")
        m, stage_sha = prior.load_stage()
        j = json.loads(prior.private(prior.JOURNAL))
        require(j["phase"]=="DEPLOYED" and j["stage_sha"]==stage_sha,"PR83 journal mismatch")
        before = snapshot()
        live = ins(prior.LIVE)
        require(live["Id"]==m["candidate_container_id"] and live["Image"]==m["candidate_image_id"],"live Player is not PR83")
        require(prior.asset_hashes(live["Id"])==m["asset_hashes"],"live Player asset drift")
        prior.routes()
        prior.served(m["asset_hashes"])
        prior.quiet()
        settings = prior.settings()
        require(bool(settings) and settings[0]=="20261211_0016","database revision drift")
        check_runtime()
        root = dock("info","--format","{{.DockerRootDir}}").decode().strip()
        require(shutil.disk_usage(root).free >= 2*1024**3,"less than 2 GiB free in Docker storage")
        # Validate all originals and image contracts before building anything.
        plans = {}
        bot_audit = {}
        bot_unreviewed = []
        existing = set(dock("image","ls","--format","{{.Repository}}:{{.Tag}}").decode().splitlines())
        roles = {"davarna-backend":"core","davarna-player-ui-pr70":"player","davarna-bot":"bot"}
        for name, files in FILES.items():
            current = ins(name)
            base_tag = current["Config"]["Image"]
            require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@-]*",base_tag) and image(base_tag)["Id"]==current["Image"],"base tag drift: "+name)
            require(not image(base_tag)["Config"].get("Volumes"),"unexpected implicit image volumes: "+name)
            tag = "dabarna-" + ("bot" if roles[name]=="bot" else "backend") + ":pr85-" + roles[name] + "-" + SOURCE[:12]
            require(tag not in existing,"candidate image already exists: "+tag)
            assets = {}
            recorded = bot_provenance(current) if name=="davarna-bot" else {}
            for src,dst in files.items():
                target = PurePosixPath(dst)
                for mount in current["Mounts"]:
                    dest = PurePosixPath(mount["Destination"])
                    require(not (dest==target or dest in target.parents or target in dest.parents),"mount overlaps changed file: "+dst)
                if src in ADDED:
                    isolated(base_tag,"sh","-ec",'test ! -e "$1"',"check",dst)
                    dock("exec",name,"sh","-ec",'test ! -e "$1"',"check",dst)
                    meta_path = "/app/bot/services/user_topics.py"
                else:
                    old = git("show",BASE+":"+src)
                    image_bytes = isolated(base_tag,"cat",dst)
                    live_sha = prior.asset_in(current["Id"],dst)
                    require(live_sha==prior.digest(image_bytes),"live differs from base image: "+name+" "+src)
                    if src == CORE_SOURCE and name == "davarna-backend":
                        require(live_sha==CORE_LIVE_SHA,"unreviewed Core drift")
                    elif name != "davarna-bot":
                        require(image_bytes==old,"source drift: "+name+" "+src)
                    meta_path = dst
                meta = isolated(base_tag,"stat","-c","%u:%g %a",meta_path).decode().strip()
                require(re.fullmatch(r"[0-9]+:[0-9]+ [0-7]{3,4}",meta),"invalid file permissions")
                owner,mode = meta.split()
                new = git("show",SOURCE+":"+src)
                if src == CORE_SOURCE and name == "davarna-backend":
                    new = merge_verified_core(current,image_bytes,old,new)
                elif name == "davarna-bot" and src not in ADDED:
                    new, audit = audit_bot_file(src,dst,image_bytes,old,new,recorded)
                    if audit:
                        bot_audit[src] = audit
                    if new is None:
                        bot_unreviewed.append(src)
                        continue
                elif name == "davarna-bot":
                    print("BOT_AUDIT "+src+" NEW_FILE_ABSENT_FROM_LIVE",flush=True)
                if src.endswith(".py"):
                    compile(new,src,"exec")
                assets[dst]=(new,owner,mode)
            plans[name]=(base_tag,tag,current["Image"],assets)
            if name!="davarna-bot" or not bot_unreviewed:
                print("PASS: exact live and image source baseline: "+name,flush=True)
        require(snapshot()==before,"runtime drift before build")
        require(not bot_unreviewed,"Bot content differences need review (all audited): "+", ".join(bot_unreviewed))
        results = {}
        for name,(base_tag,tag,base_id,assets) in plans.items():
            with tempfile.TemporaryDirectory(prefix="pr85-overlay-") as directory:
                work = Path(directory)
                lines = ["FROM "+base_tag]
                hashes = {}
                for i,(dst,(new,owner,mode)) in enumerate(assets.items()):
                    (work/str(i)).write_bytes(new)
                    lines.append(f"COPY --chown={owner} --chmod=0{mode} {i} {dst}")
                    hashes[dst] = prior.digest(new)
                (work/"Dockerfile").write_text("\n".join(lines)+"\n")
                require(image(base_tag)["Id"]==base_id,"base tag changed before build")
                # No dependency install, external network or app startup.
                proc = subprocess.run(["docker","build","--pull=false","--network=none","-t",tag,str(work)],
                                      stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=240)
                require(proc.returncode==0,"overlay build failed: "+name)
                built = image(tag)
                layers = image(base_tag)["RootFS"]["Layers"]
                require(built["Id"]!=base_id and built["RootFS"]["Layers"][:len(layers)]==layers,"candidate not layered on live image")
                for dst,h in hashes.items():
                    require(prior.digest(isolated(tag,"cat",dst))==h,"candidate hash mismatch: "+dst)
                results[name]={"candidate_tag":tag,"candidate_image_id":built["Id"],"old_image_id":base_id,"asset_hashes":hashes}
                print("PASS: built and verified "+tag,flush=True)
        require(snapshot()==before,"production service drift during build")
        require(prior.settings()==settings,"database settings changed during build")
        prior.routes()
        prior.served(m["asset_hashes"])
        record={"status":"NON_DEPLOYED","source_ref":SOURCE,"base_ref":BASE,"pr83_stage_sha":stage_sha,
                "live":before,"candidates":results,"settings":settings,
                "core_merge":{"live":CORE_LIVE_SHA,"base":CORE_BASE_SHA,"feature":CORE_FEATURE_SHA,"merged":CORE_MERGED_SHA},
                "bot_source_audit":bot_audit}
        with MANIFEST.open("x") as f:
            json.dump(record,f,indent=2)
            f.flush()
            os.fsync(f.fileno())
        print("PR85_BUILD_ONLY=PASS\nMANIFEST="+str(MANIFEST)+"\nPRODUCTION_CHANGED=false")

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOPPED: "+(str(exc) if type(exc) is RuntimeError else type(exc).__name__))
        raise SystemExit(1)
