#!/usr/bin/env python3
"""Resume approved test reset with exact restoration of the AUTO delete guard."""
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import types
from pathlib import Path

os.umask(0o077)
REF="ccf9fd0ae88dfe54ae76daceedc1abd06f8bec3c"
PATH="dev/release/reset-approved-test-data-20261211.py"
REPO="/opt/davarna-v2"
OLD=Path("/root/davarna-zero-km-20261211")
NEW=Path("/root/davarna-zero-km-20261211-retry")
NAME="trg_game_called_numbers_auto_delete_guard"
r=types.ModuleType("approved_reset")
r.__file__="/tmp/davarna-zero-km-original.py"
source=subprocess.check_output(["git","-C",REPO,"show",REF+":"+PATH],timeout=20)
exec(compile(source,r.__file__,"exec"),r.__dict__)
r.BASE=NEW
require=r.require
original_reset=r.reset
original_start=r.start_apps
expected=None

def triggers():
    fields=["TRIGGER_NAME","EVENT_MANIPULATION","EVENT_OBJECT_TABLE","ACTION_TIMING","ACTION_STATEMENT","SQL_MODE","DEFINER","CHARACTER_SET_CLIENT","COLLATION_CONNECTION","DATABASE_COLLATION","CAST(ACTION_ORDER AS CHAR)"]
    rows=r.sql("SELECT "+",".join("HEX("+f+")" for f in fields)+" FROM information_schema.TRIGGERS WHERE TRIGGER_SCHEMA=DATABASE() ORDER BY TRIGGER_NAME")
    result={}
    for row in rows:
        values=[bytes.fromhex(x).decode("utf-8") for x in row.split("\t")]
        require(len(values)==len(fields),"unexpected trigger metadata")
        result[values[0]]=values
    return result

def restore_sql(meta):
    name,event,table,timing,body,mode,definer,charset,collation,db_collation,order=meta
    require((name,event,table,timing,order)==(NAME,"DELETE","game_called_numbers","BEFORE","1"),"unexpected trigger contract")
    expected_body="""BEGIN
        DECLARE v_mode VARCHAR(16) DEFAULT NULL;
        DECLARE v_locked TIMESTAMP DEFAULT NULL;
        SELECT draw_mode, draw_mode_locked_at INTO v_mode, v_locked
        FROM games WHERE id = OLD.game_id;
        IF v_mode = 'AUTO' AND v_locked IS NOT NULL THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'undo is forbidden for locked AUTO games';
        END IF;
    END"""
    norm=lambda x: " ".join(x.split())
    require(norm(body)==norm(expected_body),"live trigger differs from migration")
    require(re.fullmatch(r"[A-Za-z0-9_,]*",mode) is not None,"unexpected sql_mode")
    require(all(re.fullmatch(r"[A-Za-z0-9_]+",s) for s in (charset,collation,db_collation)),"unexpected charset/collation")
    user,host=definer.rsplit("@",1)
    require(all(re.fullmatch(r"[A-Za-z0-9_.:%-]+",s) for s in (user,host)),"unexpected trigger definer")
    require("//" not in body,"unexpected delimiter")
    require(r.scalar("SELECT DEFAULT_COLLATION_NAME FROM information_schema.SCHEMATA WHERE SCHEMA_NAME=DATABASE()")==db_collation,"database collation changed")
    return ("SET SESSION sql_mode='"+mode+"';\n"
            "SET NAMES "+charset+" COLLATE "+collation+";\n"
            "DELIMITER //\n"
            "CREATE DEFINER=\x60"+user+"\x60@\x60"+host+"\x60 TRIGGER \x60"+NAME+"\x60 BEFORE DELETE ON \x60game_called_numbers\x60 FOR EACH ROW\n"
            +body+"//\nDELIMITER ;\n")

