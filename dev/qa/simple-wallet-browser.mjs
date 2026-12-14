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
    let failReceiptOnce = false;
    let failDepositCreateOnce = false;
    let failWithdrawalOnce = false;
    page.on("pageerror", error => errors.push(String(error)));
    try {
      await page.route("**/*", route => {
        const req = route.request();
        const url = new URL(req.url());
        if (url.origin !== origin) return route.abort();
        if (!url.pathname.startsWith("/mini-api/")) return route.continue();
        if (req.method() === "POST") {
          submits.push({path:url.pathname, body:url.pathname.endsWith("/receipt") ? null : req.postDataJSON()});
          if (url.pathname.endsWith("/receipt") && failReceiptOnce) {
            failReceiptOnce = false;
            return route.fulfill({status:503, json:{detail:"Receipt service offline"}});
          }
          if (url.pathname === "/mini-api/deposits" && failDepositCreateOnce) {
            failDepositCreateOnce = false;
            return route.fulfill({status:503, json:{detail:"Unknown deposit outcome"}});
          }
          if (url.pathname === "/mini-api/withdraws" && failWithdrawalOnce) {
            failWithdrawalOnce = false;
            return route.fulfill({status:503, json:{detail:"Unknown withdrawal outcome"}});
          }
          return route.fulfill({json:{id:123}});
        }
        const json = url.pathname.endsWith("/snapshot") ? {game:running,last_event_id:8,my_cards:[],
          state:{...running,called_numbers:[4,6],last_number:6,live_tourna:[{alias:"Al•••",card:12}]}}
          : url.pathname === "/mini-api/deposit-destinations"
            ? {items:[{id:"fixture",title:"Test",card_number:"1111222233334444"}]}
            : {items:[]};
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

      // The flow may be hidden by async wallet refresh; open it explicitly.
      await page.evaluate(() => qa.switchToView("wallet"));
      await page.locator('.wallet-jump-btn[data-target="deposit"]').click();

      // The form must NOT create a deposit without a receipt.
      await page.locator("#depositAmountInput").fill("60000");
      const beforeMissingReceipt = submits.length;
      await page.locator("#submitDepositBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitDepositBtn").disabled);
      assert.equal(submits.length, beforeMissingReceipt);

      // Limit must agree with the live two-step receipt API (10 MiB).
      await page.locator("#depositReceiptFileInput").setInputFiles({
        name: "oversized.png", mimeType: "image/png",
        buffer: Buffer.alloc(10 * 1024 * 1024 + 1),
      });
      await page.locator("#submitDepositBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitDepositBtn").disabled);
      assert.equal(submits.length, beforeMissingReceipt,
        "oversized receipts must be rejected before creating a request");

      // Simulated partial failure: the deposit ID is known, but upload fails.
      const pickerRetry = page.waitForEvent("filechooser");
      await page.locator("#chooseDepositReceiptBtn").click();
      await (await pickerRetry).setFiles({name:"receipt-retry.png",mimeType:"image/png",buffer:photo});
      failReceiptOnce = true;
      await page.locator("#submitDepositBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitDepositBtn").disabled);
      assert.equal(submits.filter(r => r.path === "/mini-api/deposits").length, 2);
      assert.equal(submits.filter(r => r.path.endsWith("/receipt")).length, 2);
      assert.notEqual(await page.locator("#depositReceiptFileInput").inputValue(), "");
      await page.locator("#submitDepositBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitDepositBtn").disabled);
      assert.equal(submits.filter(r => r.path === "/mini-api/deposits").length, 2,
        "retrying a receipt must NEVER create another deposit");
      assert.equal(submits.filter(r => r.path.endsWith("/receipt")).length, 3,
        "retry must target the original deposit ID");
      assert.equal(submits.at(-1).path, "/mini-api/deposits/123/receipt");
      assert.equal(await page.locator("#depositAmountInput").inputValue(), "");


      await page.locator('[data-target="withdraw"]').click();
      assert.equal(await page.locator("#customerDepositFlow").isVisible(), false);
      assert.equal(await page.locator("#withdrawIbanInput").isVisible(), false);
      assert.equal(await page.locator("#withdrawReviewStep").isVisible(), false);
      await page.locator("#withdrawAmountInput").fill(fa ? "۳۰۰۰۰" : "30000");
      await page.locator("#withdrawFullNameInput").fill("Test User");
      await page.locator("#withdrawCardInput").fill("111122223333444");
      await page.locator("#submitWithdrawBtn").click();
      assert.equal(submits.filter(r => r.path === "/mini-api/withdraws").length, 0,
        "an invalid card must never submit a withdrawal");
      await page.locator("#withdrawCardInput").fill(fa ? "۱۱۱۱۲۲۲۲۳۳۳۳۴۴۴۴" : "1111222233334444");
      assert.equal(await page.locator("#withdrawReviewStep").isVisible(), true);
      await page.locator("#submitWithdrawBtn").click();
      await page.waitForFunction(() => document.querySelector("#withdrawSubmitHint").textContent.includes("123") ||
        document.querySelector("#withdrawSubmitHint").textContent.includes("۱۲۳"));
      const {idempotency_key, ...payload} = submits.at(-1).body;
      assert.ok(idempotency_key);
      assert.deepEqual(payload,{amount:30000,full_name:"Test User",iban:null,account_number:null,card_number:"1111222233334444"});

      // If the server's reply is lost, the form must not send a second
      // withdrawal: backend idempotency is only a best-effort PENDING match.
      await page.locator("#withdrawAmountInput").fill("31000");
      await page.locator("#withdrawFullNameInput").fill("Test User");
      await page.locator("#withdrawCardInput").fill("1111222233334444");
      failWithdrawalOnce = true;
      await page.locator("#submitWithdrawBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitWithdrawBtn").disabled);
      const withdrawalsBeforeRetry = submits.filter(r => r.path === "/mini-api/withdraws").length;
      await page.locator("#submitWithdrawBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitWithdrawBtn").disabled);
      assert.equal(submits.filter(r => r.path === "/mini-api/withdraws").length, withdrawalsBeforeRetry,
        "unknown withdrawal outcome must NOT trigger an additional request");
      await page.locator(".wallet-history > summary").click();
      assert.equal(await page.locator("#withdrawRequestsTitle").isVisible(), true);

      await page.evaluate(game => { qa.switchToView("games"); qa.drawGames([game]); }, lobby);
      assert.equal(await page.locator("#gamesOverview").isVisible(), false);
      assert.equal(await page.locator("#gamesList .open-btn").isVisible(), true);
      assert.equal(await page.locator("#gamesList .game-rule-brief").isVisible(), true,
        "win rule must remain visible before buying, even with details collapsed");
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
      // A timeout before receiving a deposit ID must fail closed, not issue
      // another POST on the next tap.
      await page.evaluate(() => qa.switchToView("wallet"));
      await page.locator('[data-target="deposit"]').click();
      await page.locator("#depositAmountInput").fill("70000");
      const pickerUnknown = page.waitForEvent("filechooser");
      await page.locator("#chooseDepositReceiptBtn").click();
      await (await pickerUnknown).setFiles({name:"receipt-unknown.png",mimeType:"image/png",buffer:photo});
      failDepositCreateOnce = true;
      await page.locator("#submitDepositBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitDepositBtn").disabled);
      const createsBeforeRetry = submits.filter(r => r.path === "/mini-api/deposits").length;
      await page.locator("#submitDepositBtn").click();
      await page.waitForFunction(() => !document.querySelector("#submitDepositBtn").disabled);
      assert.equal(submits.filter(r => r.path === "/mini-api/deposits").length, createsBeforeRetry,
        "ambiguous deposit creation must NOT retry automatically");

      assert.deepEqual(errors,[]);
      console.log(`PASS ${language}: wallet choice, upload retry, ambiguous finance responses, visible win rule, live Tourna`);
    } finally { await page.close(); }
  }
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}
