// Browser regression for the customer wallet and dashboard, with local-only requests.
import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import {fileURLToPath} from "node:url";

const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || "playwright");
const root = fileURLToPath(new URL("../../backend/app/static/mini/", import.meta.url));
const server = http.createServer((req, res) => {
  const name = new URL(req.url, "http://localhost").pathname.replace(/^\/mini\//, "");
  const file = path.resolve(root, name);
  if (!file.startsWith(path.resolve(root) + path.sep) || !fs.existsSync(file)) return res.writeHead(404).end();
  res.setHeader("Content-Type", {".html":"text/html", ".css":"text/css", ".mjs":"application/javascript",
    ".js":"application/javascript"}[path.extname(file)] || "application/octet-stream");
  let body = fs.readFileSync(file);
  if (["app.js", "app.en.js"].includes(name)) {
    body = body.toString().replace("boot().catch((err) => {", "Promise.resolve().catch((err) => {")
      .replace("  let authOk = false;", "  hideSplash(); return;\n  let authOk = false;")
      + "\nwindow.qa={boot,state,switchToView,drawDepositDestinations,drawGames,openLiveGame};";
  }
  res.end(body);
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const browser = await chromium.launch({executablePath:process.env.CHROME_PATH || undefined});
const lobby = {id:49, status:"LOBBY", display_code:"GAME-49", game_rule:"LINE", card_layout_version:2, card_price:5000};
const running = {...lobby, id:50, status:"RUNNING", display_code:"GAME-50"};
const photo = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aXVwAAAAASUVORK5CYII=", "base64");

try {
  for (const language of ["fa", "en"]) {
    const fa = language === "fa";
    const page = await browser.newPage({viewport:{width:360,height:800}, isMobile:true, hasTouch:true,
      userAgent:"Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/131.0 Mobile Safari/537.36"});
    const errors = [];
    const submits = [];
    page.on("pageerror", error => errors.push(String(error)));
    try {
      await page.route("**/*", route => {
        const req = route.request();
        const url = new URL(req.url());
        if (url.origin !== origin) return route.abort();
        if (!url.pathname.startsWith("/mini-api/")) return route.continue();
        if (req.method() === "POST") {
          submits.push({path:url.pathname, body:url.pathname.endsWith("/receipt") ? null : req.postDataJSON()});
          return route.fulfill({json:{id:123}});
        }
        const json = url.pathname.endsWith("/snapshot") ? {game:running,last_event_id:8,my_cards:[],
          state:{...running,called_numbers:[4,6],last_number:6,live_tourna:[{alias:"Al•••",card:12}]}} : {items:[]};
        return route.fulfill({json});
      });
      await page.goto(origin+"/mini/"+(fa ? "index.html" : "en.html"));
      await page.waitForFunction(() => window.qa);
      await page.evaluate(async () => {
        Object.assign(qa.state,{currentUserId:2,token:"OFFLINE",tokenExp:9999999999,authReady:true});
        await qa.boot();
        qa.switchToView("wallet");
        qa.drawDepositDestinations({items:[{id:"fixture",title:"Test",card_number:"1111222233334444"}]});
      });

      assert.equal(await page.locator("#customerWithdrawFlow").isVisible(), false);
      assert.equal(await page.locator("#depositDestinationSelect").isVisible(), false);
      assert.equal(await page.locator("#depositReceiptFileInput").isVisible(), false);
      assert.equal(await page.locator("#depositReceiptFileInput").getAttribute("accept"), "image/*");
      assert.match(await page.locator("#chooseDepositReceiptBtn").textContent(), fa ? /انتخاب عکس رسید/ : /Choose receipt photo/);
      const chooser = page.waitForEvent("filechooser");
      await page.locator("#chooseDepositReceiptBtn").click();
      await (await chooser).setFiles({name:"receipt.png",mimeType:"image/png",buffer:photo});
      await page.locator("#receiptPreview img").waitFor({state:"visible",timeout:4000});
      assert.match(await page.locator("#depositSubmitHint").textContent(),fa ? /ثبت واریز/ : /Submit deposit/);
      await page.locator("#depositAmountInput").fill(fa ? "۵۰۰۰۰" : "50000");
      await page.locator("#submitDepositBtn").evaluate(button => { button.click(); button.click(); });
      await page.waitForFunction(() => document.querySelector("#depositSubmitHint").textContent.includes("123") ||
        document.querySelector("#depositSubmitHint").textContent.includes("۱۲۳"));
      assert.deepEqual(submits.slice(0,2), [
        {path:"/mini-api/deposits",body:{amount:50000,destination_id:"fixture"}},
        {path:"/mini-api/deposits/123/receipt",body:null},
      ]);

      await page.locator('[data-target="withdraw"]').click();
      assert.equal(await page.locator("#customerDepositFlow").isVisible(), false);
      assert.equal(await page.locator("#withdrawIbanInput").isVisible(), false);
      assert.equal(await page.locator("#withdrawReviewStep").isVisible(), false);
      await page.locator("#withdrawAmountInput").fill(fa ? "۳۰۰۰۰" : "30000");
      await page.locator("#withdrawFullNameInput").fill("Test User");
      await page.locator("#withdrawCardInput").fill("111122223333444");
      await page.locator("#submitWithdrawBtn").click();
      assert.equal(submits.length,2);
      await page.locator("#withdrawCardInput").fill(fa ? "۱۱۱۱۲۲۲۲۳۳۳۳۴۴۴۴" : "1111222233334444");
      assert.equal(await page.locator("#withdrawReviewStep").isVisible(), true);
      await page.locator("#submitWithdrawBtn").click();
      await page.waitForFunction(() => document.querySelector("#withdrawSubmitHint").textContent.includes("123") ||
        document.querySelector("#withdrawSubmitHint").textContent.includes("۱۲۳"));
      const {idempotency_key, ...payload} = submits.at(-1).body;
      assert.ok(idempotency_key);
      assert.deepEqual(payload,{amount:30000,full_name:"Test User",iban:null,account_number:null,card_number:"1111222233334444"});
      await page.locator(".wallet-history > summary").click();
      assert.equal(await page.locator("#withdrawRequestsTitle").isVisible(), true);

      await page.evaluate(game => { qa.switchToView("games"); qa.drawGames([game]); }, lobby);
      assert.equal(await page.locator("#gamesOverview").isVisible(), false);
      assert.equal(await page.locator("#gamesList .open-btn").isVisible(), true);
      assert.equal(await page.locator("#gamesList .rule-chip-v2").isVisible(), false);
      await page.locator("#gamesList .game-info-details > summary").click();
      await page.evaluate(game => qa.drawGames([game]), lobby);
      assert.equal(await page.locator("#gamesList .rule-chip-v2").isVisible(), true);
      await page.evaluate(games => qa.drawGames(games), [lobby,running]);
      assert.equal(await page.locator("#gamesOverview").isVisible(), true);
      await page.evaluate(() => qa.openLiveGame(50,{announce:false}));
      assert.equal(await page.locator("#liveState .tourna-result").isVisible(), true);
      assert.equal(await page.locator("#liveEvents").isVisible(), false);
      await page.locator("#liveDetailPanel > summary").click();
      assert.equal(await page.locator("#liveDetailPanel").evaluate(el => el.open), true);
      assert.deepEqual(errors,[]);
      console.log(`PASS ${language}: wallet choice, in-app file picker, payment payloads, compact games and live Tourna`);
    } finally { await page.close(); }
  }
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}
