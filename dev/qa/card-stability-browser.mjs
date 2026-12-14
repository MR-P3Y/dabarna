// Run actual Mini App code in Chromium with local-only HTTP data.
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import {fileURLToPath} from "node:url";
const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = fileURLToPath(new URL("../../backend/app/static/mini/", import.meta.url));
const server = http.createServer((req,res) => {
  const name = new URL(req.url,"http://localhost").pathname.replace(/^\/mini\//,"");
  const file = path.resolve(root,name);
  if (!file.startsWith(path.resolve(root)+path.sep) || !fs.existsSync(file)) return res.writeHead(404).end();
  res.setHeader("Content-Type",{".html":"text/html",".css":"text/css",".mjs":"application/javascript",".js":"application/javascript"}[path.extname(file)] || "application/octet-stream");
  let body = fs.readFileSync(file);
  if (["app.js","app.en.js"].includes(name)) {
    body = body.toString().replace("boot().catch((err) => {","Promise.resolve().catch((err) => {")
      .replace("  let authOk = false;","  hideSplash(); return;\n  let authOk = false;")
      + "\nwindow.qa={boot,state,refreshCards,enterCardFocus,switchToView,handleMiniSocketMessage,openLiveGame,openHistoryModalForGame,openForumGameLink,openAdminWinnerCardModal,showAdminWinnerPopup,renderAdminAutopilotConfig,showAdminWorkspace,syncAdminWorkspaceAccess,jumpToAdminSectionV2};";
  }
  res.end(body);
});
await new Promise(resolve => server.listen(0,"127.0.0.1",resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined});
const a = [2,12,0,32,42,0,0,0,87,0,16,28,0,0,0,60,70,88,9,18,0,0,49,55,65,0,0];
const b = [0,11,23,0,0,59,0,74,85,0,17,25,34,0,0,62,78,0,4,0,0,36,40,0,64,0,86];
const cards = [a,b].map((numbers,i) => ({card_id:i+1,game_id:50,game_status:"RUNNING",display_serial:i+1,numbers}));
const game = {id:50,status:"RUNNING",game_rule:"FULL_CARD",card_layout_version:2};
let eventId = 0, called = [], mismatch = false, tourna = [], failCards = false, failSnapshot = false;
function snapshot() {
  const variant = a.slice();
  // Exchange a blank and a number in the same column while keeping a valid card shape.
  [variant[0],variant[9],variant[2],variant[11]] = [0,2,28,0];
  return {game,state:{...game,called_numbers:called,last_number:called.at(-1),row_winner_card_ids:[1],live_tourna:tourna},
    last_event_id:eventId,my_cards:mismatch ? [{...cards[0],numbers:variant},cards[1]] : cards};
}
async function layout(grid, expected) {
  const actual = await grid.locator(".num-chip").evaluateAll(cells => cells.map(el => ({
    number:Number(el.textContent), x:el.offsetLeft, y:el.offsetTop,
  })));
  assert.equal(actual.length,27);
  assert.deepEqual(actual.map(cell => cell.number),expected);
  assert.equal(actual.filter(cell => cell.number > 0).length,15);
  for (let row=0; row<3; row++) {
    for (let col=0; col<9; col++) {
      const current = actual[row*9+col];
      assert.equal(current.x,actual[col].x);
      assert.equal(current.y,actual[row*9].y);
      if (col) assert.ok(current.x > actual[row*9+col-1].x);
    }
    if (row) assert.ok(actual[row*9].y > actual[(row-1)*9].y);
  }
  return actual;
}
try {
  for (const language of ["fa","en"]) {
    eventId=0; called=[]; mismatch=false; tourna=[]; failCards=false; failSnapshot=false; game.game_rule='FULL_CARD';
    const page = await browser.newPage({viewport:{width:390,height:844}});
    const errors = [];
    const layoutErrors = [];
    page.on("pageerror",error => errors.push(String(error)));
    page.on("console",message => {
      if (message.type() === "error" && message.text().includes("card layout mismatch")) layoutErrors.push(message.text());
    });
    try {
      await page.route("**/*",route => {
        const url=new URL(route.request().url());
        if (url.origin!==origin) return route.abort();
        if (!url.pathname.startsWith("/mini-api/")) return route.continue();
        if ((failCards && url.pathname.endsWith("/me/cards")) ||
            (failSnapshot && url.pathname.endsWith("/snapshot"))) return route.fulfill({status:503,json:{detail:"Fixture outage"}});
        const json=url.pathname.endsWith("/snapshot") ? snapshot() :
          url.pathname.endsWith("/me/cards") ? {items:cards} :
          url.pathname.endsWith("/admin/games/50/cards/1") ? cards[0] : {items:[]};
        return route.fulfill({json});
      });
      await page.goto(origin+"/mini/"+(language==="en"?"en.html":"index.html"));
      await page.waitForFunction(() => window.qa);
      await page.evaluate(async () => {
        qa.state.currentUserId=8;
        qa.state.token="OFFLINE";
        qa.state.tokenExp=9999999999;
        qa.state.authReady=true;
        await qa.boot();
        qa.switchToView("cards",{skipCardsRefresh:true});
        await qa.refreshCards({silent:true});
      });
      const count = id => page.locator(id).textContent().then(s => Number(s.replace(/[۰-۹]/g, c => "۰۱۲۳۴۵۶۷۸۹".indexOf(c))));
      assert.equal(await count("#cardsOverviewCount"),2);
      assert.equal(await count("#cardsOverviewGames"),1);
      const numbersDisclosure = page.locator("details:has(#cardsCalledStream)");
      assert.equal(await numbersDisclosure.getAttribute("open"),null);
      await numbersDisclosure.locator("summary").click();
      assert.notEqual(await numbersDisclosure.getAttribute("open"),null);
      await page.evaluate(() => qa.refreshCards({silent:true}));
      assert.notEqual(await numbersDisclosure.getAttribute("open"),null);
      await numbersDisclosure.locator("summary").click();
      const first=page.locator("#cardsActiveList .mini-card-grid").nth(0);
      const second=page.locator("#cardsActiveList .mini-card-grid").nth(1);
      const initial=await layout(first,a);
      await layout(second,b);
      const syncStatus=page.locator("#cardsSyncStatus");
      assert.equal(await syncStatus.getAttribute("data-sync-state"),"ready");
      const lastComplete=await page.locator("#cardsSyncTime").textContent();
      assert.ok(lastComplete);
      failCards=true;
      await assert.rejects(page.evaluate(() => qa.refreshCards({silent:false})));
      assert.equal(await syncStatus.getAttribute("data-sync-state"),"error");
      assert.equal(await page.locator("#cardsSyncTime").textContent(),lastComplete);
      await layout(first,a);
      failCards=false;
      failSnapshot=true;
      await page.evaluate(() => qa.refreshCards({silent:true}));
      assert.equal(await syncStatus.getAttribute("data-sync-state"),"partial");
      failSnapshot=false;
      await page.evaluate(() => qa.refreshCards({silent:true}));
      assert.equal(await syncStatus.getAttribute("data-sync-state"),"ready");
      await layout(first,a);
      for (const value of [2,12,28,42]) {
        called=[...called,value]; eventId++;
        await page.evaluate(() => qa.refreshCards({silent:true}));
        assert.deepEqual(await layout(first,a),initial);
        await layout(second,b);
        assert.equal(await first.locator(".num-chip.called").count(),called.filter(n => a.includes(n)).length);
      }
      mismatch=true;
      await page.evaluate(() => qa.refreshCards({silent:true}));
      assert.equal(await first.locator(".num-chip").count(),0,"conflicting snapshot must suppress the grid");
      assert.ok(layoutErrors.length);
      await layout(second,b);
      mismatch=false;
      eventId++;
      await page.evaluate(snap => qa.enterCardFocus(snap),snapshot());
      const focus=page.locator("#focusGrid");
      await layout(focus,a);
      const theme = await page.locator("html").getAttribute("data-theme");
      await page.locator("#themeBtn").evaluate(button => button.click());
      assert.notEqual(await page.locator("html").getAttribute("data-theme"),theme);
      await layout(focus,a);
      called=[...called,87,60]; eventId+=2;
      await page.evaluate(snap => qa.handleMiniSocketMessage({data:JSON.stringify({type:"live_snapshot",game_id:50,snapshot:snap})}),snapshot());
      await layout(focus,a);
      assert.equal(await focus.locator(".num-chip.called").count(),called.filter(n => a.includes(n)).length);
      await page.locator("#exitCardFocus").click();
      game.game_rule = "LINE";
      await page.evaluate(() => qa.openLiveGame(50,{announce:false}));
      tourna = [{card:1, alias:"Al•••", my_card_id:1}, {card:73, alias:"Be•••", my_card_id:null}];
      const deliver = snap => page.evaluate(snap => qa.handleMiniSocketMessage({
        data:JSON.stringify({type:"live_snapshot",game_id:50,snapshot:snap})
      }),snap);
      eventId++;
      await deliver(snapshot());
      const liveTourna = page.locator("#liveState .tourna-result");
      assert.equal(await liveTourna.count(),1);
      assert.match(await liveTourna.textContent(),language === "en" ? /Game continues/ : /بازی ادامه دارد/);
      assert.match(await liveTourna.textContent(),/Be•••/);
      assert.equal(await page.locator("#liveState .tourna-fresh").count(),1);
      await deliver(snapshot());
      assert.equal(await page.locator("#liveState .tourna-fresh").count(),0);
      await page.evaluate(async () => {
        qa.switchToView("cards",{skipCardsRefresh:true});
        await qa.refreshCards({silent:true});
      });
      const cardsTourna = page.locator("#cardsActiveList .tourna-result");
      assert.match(await cardsTourna.textContent(),/Be•••/);
      const ownLabel = page.locator("#cardsActiveList .card-pro").first().locator(".winner-kind-pill");
      assert.match(await ownLabel.textContent(),language === "en" ? /Your card won Tourna/ : /کارت شما برنده/);
      await layout(first,a);
      // Valid stable v2 card fixture: LINE focus uses server Tourna for both sources.
      for (const source of ["MANUAL","SYSTEM"]) {
        game.execution_source = source;
        eventId++;
        await page.evaluate(snap => qa.enterCardFocus(snap),snapshot());
        await page.locator("#focusReadout").waitFor({state:"visible"});
        await layout(focus,a);
        assert.match(await page.locator("#focusRows").innerText(),language === "en" ? /Row/ : /ردیف/);
        assert.equal((await page.locator("#focusRows").innerText()).split(" · ").length,3);
        assert.match(await page.locator("#focusTourna").textContent(),/Be•••/);
        await page.locator("#exitCardFocus").click();
      }
      const history = page.locator("details:has(#cardsHistoryList)");
      const wins = page.locator("details:has(#cardsWinsTimeline)");
      assert.equal(await history.getAttribute("open"),null);
      assert.equal(await wins.getAttribute("open"),null);
      await history.locator("summary").click();
      assert.notEqual(await history.getAttribute("open"),null);
      await history.locator("summary").click();
      await wins.locator("summary").click();
      await page.locator("#winsGameFilter").waitFor({state:"visible"});
      await wins.locator("summary").click();
      tourna=[];
      eventId++;
      await page.waitForFunction(() => !document.querySelector("#cardsActiveList .tourna-result"));
      await deliver(snapshot());
      assert.equal(await liveTourna.count(),0);
      game.game_rule = "FULL_CARD";
      await page.evaluate(() => qa.openHistoryModalForGame(50));
      await layout(page.locator("#historyModal .mini-card-grid").first(),a);
      await page.locator("#historyCloseBtn").click();
      await page.evaluate(() => {
        qa.state.admin.enabled = true;
        qa.showAdminWinnerPopup({id:42,game_id:50,kind:"PRIZE_ROW",payload:{winner_card_ids:[1]}});
        return qa.openAdminWinnerCardModal(50,1);
      });
      await layout(page.locator("#adminWinnerCardPanel .mini-card-grid"),a);
      await page.evaluate(() => qa.renderAdminAutopilotConfig({items:["LOW","MEDIUM","HIGH"].map((level,i) => ({
        level, draw_interval_seconds:[1,6,15][i], game_rule:"LINE", scheduler_mode:"AUTO",
      }))}));
      const speeds = ["1","2","3","4","5","6","7","8","9","10","15"];
      for (const level of ["LOW","MEDIUM","HIGH"]) {
        assert.deepEqual(await page.locator(`#autopilotDrawInterval_${level} option`).evaluateAll(options => options.map(o=>o.value)),speeds);
      }
      assert.deepEqual(await Promise.all(["LOW","MEDIUM","HIGH"].map(level =>
        page.locator(`#autopilotDrawInterval_${level}`).inputValue())),["1","6","15"]);
      assert.deepEqual(await page.locator("#adminAutoDrawInterval option").evaluateAll(options => options.map(o=>o.value)),speeds);
      await page.locator('#adminWinnerModal [data-admin-winner-action="close"]').first().click();
      // Workspace selection must not change authorization or remove existing controls.
      await page.evaluate(() => {
        qa.state.admin.enabled = true;
        qa.state.admin.canManageSuperSettings = false;
        qa.switchToView("admin");
      });
      const selectedWorkspace = () => page.locator("#adminWorkspaceNav button[aria-pressed=true]").getAttribute("data-admin-category");
      const checkWorkspace = async expected => {
        assert.equal(await selectedWorkspace(),expected);
        const visibleGroups = await page.locator("[data-admin-workspace]:not([hidden])").evaluateAll(nodes => [...new Set(nodes.map(n => n.dataset.adminWorkspace))]);
        assert.deepEqual(visibleGroups,[expected]);
      };
      await checkWorkspace("overview");
      assert.equal(await page.locator('[data-admin-category="super"]').isVisible(),false);
      assert.equal(await page.evaluate(() => qa.showAdminWorkspace("super")),false);
      for (const category of ["games","finance","users","monitoring","overview"]) {
        await page.locator('[data-admin-category="'+category+'"]').click();
        await checkWorkspace(category);
      }
      await page.evaluate(() => qa.jumpToAdminSectionV2("adminWithdrawsList"));
      await checkWorkspace("finance");
      assert.equal(await page.locator("details:has(#adminWithdrawsList)").getAttribute("open"),"");
      await page.evaluate(() => {
        qa.state.admin.canManageSuperSettings = true;
        qa.syncAdminWorkspaceAccess();
      });
      await page.locator('[data-admin-category="super"]').click();
      await checkWorkspace("super");
      await page.evaluate(() => {
        qa.state.admin.canManageSuperSettings = false;
        qa.syncAdminWorkspaceAccess();
      });
      await checkWorkspace("overview");
      assert.equal(await page.locator("#superAdminSection").isVisible(),false);
      assert.equal(await page.evaluate(() => qa.openForumGameLink("bad")),false);
      await page.evaluate(() => {qa.state.authReady=false;});
      assert.equal(await page.evaluate(() => qa.openForumGameLink("50")),false);
      await page.evaluate(() => {qa.state.authReady=true;});
      assert.equal(await page.evaluate(() => qa.openForumGameLink("50")),true);
      assert.equal(await page.evaluate(() => qa.state.selectedGameId),50);
      game.status="ENDED";
      assert.equal(await page.evaluate(() => qa.openForumGameLink("50")),true);
      assert.equal(await page.locator("#historyModal").getAttribute("aria-hidden"),"false");
      await page.locator("#historyCloseBtn").click();
      game.status="RUNNING";
      await page.evaluate(() => qa.switchToView("cards",{skipCardsRefresh:true}));
      assert.deepEqual(errors,[]);
      console.log(`PASS ${language}: active cards, refresh, focus WebSocket, theme, history, winner grid and mismatch rejection`);
    } finally { await page.close(); }
  }
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}
