#!/usr/bin/env python3
"""Stage exact PR85 Core/Player/Bot containers. Never start or stop production."""
import fcntl
import importlib.util
import json
import os
import re
import subprocess
from pathlib import Path

spec = importlib.util.spec_from_file_location("build85",Path(__file__).with_name("prepare-pr85-forum-overlay-20261215.py"))
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
prior = build.prior
require, dock, ins = prior.require, prior.dock, prior.ins
SOURCE = build.SOURCE
WORK = Path("/root/davarna-pr85-forum-release-"+SOURCE[:12])
STAGED = WORK/"stage.json"
ROLES = {"core":"davarna-backend","player":"davarna-player-ui-pr70","bot":"davarna-bot"}
PR77 = build.BOT_PR77_MANIFEST


def write_private(path, value):
    with path.open("x") as stream:
        json.dump(value,stream,indent=2,ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent,os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reviewed_disabled_settings(staged):
    """Only the exact NODE2 audit: all levels 1->0; no speed/schema/pause changes."""
    before = ["20261211_0016","HIGH\t1\t3","LOW\t1\t5","MEDIUM\t1\t6"]
    after = ["20261211_0016","HIGH\t0\t3","LOW\t0\t5","MEDIUM\t0\t6"]
    require(isinstance(staged,list) and len(staged)==5 and staged[:4]==before,
            "staged Autopilot baseline is not the reviewed transition")
    key,sep,value=staged[4].partition("\t")
    require(key=="game_autopilot_maintenance" and sep and json.loads(value)=={"paused":True},
            "reviewed maintenance marker drift")
    return after+[staged[4]]


def prepared(*, allow_reviewed_disable=False):
    raw = prior.private(build.MANIFEST)
    m = json.loads(raw)
    require(m["status"]=="NON_DEPLOYED" and m["source_ref"]==SOURCE
            and m["base_ref"]==build.BASE,"prepared release identity drift")
    require(set(m["candidates"])==set(ROLES.values()),"candidate inventory drift")
    require(set(m["live"])==set(ROLES.values())|{"davarna-mysql","davarna-redis"},"live inventory drift")
    require({k:tuple(v) for k,v in m["live"].items()}==build.snapshot(),"live service identity changed since build")
    s, sha = prior.load_stage()
    j = json.loads(prior.private(prior.JOURNAL))
    require(j["phase"]=="DEPLOYED" and j["stage_sha"]==sha==m["pr83_stage_sha"],"PR83 provenance drift")
    require(m["live"][ROLES["player"]][:2]==[s["candidate_container_id"],s["candidate_image_id"]],"PR83 Player identity drift")
    require(prior.asset_hashes(ROLES["player"])==s["asset_hashes"],"PR83 asset drift")
    prior.routes()
    prior.served(s["asset_hashes"])
    prior.quiet()
    expected = reviewed_disabled_settings(m["settings"]) if allow_reviewed_disable else m["settings"]
    require(prior.settings()==expected,"database settings drift")
    if allow_reviewed_disable:
        print("PASS: reviewed Autopilot disable-only transition (3/5/6 seconds unchanged)",flush=True)
    build.check_runtime()
    build.bot_provenance(ins(ROLES["bot"]))
    require(prior.asset_in(ROLES["core"],build.CORE_DEST)==build.CORE_LIVE_SHA,"Core source drift after build")
    return m,prior.digest(raw)


def image_guard(name, record):
    role = next(k for k,v in ROLES.items() if v==name)
    expected_tag = "dabarna-"+("bot" if role=="bot" else "backend")+":pr85-"+role+"-"+SOURCE[:12]
    require(record["candidate_tag"]==expected_tag,"candidate tag drift")
    old = ins(name)
    candidate = build.image(expected_tag)
    base = build.image(old["Image"])
    require(candidate["Id"]==record["candidate_image_id"] and old["Image"]==record["old_image_id"],"image identity drift")
    require(candidate["Id"]!=base["Id"] and candidate["RootFS"]["Layers"][:len(base["RootFS"]["Layers"])]==base["RootFS"]["Layers"],"image lineage drift")
    require({k:v for k,v in candidate["Config"].items() if k!="ArgsEscaped"}==
            {k:v for k,v in base["Config"].items() if k!="ArgsEscaped"},"image runtime config drift")
    require(set(record["asset_hashes"])==set(build.FILES[name].values()),"file inventory drift")
    for src,dst in build.FILES[name].items():
        expected = build.CORE_MERGED_SHA if src==build.CORE_SOURCE else prior.digest(build.git("show",SOURCE+":"+src))
        require(record["asset_hashes"][dst]==expected,"candidate manifest source hash drift: "+dst)
        require(prior.digest(build.isolated(expected_tag,"cat",dst))==expected,"candidate image file drift: "+dst)
    return old


def offline_tests(m):
    # No production token, database network, bind mounts or application startup.
    core = m["candidates"][ROLES["core"]]["candidate_tag"]
    bot = m["candidates"][ROLES["bot"]]["candidate_tag"]
    require(build.isolated(core,"python","-m","alembic","heads").strip()==b"20261211_0016 (head)","Core migration head drift")
    print("PASS: unchanged Core Alembic head",flush=True)
    test = r'''
import asyncio, time, tempfile
from pathlib import Path
from types import SimpleNamespace
from bot.routers import start, help, admin_games
from bot.workers import notifier as n
from bot.services import forum_outbox as q
from bot.services.public_rules import RULES_TEXT,TUTORIAL_TEXT
from bot.services.user_forum_navigation import navigation_keyboard
assert "۱۵ عدد" in RULES_TEXT and len(TUTORIAL_TEXT)<3800
assert "start=game_123" in navigation_keyboard(game_id=123).model_dump_json()
class FakeBot:
    def __init__(self): self.sent=[];self.edited=[]
    async def send_message(self,**kw):
        self.sent.append(kw);return SimpleNamespace(message_id=4321)
    async def edit_message_text(self,**kw): self.edited.append(kw)
async def test():
    with tempfile.TemporaryDirectory() as tmp:
        q.DB_PATH=Path(tmp)/"test.sqlite3"
        bot=FakeBot()
        payload=lambda s: {"text":s,"parse_mode":"HTML","disable_notification":True}
        q.sync_announcement(123,-100123,6,payload("open"),allow_create=True)
        assert await q.drain(bot,allowed_chat=-100123,allowed_threads={6},ready_announcements=set())==0
        q.sync_announcement(123,-100123,6,payload("running"),allow_create=False)
        await q.drain(bot,allowed_chat=-100123,allowed_threads={6},ready_announcements={123})
        assert [x["text"] for x in bot.sent]==["running"]
        q.sync_announcement(123,-100123,6,payload("ended"),allow_create=False,terminal=True)
        await q.drain(bot,allowed_chat=-100123,allowed_threads={6},ready_announcements={123})
        assert bot.edited[0]["message_id"]==4321 and bot.edited[0]["text"]=="ended"
        assert q.stats()["pending"]==0
asyncio.run(test())
print("PASS: candidate Bot imports, rules, detail link, durable SQLite and exact edit receipt")
'''
    # stdout is controlled; suppress errors containing internal config values.
    out = dock("run","--rm","--pull=never","--network=none","--read-only",
               "--tmpfs","/tmp:rw,nosuid,nodev,size=32m,mode=1777","--cap-drop","ALL",
               "--no-healthcheck","-e","TELEGRAM_BOT_TOKEN=123456:STAGING_ONLY",
               "-e","API_BASE_URL=http://127.0.0.1:1","-e","REDIS_URL=redis://127.0.0.1:1/0",
               "-e","PYTHONDONTWRITEBYTECODE=1","--entrypoint","python",bot,"-c",test)
    require(b"PASS: candidate Bot imports" in out,"candidate Bot offline tests failed")
    print(out.decode().strip(),flush=True)


def runtime_guard(old,cand,record):
    # Reuse the previously successful strict comparison with this role's temp name.
    saved = prior.stage.TEMP
    try:
        prior.stage.TEMP=record["temporary"]
        prior.stage.assert_compatible(old,cand,record["image"],record["service"])
    finally:
        prior.stage.TEMP=saved
    hostname = old["Config"].get("Hostname")
    expected = cand["Id"][:12] if hostname==old["Id"][:12] else hostname
    require(cand["Config"].get("Hostname")==expected,"hostname drift")
    require(cand["HostConfig"]["RestartPolicy"]==prior.NO,"candidate restart policy drift")
    require(cand["Config"]["Labels"].get("com.docker.compose.project")==record["project"],"candidate project drift")
    require({p:prior.asset_in(cand["Id"],p) for p in record["hashes"]}==record["hashes"],"staged file hashes drift")


def main():
    os.umask(0o077)
    require(os.geteuid()==0,"root only")
    require(os.getenv("DAVARNA_PR85_STAGE_APPROVAL")=="CREATE_NEVER_STARTED_THREE_SERVICES","explicit stage-only approval required")
    with open("/root/davarna-release.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not WORK.exists(),"stage directory already exists; inspect before retry")
        m, manifest_sha = prepared()
        originals = {role:image_guard(name,m["candidates"][name]) for role,name in ROLES.items()}
        offline_tests(m)
        pr77raw = prior.private(PR77)
        review = json.loads(pr77raw)
        require(review["ref"]==build.BOT_PR77_REF and set(review["roles"])==set(ROLES),"PR77 reviewed roles drift")
        reserved = prior.names()
        plans = {}
        # Validate all reviewed Compose inputs and reserved names before any creation.
        for role,name in ROLES.items():
            r = review["roles"][role]
            source = Path(r["compose"])
            preview = PR77.parent/(role+"-never-started.json")
            require(prior.digest(prior.private(source))==r["compose_sha256"]
                    and prior.digest(prior.private(preview))==r["preview_sha256"],"reviewed Compose drift: "+role)
            service = r["service"]
            base = json.loads(prior.stage.run("docker","compose","--env-file","/dev/null",
                              "-f",str(source),"-f",str(preview),"config","--format","json"))
            require(set(base["services"])=={service},"Compose targets extra services")
            networks = base.get("networks",{})
            endpoints = originals[role]["NetworkSettings"]["Networks"]
            require({n["name"] for n in networks.values()}==set(endpoints) and all(n.get("external") is True for n in networks.values()),"network contract drift")
            aliases = {k:{"aliases":endpoints[n["name"]].get("Aliases") or []} for k,n in networks.items()}
            temp = name+"-pr85-stage-"+SOURCE[:8]
            project = "davarna-pr85-"+role+"-"+SOURCE[:8]
            backup = name+"-rollback-pr85-"+originals[role]["Id"][:12]
            require(temp not in reserved and backup not in reserved,"reserved container already exists: "+role)
            require(not dock("ps","-aq","--filter","label=com.docker.compose.project="+project).strip(),"project already exists")
            overlay = json.loads(prior.private(preview))
            require(set(overlay["services"])=={service},"preview service drift")
            candidate = m["candidates"][name]
            overlay["services"][service].update(image=candidate["candidate_tag"],container_name=temp,restart="no",networks=aliases)
            plans[role]=(source,overlay,{"name":name,"temporary":temp,"backup":backup,"project":project,
                         "service":service,"old":originals[role]["Id"],"old_image":originals[role]["Image"],
                         "old_started":originals[role]["State"]["StartedAt"],
                         "restart":originals[role]["HostConfig"]["RestartPolicy"],
                         "image":candidate["candidate_image_id"],"tag":candidate["candidate_tag"],
                         "hashes":candidate["asset_hashes"],
                         "aliases":{k:v.get("Aliases") or [] for k,v in endpoints.items()}})
        require(build.snapshot()=={k:tuple(v) for k,v in m["live"].items()},"live drift before staging")
        WORK.mkdir(mode=0o700)
        targets = {}
        for role,(source,overlay,r) in plans.items():
            override = WORK/(role+"-override.json")
            write_private(override,overlay)
            args = ["docker","compose","--env-file","/dev/null","-p",r["project"],"-f",str(source),"-f",str(override)]
            resolved = json.loads(prior.stage.run(*args,"config","--format","json"))
            require(set(resolved["services"])=={r["service"]} and all(n.get("external") is True for n in resolved["networks"].values()),"resolved service/network scope drift")
            svc = resolved["services"][r["service"]]
            require("build" not in svc and svc["image"].endswith(r["tag"]) and svc["container_name"]==r["temporary"] and svc["restart"]=="no","resolved candidate drift")
            prior.stage.run(*args,"create","--no-build","--pull","never",r["service"],sensitive=True)
            cand = ins(r["temporary"])
            runtime_guard(originals[role],cand,r)
            r["new"]=cand["Id"]
            r["compose"]=str(source)
            r["override"]=str(override)
            r["override_sha"]=prior.digest(prior.private(override))
            targets[role]=r
            write_private(WORK/(role+"-stage.json"),r)
            require(build.snapshot()=={k:tuple(v) for k,v in m["live"].items()},"live service changed during staging")
            print("PASS: never-started "+role+" exact runtime and hashes",flush=True)
        prior.routes()
        prior.served(prior.load_stage()[0]["asset_hashes"])
        require(prior.settings()==m["settings"],"DB settings changed")
        prior.quiet()
        require(build.snapshot()=={k:tuple(v) for k,v in m["live"].items()},"production identity drift")
        write_private(STAGED,{"phase":"STAGED","source":SOURCE,"prepared_sha":manifest_sha,
                   "pr77_manifest_sha":prior.digest(pr77raw),"targets":targets,
                   "live":m["live"],"settings":m["settings"]})
        print("PR85_THREE_SERVICES_STAGED=PASS")
        print("JOURNAL="+str(STAGED))
        print("PRODUCTION_CHANGED=false")

if __name__=="__main__":
    try:
        main()
    except Exception as exc:
        print("STOPPED: "+(str(exc) if type(exc) is RuntimeError else type(exc).__name__))
        raise SystemExit(1)
