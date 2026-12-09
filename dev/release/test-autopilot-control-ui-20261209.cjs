"use strict";
const fs=require("node:fs");
const path=require("node:path");

async function test(source, language = "fa") {
  const english = language === "en";
  function assert(condition, message) { if (!condition) throw new Error(message); }
  function block(start, end) {
    const a=source.indexOf(start), b=source.indexOf(end,a+start.length);
    assert(a>=0 && b>a,"Missing boundaries: "+start); return source.slice(a,b);
  }
  // app.js is an ES module; imports are not executed in this mock harness.
  const body=source.replace(/^import [^\n]+;\r?$/gm,"");
  new Function(body);
  const fullSave=block("async function saveAdminAutopilotLevel(","async function refreshAdminAutopilotConfig(");
  assert(!/\benabled\s*:/.test(fullSave) && !fullSave.includes("payload.enabled"),"Full form must not overwrite enabled");
  assert(source.includes("saveAdminAutopilotEnabled(input).catch"),"Switch event not bound");
  assert(source.includes('current.dataset.saving !== "1"'),"Polling guard missing");

  const calls=[],toasts=[];
  let fail=false,mismatch=false,refreshes=0,delay=null;
  const toggle=new Function("deps",[
    "const {apiFetch,setHint,showToast,localizeApiError,refreshAdminAutopilotConfig}=deps;",
    "let adminAutopilotConfigEpoch=0;",
    block("function applyAdminAutopilotEnabled(","async function saveAdminAutopilotLevel("),
    "return {saveAdminAutopilotEnabled,applyAdminAutopilotEnabled};"
  ].join("\n"))({
    async apiFetch(path,options){
      calls.push({path,...options}); if(delay) await delay;
      if(fail) throw Error("offline");
      return {ok:true,item:{level:"LOW",enabled:mismatch?!options.body.enabled:options.body.enabled}};
    },
    setHint(){},showToast(...args){toasts.push(args);},localizeApiError:String,
    async refreshAdminAutopilotConfig(){refreshes++;}
  });
  const button={disabled:false}, summary={textContent:english ? "Enabled • 5000" : "فعال • 5000"};
  let rendered=true;
  const input={checked:false,defaultChecked:true,disabled:false,closest(){return card;}};
  const card={
    dataset:{autopilotLevel:"LOW",dirty:"1",saving:"0"},
    classList:{toggle(name,value){assert(name==="is-enabled","Wrong class");rendered=value;}},
    querySelector(selector){
      return {'[id^="autopilotEnabled_"]':input,'[data-autopilot-save]':button,'[data-autopilot-status]':summary}[selector]||null;
    }
  };
  await toggle.saveAdminAutopilotEnabled(input);
  assert(calls[0].path==="/mini-api/admin/autopilot/config/LOW" && calls[0].method==="PUT","Wrong switch route");
  assert(JSON.stringify(calls[0].body)==='{"enabled":false}',"Disable changed unrelated fields");
  assert(!input.checked && !input.defaultChecked && !rendered && summary.textContent.startsWith(english ? "Disabled" : "غیرفعال"),"Confirmed state not rendered");
  assert(card.dataset.dirty==="1" && !input.disabled && !button.disabled,"Draft or controls lost");
  input.checked=true; await toggle.saveAdminAutopilotEnabled(input);
  assert(calls[1].body.enabled===true && ["scheduler_mode","start_mode","draw_mode"].every(k=>calls[1].body[k]==="AUTO"),"Activation semantics changed");
  assert(input.defaultChecked && rendered,"Enable not rendered");
  fail=true; input.checked=false; await toggle.saveAdminAutopilotEnabled(input);
  assert(input.checked && input.defaultChecked && toasts.at(-1)[1]==="error","Failed save not reconciled");
  fail=false;mismatch=true;input.checked=false;await toggle.saveAdminAutopilotEnabled(input);
  assert(input.checked && toasts.at(-1)[1]==="error","Mismatched confirmation accepted");
  mismatch=false;let resolveToggle;delay=new Promise(resolve=>{resolveToggle=resolve;});
  input.checked=false;const pending=toggle.saveAdminAutopilotEnabled(input);
  assert(input.disabled && button.disabled && card.dataset.saving==="1","Pending switch not locked");
  const count=calls.length;await toggle.saveAdminAutopilotEnabled(input);
  assert(calls.length===count,"Duplicate switch request");
  resolveToggle();await pending;
  assert(!input.checked && !input.disabled && refreshes===5,"Completion did not reconcile");
  console.log("AUTOPILOT_SWITCH=PASS");

  const game={id:107,status:"LOBBY",execution_source:"SYSTEM",can_manage:true,sold_amount:27000};
  const closeCalls=[],closeToasts=[];
  let reason="تعمیرات",confirm=true,closeFail=false,closeRefreshes=0,closeDelay=null,refundReport=27000;
  const close=new Function("deps",[
    "const {window,apiFetch,showToast,localizeApiError,toman,idem,renderSystemGameClocks,refreshSystemGameClocks,refreshAdminGames,refreshWallet,refreshCards}=deps;",
    "let systemGameClockRows=[];const systemLobbyClosePending=new Set();",
    block("function canCloseSystemLobby(","function renderSystemGameClocks("),
    "return {canCloseSystemLobby,closeSystemLobby,setRows(rows){systemGameClockRows=rows;},rows(){return systemGameClockRows;},pending:systemLobbyClosePending};"
  ].join("\n"))({
    window:{prompt:()=>reason,confirm:()=>confirm},
    async apiFetch(path,options){
      closeCalls.push({path,...options});if(closeDelay)await closeDelay;
      if(closeFail)throw Error("game already started");
      return {ok:true,game:{status:"ENDED"},refund_notify:{refund_total:refundReport,notify_failed:0}};
    },
    showToast(...args){closeToasts.push(args);},localizeApiError:String,toman:String,idem:prefix=>prefix+"_test",
    renderSystemGameClocks(){},async refreshSystemGameClocks(){closeRefreshes++;},
    async refreshAdminGames(){},async refreshWallet(){},async refreshCards(){}
  });
  assert(close.canCloseSystemLobby(game),"Authorized SYSTEM lobby must be manageable");
  for(const bad of [{...game,status:"RUNNING"},{...game,can_manage:false},{...game,execution_source:"ADMIN"},{...game,id:0}]){
    assert(!close.canCloseSystemLobby(bad),"Unsafe cancellation allowed");
    close.setRows([bad]);await close.closeSystemLobby(bad.id);
  }
  close.setRows([game]);reason=null;await close.closeSystemLobby(107);
  reason="xx";await close.closeSystemLobby(107);
  reason="تعمیرات";confirm=false;await close.closeSystemLobby(107);
  assert(closeCalls.length===0,"Cancellation requires valid reason and confirmation");
  confirm=true;closeFail=true;await close.closeSystemLobby(107);
  assert(close.rows().length===1 && closeToasts.at(-1)[1]==="error" && !close.pending.has(107),"Failure claimed success");
  closeFail=false;let resolveClose;closeDelay=new Promise(resolve=>{resolveClose=resolve;});
  const closing=close.closeSystemLobby(107);assert(close.pending.has(107),"Close pending guard not set");
  const closeCount=closeCalls.length;await close.closeSystemLobby(107);assert(closeCalls.length===closeCount,"Duplicate close");
  resolveClose();await closing;
  const call=closeCalls.at(-1);
  assert(call.path==="/mini-api/admin/games/107/close-lobby" && call.method==="POST","Wrong close route");
  assert(call.body.cancel_reason==="تعمیرات" && call.body.idempotency_key,"Missing reason/idempotency");
  assert(close.rows().length===0 && closeToasts.at(-1)[1]==="success" && !close.pending.has(107) && closeRefreshes===2,"Close not reconciled");
  close.setRows([game]);closeDelay=null;refundReport=0;
  await close.closeSystemLobby(107);
  assert(close.rows().length===0 && closeToasts.at(-1)[1]==="error","Incomplete refund report should require financial verification");
  console.log("SYSTEM_LOBBY_CLOSE_UI=PASS");

  let seconds=30,rebuilds=0,markup="",listenerCount=0;
  const labels={".system-clock-status":{textContent:""},".system-clock-digits":{textContent:""},".system-clock-fill":{style:{}}};
  const timerCard={className:"",querySelector(selector){return labels[selector];}};
  const root={
    dataset:{},
    get innerHTML(){return markup;},
    set innerHTML(value){markup=value;rebuilds++;},
    querySelectorAll(){return [timerCard];},
    addEventListener(){listenerCount++;}
  };
  const clocks=new Function("deps",[
    "const {getEl,systemGameClockView,toFaDigits,toman,safeText,autopilotLevelLabel,canCloseSystemLobby}=deps;",
    "let systemGameClockRows=deps.rows;let systemGameClockRuntimeReady=true;let systemGameDrawWorkerReady=true;const systemLobbyClosePending=new Set();",
    block("function renderSystemGameClocks(","const autopilotCheckLabels"),
    "return {renderSystemGameClocks,pending:systemLobbyClosePending};"
  ].join("\n"))({
    rows:[game],getEl:()=>root,systemGameClockView:()=>({kind:"counting",label:"countdown",secs:seconds}),
    toFaDigits:String,toman:String,safeText:String,autopilotLevelLabel:()=> "LOW",
    canCloseSystemLobby:close.canCloseSystemLobby
  });
  clocks.renderSystemGameClocks();
  assert(rebuilds===1 && markup.includes('data-system-close="107"'),"Cancel button not rendered");
  seconds=29;clocks.renderSystemGameClocks();
  assert(rebuilds===1 && labels[".system-clock-digits"].textContent==="00:29" && listenerCount===1,"Timer destroyed interactive controls");
  clocks.pending.add(107);clocks.renderSystemGameClocks();
  assert(rebuilds===2 && markup.includes('data-system-close="107" disabled'),"Pending cancellation not reflected");
  console.log("SYSTEM_CLOCK_STABLE=PASS");
  const clockLogic = new Function("deps", [
    "const {parseApiDate,toFaDigits}=deps;",
    "let systemGameClockOffsetMs=0,systemGameClockRuntimeReady=false,systemGameDrawWorkerReady=true,autopilotMaintenanceRuntime={maintenance_paused:true};",
    block("function systemGameClockView(", "function canCloseSystemLobby("),
    "return systemGameClockView;",
  ].join("\n"))({parseApiDate:value=>new Date(value||NaN),toFaDigits:String});
  assert(clockLogic(game).label.includes(english ? "maintenance" : "تعمیرات"),"Paused lobby must display maintenance");
  assert(clockLogic({...game,status:"RUNNING",draw_mode:"AUTO",draw_interval_seconds:5}).kind==="running","Maintenance stopped the running clock");

  let maintenancePaused=false, maintenanceAllowed=true, failRuntime=false, failGames=false,
      failWrite=false, confirmMaintenance=true, delayedRuntime=null, releaseRuntime=null;
  const maintenanceCalls=[],maintenanceToasts=[];
  const controls={
    adminAutopilotMaintenanceBtn:{disabled:true,textContent:""},
    adminAutopilotMaintenanceStatus:{textContent:""}
  };
  const maint=new Function("deps",[
    "const {apiFetch,getEl,showToast,setHint,localizeApiError,window,parseApiDate,renderSystemGameClocks,renderAutopilotReadiness,setInterval,state}=deps;",
    "let systemGameClockTicker=null,systemGameClockLastSync=0,systemGameClockRows=[],systemGameClockRuntimeReady=false,systemGameDrawWorkerReady=false,systemGameClockOffsetMs=0;",
    "let systemClockRefreshSequence=0,autopilotMaintenanceRuntime=null,autopilotMaintenanceBusy=false,autopilotMaintenanceEpoch=0;",
    block("function renderAutopilotMaintenance(", "function renderAdminGames("),
    "return {renderAutopilotMaintenance,saveAutopilotMaintenance,refreshSystemGameClocks,runtime:()=>autopilotMaintenanceRuntime,ready:()=>systemGameClockRuntimeReady,rows:()=>systemGameClockRows};"
  ].join("\n"))({
    async apiFetch(path,options){
      if(options?.method==="PUT"){
        maintenanceCalls.push({path,body:options.body});
        if(failWrite) throw Error("offline");
        maintenancePaused=options.body.paused;
        return {ok:true,paused:maintenancePaused,reset_lobbies:1};
      }
      if(path.includes("/runtime")){
        if(failRuntime)throw Error("runtime unavailable");
        const snapshot={runtime_enabled:true,auto_draw_enabled:true,maintenance_paused:maintenancePaused,can_manage_maintenance:maintenanceAllowed};
        if(delayedRuntime){const wait=delayedRuntime;delayedRuntime=null;await wait;}
        return snapshot;
      }
      if(path.includes("/games?")){
        if(failGames)throw Error("game list unavailable");
        return {server_now:new Date().toISOString(),items:[game]};
      }
      return {levels:[]};
    },
    getEl:id=>controls[id],showToast(...args){maintenanceToasts.push(args);},setHint(){},localizeApiError:String,
    window:{confirm:()=>confirmMaintenance},parseApiDate:v=>new Date(v||NaN),renderSystemGameClocks(){},renderAutopilotReadiness(){},
    setInterval:()=>1,state:{admin:{enabled:true}}
  });
  const control=controls.adminAutopilotMaintenanceBtn;
  await maint.refreshSystemGameClocks();
  assert(maint.ready() && !control.disabled && maint.rows().length===1,"Initial runtime state");
  confirmMaintenance=false;
  await maint.saveAutopilotMaintenance();
  assert(maintenanceCalls.length===0,"Unconfirmed maintenance write");
  confirmMaintenance=true;
  maintenanceAllowed=false;
  await maint.refreshSystemGameClocks();
  assert(control.disabled,"Unauthorized maintenance control");
  await maint.saveAutopilotMaintenance();
  assert(maintenanceCalls.length===0,"Unauthorized maintenance request");
  maintenanceAllowed=true;
  await maint.refreshSystemGameClocks();
  delayedRuntime=new Promise(resolve=>{releaseRuntime=resolve;});
  const oldPoll=maint.refreshSystemGameClocks();
  await maint.saveAutopilotMaintenance();
  assert(maintenanceCalls[0].path==="/mini-api/admin/autopilot/maintenance" && JSON.stringify(maintenanceCalls[0].body)==='{"paused":true}',"Incorrect pause request");
  assert(maint.runtime().maintenance_paused===true && !maint.ready() && !control.disabled,"Pause not confirmed");
  releaseRuntime();await oldPoll;
  assert(maint.runtime().maintenance_paused===true && !maint.ready(),"Old poll resurrected scheduler state");
  failGames=true;
  await maint.refreshSystemGameClocks();
  assert(maint.runtime().maintenance_paused===true && maint.rows().length===1,"Game-list failure erased maintenance or games");
  failGames=false;
  failWrite=true;failRuntime=true;
  await maint.saveAutopilotMaintenance();
  assert(maint.runtime()===null && control.disabled && maintenanceToasts.at(-1)[1]==="error","Ambiguous write should disable until read-back");
  failWrite=false;failRuntime=false;
  await maint.refreshSystemGameClocks();
  await maint.saveAutopilotMaintenance();
  assert(maint.runtime().maintenance_paused===false && maint.ready() && !control.disabled,"Resume not confirmed");
  console.log("AUTOPILOT_MAINTENANCE_UI=PASS");
  console.log("AUTOPILOT_UI_REGRESSION=PASS");
}

const source=fs.readFileSync(process.argv[2]||path.resolve(__dirname,"../../backend/app/static/mini/app.js"),"utf8");
test(source, process.argv[3] || "fa").catch(err=>{console.error(err);process.exitCode=1;});