def mysql_exec(statement):
    p=subprocess.run(r.MYSQL,input=statement.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=120)
    if p.returncode:
        # Keep server-side diagnostics private; print only error code and line.
        err=p.stderr.decode(errors="replace")
        match=re.search(r"ERROR \d+ \([A-Z0-9]+\)(?: at line \d+)?",err)
        print("MYSQL_DIAGNOSTIC="+(match.group(0) if match else "unknown"),flush=True)
        raise RuntimeError("SQL operation failed")
    return p.stdout.decode().strip().splitlines()

def save_recovery(ddl):
    for name,value in (("restore-auto-delete-guard.sql",ddl),("trigger-metadata-before.json",json.dumps(expected,indent=2))):
        with (NEW/name).open("x") as f:
            f.write(value)
            f.flush()
            os.fsync(f.fileno())
    fd=os.open(NEW,os.O_RDONLY)
    try: os.fsync(fd)
    finally: os.close(fd)

def reset_with_guard(order,settings):
    require(triggers()==expected,"trigger inventory changed since preflight")
    ddl=restore_sql(expected[NAME])
    save_recovery(ddl)
    require(all(not r.inspect(name)["State"]["Running"] for name,_,_ in r.APPS),"application writer running")
    # DDL commits implicitly: it is deliberately outside the data transaction.
    # Always restore before allowing any application to start.
    try:
        mysql_exec("DROP TRIGGER \x60"+NAME+"\x60;\n")
        require(triggers()=={k:v for k,v in expected.items() if k!=NAME},"unexpected trigger inventory after drop")
        print("AUTO_DELETE_GUARD_TEMPORARILY_SUSPENDED=YES",flush=True)
        original_sql=r.sql
        try:
            r.sql=mysql_exec
            original_reset(order,settings)
        finally:
            r.sql=original_sql
    finally:
        # Ignore repeated interrupt while restoring the exact guard.
        old_int=signal.signal(signal.SIGINT,signal.SIG_IGN)
        old_term=signal.signal(signal.SIGTERM,signal.SIG_IGN)
        try:
            current=triggers()
            if NAME not in current:
                require(current=={k:v for k,v in expected.items() if k!=NAME},"other trigger changed; manual recovery required")
                mysql_exec(ddl)
            require(triggers()==expected,"trigger restoration mismatch; applications must remain stopped")
            print("ALL_TRIGGER_DEFINITIONS_RESTORED=PASS",flush=True)
        finally:
            signal.signal(signal.SIGINT,old_int)
            signal.signal(signal.SIGTERM,old_term)

def guarded_start(apps):
    try:
        require(expected is not None and triggers()==expected,"trigger inventory not restored")
    except BaseException:
        print("APP_RESTART_BLOCKED=TRIGGER_REVIEW_REQUIRED",flush=True)
        print("RECOVERY_SQL="+str(NEW/"restore-auto-delete-guard.sql"),flush=True)
        return [name for name,_,_,_ in apps]
    return original_start(apps)

def main():
    global expected
    require(os.geteuid()==0 and sys.argv[1:]==["RESET_APPROVED_TEST_DATA"],"explicit reset approval required")
    require((OLD/"phase").read_text().strip()=="TRANSACTION_STARTED","unexpected previous reset phase")
    require((OLD/"mysql-before-reset.sql.gz").is_file(),"previous backup missing")
    require(not NEW.exists(),"retry directory exists; inspect phase first")
    r.preflight()
    expected=triggers()
    require(NAME in expected,"AUTO delete guard missing before reset")
    restore_sql(expected[NAME])
    r.reset=reset_with_guard
    r.start_apps=guarded_start
    r.main()

if __name__=="__main__":
    def interrupted(*_): raise RuntimeError("interrupted")
    signal.signal(signal.SIGTERM,interrupted)
    try:
        with open("/root/davarna-release.lock","a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            main()
    except BaseException as e:
        print("RESET_RETRY_STOPPED="+(str(e) if isinstance(e,RuntimeError) else type(e).__name__),file=sys.stderr)
        print("PHASE_FILE="+str(NEW/"phase"),file=sys.stderr)
        sys.exit(1)
