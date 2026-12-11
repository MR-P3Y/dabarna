#!/usr/bin/env python3
"""One-time, explicitly approved test-data reset. No DDL on production tables."""
import fcntl
import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

os.umask(0o077)
DB="davarna-mysql"
KEEP="4,6,8,60,104"
ROLES={"4\tSUPER_ADMIN","6\tSUPER_ADMIN","6\tADMIN","8\tADMIN","8\tGAME_OPERATOR","60\tADMIN","104\tADMIN","104\tGAME_OPERATOR"}
FULL={"admin_audit_logs","crypto_deposit_requests","deposit_requests","game_auto_draws","game_called_numbers","game_cards","game_events","game_purchases","games","gateway_payments","wallet_txs","withdraw_requests"}
PARTIAL={"wallets","users"}
TABLES=FULL|PARTIAL|{"alembic_version","app_settings","game_autopilot_configs","roles","user_roles"}
PREFIX=("acg:","mini_acg:","deposit_request_destination:","withdraw_request_source:","withdraw_paid_proof:","game_live_link:","mini_lobby_refund_notice_sent:","winner_settlement_paid:")
REMOVE="(k='wallet_adjust_logs' OR "+" OR ".join("LEFT(k,%d)='%s'"%(len(p),p) for p in PREFIX)+")"
APPS=[
 ("davarna-backend","sha256:ee69dc2ebe14d461b3c16a8d66b69ed1dae7958c7b7a2d7a5dffddd3153b5889",120),
 ("davarna-player-ui-pr70","sha256:306bb6c2d364f4074b59444e6576febb7c115741a96301fb40a0f326f9c6f7cb",60),
 ("davarna-bot","sha256:f7539c288d47a488fe9fa65437b51529bf87e08627089485a429051a8a09a02a",60)]
RECEIPTS=[Path("/opt/davarna/storage/receipts"),Path("/opt/davarna/davarna-bot/storage/receipts")]
BASE=Path("/root/davarna-zero-km-20261211")
MYSQL=["docker","exec","-i",DB,"sh","-ec",'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysql -uroot --batch --skip-column-names --raw "$MYSQL_DATABASE"']
DUMP=["docker","exec",DB,"sh","-ec",'export MYSQL_PWD="$MYSQL_ROOT_PASSWORD"; exec mysqldump -uroot --single-transaction --no-tablespaces --set-gtid-purged=OFF --triggers "$MYSQL_DATABASE"']

def require(ok,msg):
    if not ok: raise RuntimeError(msg)

