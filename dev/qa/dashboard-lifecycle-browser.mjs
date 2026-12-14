// Real Chromium, actual bilingual Mini App assets, disposable HTTP and socket fixtures.
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = fileURLToPath(new URL("../../backend/app/static/mini/", import.meta.url));
const server = http.createServer((req, res) => {
  const name = decodeURIComponent(new URL(req.url, "http://localhost").pathname).replace(/^\/mini\//, "");
  const file = path.resolve(root, name);
  if (!file.startsWith(path.resolve(root) + path.sep) || !fs.existsSync(file)) return res.writeHead(404).end();
  const ext = path.extname(file);
  res.setHeader("Content-Type", {".js":"application/javascript",".mjs":"application/javascript",
    ".html":"text/html",".css":"text/css",".woff2":"font/woff2"}[ext] || "application/octet-stream");
  let content = fs.readFileSync(file);
  if (["app.js", "app.en.js"].includes(name)) {
    content = content.toString().replace("boot().catch((err) => {", "Promise.resolve().catch((err) => {")
      .replace("  let authOk = false;", "  hideSplash(); return;\n  let authOk = false;");
    content += "\nwindow.qa = {state, boot, refreshGames, startMiniSocket, enterCardFocus, exitCardFocus, switchToView, buySelectedGame};";
  }
  res.end(content);
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const browser = await chromium.launch({ headless:true, executablePath:process.env.CHROME_PATH || undefined });
const called = [7, 42];
const game = (id, status, execution_source = "MANUAL", rule = "FULL_CARD") => ({
  id, status, execution_source, card_price: 5000, card_layout_version: 2, game_rule: rule,
  display_code: `FIXTURE-${id}`, prize_pool: 30000,
});
const numbers = [1,0,20,0,40,0,60,0,80,2,0,21,0,41,0,61,0,81,3,0,22,0,42,0,62,0,82];
const card = { game_id: 101, card_id: 701, display_serial: 1, numbers,
  game_status: "ENDED", purchase_id: 501, card_layout_version: 2, game_rule: "FULL_CARD" };
function snap(game, eventId, events = []) {
  const draws = game.status === "LOBBY" ? [] : called;
  return { game, state: { status:game.status, game_rule:game.game_rule, card_layout_version:2,
    called_numbers:draws, last_number:draws.at(-1), my_cards_count: game.id === 101 ? 1 : 0,
    live_link_url: "https://example.invalid/test-stream" }, last_event_id:eventId, recent_events:events,
    my_cards: game.id === 101 ? [{...card, game_rule:game.game_rule}] : [] };
}
const event = (id, game_id, kind, payload = {}) => ({id,game_id,kind,payload,created_at:"2026-12-11T12:00:00Z"});
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

async function scenario(language) {
  const page = await browser.newPage({ viewport:{width:390,height:844} });
  const errors = [], sent = [], snapshots = new Map(), writes = [];
  let games = [game(101,"LOBBY")], ws = null, disconnected = false, fail = false, heldSnapshot, heldBuy;
  let navigations = 0;
  snapshots.set(101,snap(games[0],10));
  page.on("pageerror", error => errors.push(String(error)));
  page.on("framenavigated", frame => { if (frame === page.mainFrame()) navigations++; });
  await page.routeWebSocket("**/mini-api/ws", socket => {
    if (disconnected) return socket.close();
    ws = socket;
    socket.onMessage(raw => {
      const msg = JSON.parse(raw);
      sent.push(msg);
      if (msg.type === "auth") socket.send(JSON.stringify({type:"connected"}));
    });
  });
  await page.route("**/*", async route => {
    const url = new URL(route.request().url()), pathname = url.pathname;
    if (url.origin !== origin) return route.abort();
    if (!pathname.startsWith("/mini-api/")) return route.continue();
    let value = {items:[]}, status = 200;
    if (pathname === "/mini-api/games") {
      value = {items: structuredClone(games), server_time_utc: new Date().toISOString()};
      if (fail) status = 503;
    } else if (pathname === "/mini-api/me/active-games") {
      value = {items:games.map(g => ({game_id:g.id,status:g.status,card_count:1}))};
      if (fail) status = 503;
    } else if (pathname === "/mini-api/games/recent-results") {
      value = {items:[...snapshots.values()].filter(s => s.game.status === "ENDED").map(s => ({
        game_id:s.game.id, display_code:s.game.display_code, game_rule:s.game.game_rule, winners:[]
      }))};
    } else if (pathname === "/mini-api/me/cards") {
      value = {items:[{...card, game_status:snapshots.get(101).game.status}]};
    } else if (pathname === "/mini-api/me/wallet") {
      value = {balance:100000};
    } else if (/\/games\/\d+\/(snapshot|events|buy)$/.test(pathname)) {
      const [id, action] = pathname.split("/").slice(-2);
      const current = snapshots.get(Number(id));
      if (action === "buy") {
        writes.push(Number(id));
        if (heldBuy) {
          const pending = heldBuy;
          heldBuy = null;
          pending.started.resolve();
          await pending.release.promise;
        }
        value = {purchase_id:501};
      } else if (action === "events") {
        value = (current?.recent_events || []).filter(e => e.id > Number(url.searchParams.get("after_id")));
      } else {
        value = structuredClone(current);
        if (!value) status = 404;
        if (fail) status = 503;
        if (heldSnapshot && Number(id) === 101 && url.searchParams.get("events_limit") !== "1") {
          const pending = heldSnapshot;
          heldSnapshot = null;
          pending.started.resolve();
          await pending.release.promise;
        }
      }
    }
    await route.fulfill({ json:value ?? {}, status });
  });
  const selected = id => page.waitForFunction(id => qa.state.selectedGameId === id, id);
  const hidden = id => page.locator(id).waitFor({state:"hidden"});
  const visible = id => page.locator(id).waitFor({state:"visible"});
  const send = snapshot => ws.send(JSON.stringify({type:"live_snapshot",game_id:snapshot.game.id,snapshot}));
  const refresh = () => page.evaluate(() => qa.refreshGames({manual:true}));
  try {
    await page.goto(origin + "/mini/" + (language === "fa" ? "index.html" : "en.html"));
    await page.waitForFunction(() => window.qa);
    await page.evaluate(async () => {
      qa.state.currentUserId = 8;
      qa.state.token = "OFFLINE";
      qa.state.tokenExp = 9999999999;
      qa.state.authReady = true;
      await qa.boot();
      qa.startMiniSocket();
    });
    await refresh();
    await selected(101);
    await page.locator("#buyCardsBtn").click();
    await visible("#purchaseComplete");
    assert.deepEqual(writes, [101]);

    // A real socket advances LOBBY -> RUNNING while a stale HTTP response is in flight.
    const pending = heldSnapshot = { started:deferred(), release:deferred() };
    const refreshing = refresh();
    await pending.started.promise;
    games = [game(101,"RUNNING"),game(102,"RUNNING","SYSTEM")];
    snapshots.set(101,snap(games[0],11));
    snapshots.set(102,snap(games[1],20));
    send(snapshots.get(101));
    await hidden("#buyActionForm");
    pending.release.resolve();
    await refreshing;
    await refresh();
    await selected(101);
    assert.equal(await page.locator("#liveState .last-number-pop").innerText(), "42");

    // LINE focus mode works for manual and system games; Tourna is server-authored.
    for (const source of ["MANUAL", "SYSTEM"]) {
      const line = snap(game(101,"RUNNING",source,"LINE"),11);
      line.state.live_tourna = [{card:1,alias:"Fixture"}];
      await page.evaluate(snapshot => { qa.switchToView("cards",{skipCardsRefresh:true}); qa.enterCardFocus(snapshot); }, line);
      await visible("#focusReadout");
      await visible("#focusRows");
      await visible("#focusTourna");
      assert.match(await page.locator("#focusRows").innerText(), language === "fa" ? /ردیف/ : /Row/);
      assert.equal(await page.locator("#focusGrid [data-slot]").count(), 27);
      await page.evaluate(() => qa.exitCardFocus(false));
    }
    await page.evaluate(() => qa.switchToView("cards",{skipCardsRefresh:true}));
    assert.equal(await page.locator("details:has(#cardsHistoryList)").getAttribute("open"), null);
    assert.equal(await page.locator("details:has(#cardsWinsTimeline)").getAttribute("open"), null);
    await page.locator("details:has(#cardsHistoryList) > summary").click();
    await visible("#cardsHistoryList");
    await page.locator("details:has(#cardsHistoryList) > summary").click();
    await page.evaluate(() => qa.switchToView("games"));

    // Keep an active card focused through an API outage.
    await page.evaluate(snapshot => { qa.switchToView("cards"); qa.enterCardFocus(snapshot); }, snapshots.get(101));
    await visible("#focusReadout");
    fail = true;
    await assert.rejects(refresh());
    await selected(101);
    await visible("#focusReadout");
    fail = false;

    // Manual game completion with a winner, plus a second delayed HTTP snapshot.
    const delayed = heldSnapshot = { started:deferred(), release:deferred() };
    const stale = refresh();
    await delayed.started.promise;
    const final = snap(game(101,"ENDED"),13,[
      event(12,101,"PRIZE_ROW",{winner_user_ids:[8],winner_card_ids:[701]}),
      event(13,101,"GAME_ENDED"),
    ]);
    snapshots.set(101,final);
    games = [game(102,"RUNNING","SYSTEM")];
    await page.evaluate(() => { qa.state.admin.selectedGameId = 101; });
    send(final);
    await selected(102);
    assert.equal(await page.evaluate(() => qa.state.admin.selectedGameId), 101);
    await hidden("#focusReadout");
    await visible("#winnerModal");
    delayed.release.resolve();
    await stale;
    await page.locator("#winnerGameBtn").click();
    await visible("#historyModal");
    await page.waitForFunction(() => /2/.test(
      document.querySelector("#historyModalMeta")?.textContent || ""
    ), null, {timeout:8000});
    assert.match(await page.locator("#historyModalMeta").innerText(), /2/);
    await page.locator("#historyCloseBtn").click();
    await page.evaluate(() => { qa.exitCardFocus(false); qa.switchToView("games"); });
    await hidden("#purchaseComplete");
    send(snap(game(101,"RUNNING"),11));
    send(final);
    await selected(102);
    await hidden("#winnerModal");
    assert.ok(sent.some(m => m.type === "unsubscribe_live"));
    assert.ok(sent.some(m => m.type === "subscribe_live" && m.game_id === 102));

    // The fallback poll retires an Autopilot game without reconnecting the page.
    disconnected = true;
    ws.close();
    snapshots.set(102,snap(game(102,"ENDED","SYSTEM"),21,[event(21,102,"GAME_ENDED")]));
    games = [];
    await selected(0);
    await hidden("#gameJourney");
    assert.equal(await page.locator("#gameTimeline").innerText(), "");
    assert.equal(await page.locator("#liveInsights").innerText(), "");
    assert.equal(await page.locator("#liveEvents").innerText(), "");
    assert.equal(await page.locator("#liveState .last-number-pop").count(), 0);
    assert.equal(await page.locator("#liveLinkAnchor").getAttribute("href"), null);
    assert.match(await page.locator("#liveState").innerText(), language === "fa" ? /در انتظار بازی فعال/ : /Waiting for an active game/);
    await page.locator("#pastGamesPanel > summary").click();
    await page.locator('[data-result-game="101"]').waitFor({state:"visible"});

    games = [game(103,"LOBBY")];
    snapshots.set(103,snap(games[0],30));
    await page.locator("#refreshGamesBtn").click();
    await selected(103);
    await visible("#gameJourney");

    // The response to a purchase may be valid even though the game was closed meanwhile.
    const purchase = heldBuy = { started:deferred(), release:deferred() };
    const purchaseAttempt = page.evaluate(() => qa.buySelectedGame());
    await purchase.started.promise;
    games = [];
    snapshots.set(103,snap(game(103,"ENDED"),31,[event(31,103,"GAME_LOBBY_CLOSED")]));
    await page.locator("#refreshGamesBtn").click();
    await selected(0);
    purchase.release.resolve();
    await purchaseAttempt;
    await hidden("#purchaseComplete");
    await hidden("#gameJourney");
    assert.deepEqual(writes,[101,103]);

    // An actual admin undo is represented by a higher event cursor on a newly active game.
    games = [game(102,"RUNNING","SYSTEM")];
    snapshots.set(102,snap(games[0],22,[event(22,102,"NUMBER_UNDONE")]));
    await refresh();
    await selected(102);
    snapshots.set(102,snap(game(102,"ENDED","SYSTEM"),21,[event(21,102,"GAME_ENDED")]));
    await refresh();
    await selected(102);
    assert.deepEqual(errors,[]);
    assert.equal(navigations,1,"all transitions must occur within the same document");
    console.log(`PASS ${language}: lobby/running/manual end, Autopilot polling, cancellation, multi-game switch, manual refresh, delayed responses, focus, history, winner dedup and outage`);
  } finally { await page.close(); }
}

try {
  for (const language of ["fa","en"]) await scenario(language);
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}