def run(args,data=None,timeout=60):
    p=subprocess.run(args,input=data,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    require(p.returncode==0,"command failed: "+" ".join(args[:3]))
    return p.stdout

def docker(*args,timeout=60):
    return run(["docker",*args],timeout=timeout).decode().strip()

def inspect(name):
    return json.loads(docker("inspect",name))[0]

def sql(statement):
    return run(MYSQL,statement.encode(),timeout=120).decode().strip().splitlines()

def scalar(statement):
    rows=sql(statement)
    require(len(rows)==1,"unexpected scalar result")
    return rows[0]

def healthy(x):
    return x["State"]["Running"] and x["State"].get("Health",{}).get("Status")=="healthy"

def guard_sql():
    return [
       ("SELECT DATABASE()='PEYMOON_DAVARNA'","database name"),
       ("SELECT COUNT(*)=49 FROM users","49 approved users"),
       ("SELECT COUNT(*)=37 AND COALESCE(SUM(balance),0)=3021709 FROM wallets","approved wallet inventory"),
       ("SELECT COUNT(*)=106 AND SUM(status IN ('LOBBY','RUNNING'))=0 FROM games","106 finished games"),
       ("SELECT COUNT(*)=94 AND SUM(status NOT IN ('APPROVED','REJECTED'))=0 FROM deposit_requests","94 settled deposits"),
       ("SELECT COUNT(*)=42 AND SUM(status NOT IN ('PAID','REJECTED'))=0 FROM withdraw_requests","42 settled withdrawals"),
       ("SELECT COUNT(*)=21 AND SUM(status NOT IN ('EXPIRED','CANCELLED'))=0 FROM crypto_deposit_requests","21 closed crypto requests"),
       ("SELECT COUNT(*)=3 AND SUM(enabled)=0 AND SUM(updated_by IS NOT NULL AND updated_by NOT IN ("+KEEP+"))=0 FROM game_autopilot_configs","three disabled lanes"),
       ("SELECT COUNT(*)=1 FROM app_settings WHERE k='game_autopilot_maintenance' AND JSON_EXTRACT(v_json,'$.paused')=CAST('true' AS JSON)","maintenance paused"),
       ("SELECT COUNT(*)=0 FROM user_roles WHERE user_id NOT IN ("+KEEP+")","no other privileged user"),
       ("SELECT COUNT(*)=0 FROM gateway_payments WHERE status IN ('CREATED','REDIRECTED')","no pending gateway payment"),
    ]

def preflight():
    tables=sql("SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE()")
    require({x.split("\t")[0] for x in tables}==TABLES and all(x.endswith("\tInnoDB") for x in tables),"unexpected table or nontransactional engine")
    require(set(sql("SELECT ur.user_id,r.name FROM user_roles ur JOIN roles r ON r.id=ur.role_id"))==ROLES,"administrator roles changed")
    for query,label in guard_sql():
        require(scalar(query)=="1","guard failed: "+label)
    # Derive child-first order from the actual foreign-key graph, never disable FK checks.
    remaining=set(FULL|PARTIAL)
    edges=[tuple(x.split("\t")) for x in sql("SELECT DISTINCT TABLE_NAME,REFERENCED_TABLE_NAME FROM information_schema.KEY_COLUMN_USAGE WHERE TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_SCHEMA=DATABASE() AND REFERENCED_TABLE_NAME IS NOT NULL")]
    for child,parent in edges:
        if parent in remaining and child not in remaining:
            require((child,parent) in {("user_roles","users"),("game_autopilot_configs","users")},"unexpected preserved reference: "+child+" -> "+parent)
    order=[]
    while remaining:
        ready=sorted(t for t in remaining if not any(c in remaining and p==t for c,p in edges))
        require(bool(ready),"foreign-key cycle; no deletion")
        order.extend(ready)
        remaining.difference_update(ready)
    return order

def setting_hashes():
    rows=sql("SELECT k,SHA2(CAST(v_json AS CHAR),256) FROM app_settings WHERE NOT "+REMOVE+" ORDER BY k")
    result={}
    for row in rows:
        k,h=row.split("\t")
        require(re.fullmatch(r"[A-Za-z0-9_:.-]+",k) and re.fullmatch(r"[0-9a-f]{64}",h),"unexpected setting key/hash")
        result[k]=h
    return result

def backup():
    target=BASE/"mysql-before-reset.sql.gz"
    p=subprocess.Popen(DUMP,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    try:
        with gzip.open(target,"wb") as out:
            shutil.copyfileobj(p.stdout,out)
        require(p.wait(timeout=60)==0,"mysqldump failed")
    finally:
        if p.poll() is None: p.kill();p.wait()
    total=0
    tail=b""
    with gzip.open(target,"rb") as f:
        while True:
            chunk=f.read(1024*1024)
            if not chunk: break
            total+=len(chunk)
            tail=(tail+chunk)[-4096:]
    require(total>1000 and b"-- Dump completed" in tail,"dump incomplete")
    digest=hashlib.sha256(target.read_bytes()).hexdigest()
    (BASE/"SHA256SUMS").write_text(digest+"  "+target.name+"\n")
    print("MYSQL_BACKUP=PASS",flush=True)

def journal(phase):
    tmp=BASE/"phase.tmp"
    tmp.write_text(phase+"\n")
    os.replace(tmp,BASE/"phase")

def reset(order,settings):
    statements=["SET SESSION innodb_lock_wait_timeout=10","CREATE TEMPORARY TABLE reset_assert (ok INT PRIMARY KEY) ENGINE=InnoDB","INSERT INTO reset_assert VALUES(1)","START TRANSACTION"]
    # A failed assertion produces a duplicate PK error; mysql batch aborts
    # without --force and disconnect rolls back the transaction.
    def check(query):
        statements.extend(["INSERT INTO reset_assert SELECT IF(("+query+"),2,1)","DELETE FROM reset_assert WHERE ok=2"])
    for query,_ in guard_sql(): check(query)
    check("SELECT COUNT(*)="+str(len(ROLES))+" FROM user_roles")
    for t in order:
        if t=="wallets":
            statements.append("DELETE FROM wallets WHERE user_id NOT IN ("+KEEP+")")
            statements.append("UPDATE wallets SET balance=0 WHERE user_id IN ("+KEEP+")")
        elif t=="users":
            statements.append("DELETE FROM users WHERE id NOT IN ("+KEEP+")")
        else: statements.append("DELETE FROM "+t)
    statements.append("DELETE FROM app_settings WHERE "+REMOVE)
    for t in sorted(FULL): check("SELECT COUNT(*)=0 FROM "+t)
    check("SELECT COUNT(*)=5 AND SUM(id IN ("+KEEP+"))=5 FROM users")
    check("SELECT COUNT(*)=0 FROM wallets WHERE balance<>0 OR user_id NOT IN ("+KEEP+")")
    check("SELECT COUNT(*)="+str(len(ROLES))+" FROM user_roles")
    check("SELECT COUNT(*)=0 FROM app_settings WHERE "+REMOVE)
    check("SELECT COUNT(*)="+str(len(settings))+" FROM app_settings")
    for k,h in settings.items():
        check("SELECT COUNT(*)=1 FROM app_settings WHERE k='"+k+"' AND SHA2(CAST(v_json AS CHAR),256)='"+h+"'")
    statements.append("COMMIT")
    journal("TRANSACTION_STARTED")
    sql(";\n".join(statements)+";\n")
    journal("DB_COMMITTED")
    require(setting_hashes()==settings,"preserved settings changed")
    require(set(sql("SELECT ur.user_id,r.name FROM user_roles ur JOIN roles r ON r.id=ur.role_id"))==ROLES,"roles changed")
    print("DB_RESET=PASS",flush=True)
    for t in sorted(FULL|PARTIAL):
        print(t.upper()+"="+scalar("SELECT COUNT(*) FROM "+t),flush=True)
    print("TOTAL_BALANCE="+scalar("SELECT COALESCE(SUM(balance),0) FROM wallets"),flush=True)

def check_receipts():
    found=[]
    for i,p in enumerate(RECEIPTS):
        if not p.exists() and not p.is_symlink(): continue
        require(p.resolve()==p and p.is_dir() and not p.is_symlink(),"unexpected receipt directory")
        st=p.stat()
        require(st.st_dev==BASE.stat().st_dev and not os.path.ismount(p),"receipt directory not on backup filesystem")
        found.append((i,p,st))
    return found

def archive_receipts(found):
    for i,p,st in found:
        dest=BASE/("receipts-"+str(i))
        os.rename(p,dest)
        try:
            p.mkdir(mode=stat.S_IMODE(st.st_mode))
            os.chown(p,st.st_uid,st.st_gid)
            os.chmod(p,stat.S_IMODE(st.st_mode))
        except BaseException:
            if p.exists(): p.rmdir()
            os.rename(dest,p)
            raise
        print("RECEIPTS_ARCHIVED="+str(i),flush=True)

def start_apps(apps):
    failures=[]
    for name,cid,_,_ in apps:
        try:
            if not inspect(cid)["State"]["Running"]: docker("start",cid,timeout=60)
            until=time.monotonic()+120
            while not healthy(inspect(cid)):
                require(time.monotonic()<until,"health timeout")
                time.sleep(2)
            require(inspect(name)["Id"]==cid,"container name changed")
            print("HEALTH_PASS="+name,flush=True)
        except Exception:
            failures.append(name)
    return failures

def main():
    require(os.geteuid()==0 and sys.argv[1:]==["RESET_APPROVED_TEST_DATA"],"explicit reset approval required")
    require(not BASE.exists(),"reset directory already exists; inspect phase, never rerun blindly")
    apps=[]
    for name,image,stop_time in APPS:
        x=inspect(name)
        require(x["Image"]==image and healthy(x),"unexpected runtime: "+name)
        apps.append((name,x["Id"],image,stop_time))
    require(docker("exec","davarna-backend","python","-c","from app.core.config import GAME_AUTOPILOT_SYSTEM_USER_ID as i; print(i)")=="4","system actor changed")
    preflight()
    BASE.mkdir(mode=0o700)
    journal("PREFLIGHT")
    receipts=check_receipts()
    try:
        # Stop all three known app writers; do not stop MySQL/Redis or other projects.
        for name,cid,_,stop_time in reversed(apps):
            docker("stop","--time",str(stop_time),cid,timeout=stop_time+20)
            x=inspect(cid)
            require(not x["State"]["Running"] and not x["State"]["OOMKilled"] and x["State"]["ExitCode"] in (0,143),"unclean stop: "+name)
        require(all(not inspect(cid)["State"]["Running"] for _,cid,_,_ in apps),"writer still running")
        journal("WRITERS_STOPPED")
        order=preflight()
        settings=setting_hashes()
        backup()
        reset(order,settings)
        archive_receipts(receipts)
        journal("RESET_COMPLETE")
    finally:
        failures=start_apps(apps)
        require(not failures,"service health requires review: "+",".join(failures))
    require(scalar("SELECT COUNT(*) FROM games")=="0","unexpected new game")
    require(scalar("SELECT COALESCE(SUM(balance),0) FROM wallets")=="0","unexpected nonzero balance")
    require(scalar("SELECT COUNT(*) FROM app_settings WHERE k='game_autopilot_maintenance' AND JSON_EXTRACT(v_json,'$.paused')=CAST('true' AS JSON)")=="1","maintenance changed")
    journal("DONE")
    print("ZERO_KM_RESET=PASS")
    print("MAINTENANCE=PAUSED")
    print("BACKUP="+str(BASE))
    print("OFFICIAL_LAUNCH=PENDING")

if __name__=="__main__":
    def interrupted(*_): raise RuntimeError("interrupted")
    signal.signal(signal.SIGTERM,interrupted)
    try:
        with open("/root/davarna-release.lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    except BaseException as e:
        print("RESET_STOPPED="+(str(e) if isinstance(e,RuntimeError) else type(e).__name__),file=sys.stderr)
        print("PHASE_FILE="+str(BASE/"phase"),file=sys.stderr)
        sys.exit(1)
