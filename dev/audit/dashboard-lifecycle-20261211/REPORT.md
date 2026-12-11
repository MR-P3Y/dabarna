# PR76 Mini App dashboard lifecycle

Base `release/davarna-v1-candidate-20261109` at `5c8e8c9ec61bca3408aa7b43b74f8b954c3b45bb`, including PR75.

## Root cause

When the active list was empty, `syncAutoLiveGame()` returned with the previous selection, purchase controls, last numbers and live subscription still attached. Manual refresh could render that same cache. HTTP snapshot callers also set the selected ID during rendering, which allowed an outstanding request to restore a previous game after selection changed. The purchase response could independently restore the previous receipt card.

## Changes

- The selected game's fresh snapshot reconciles manual and scheduled refresh, WebSocket and fallback polling. The dashboard retires confirmed terminal games, then selects the next active game or shows a waiting state. The dashboard only renders LOBBY or RUNNING snapshots.
- The terminal path clears the selected game's in-page purchase action, journey, numbers, timeline, prize/link panel and return shortcuts. It keeps result data available to card and purchase history, and processes fresh final winner events before removing the live panel. The existing per-user event deduplication remains in place. The winner action opens archived card details.
- Game ID, server event cursor, selected-game revision, request sequence and account checks reject stale responses. A genuinely reopened game is eligible again when the server supplies a newer active snapshot. Transient errors retain the last confirmed state.
- The client sends `unsubscribe_live` and stops polling a retired game. The existing server handler resets its live game ID and last snapshot key for that message. Finance/admin and crypto subscriptions are independent.
- Persian and English changes are equivalent. The script cache version is updated in both HTML entry points. The existing English admin translations were retained when applying the generated change.

## Verification

- Real Chromium with the current HTML, CSS and JavaScript for both languages. Fixtures provided the Telegram session, disposable API responses and browser WebSocket messages. Each language used one document throughout, with completed scenarios for manual winner, Autopilot completion via polling, closed lobby, empty state, next-game selection, concurrent active games, manual refresh, late HTTP, late socket and late successful purchase responses, transient failures, retained card focus/history, and one-time winner notification. Also checked that the admin selection was retained and a newer undo snapshot could reopen a previously ended game.
- The existing bilingual game journey and both localized admin Autopilot Chromium suites passed. All 12 JavaScript regression scripts passed.
- 43 targeted Python regressions passed with Python 3.13 and disposable Redis 7.4.7. They cover PR75 authentication, Autopilot countdown, navigation, active games, recent results and tracking. The existing staging wrapper's short Uvicorn readiness probe timed out locally. The same test selection passed when run directly in the isolated container with a temporary receipts directory.
- The source changes are scoped to Mini App assets. The release base's PR75 authentication, Backend, Bot, database, financial logic, prize calculation and game rules have no changes in this PR.

## Isolated staging command

From the reviewed PR checkout, use Node.js and Playwright 1.65.0. An existing Chrome installation may be used by setting `CHROME_PATH`. Otherwise install the matching Playwright Chromium with its CLI.

```bash
qa="$(mktemp -d /tmp/davarna-pr76.XXXXXX)" &&
npm install --prefix "$qa" --no-save playwright@1.65.0 &&
"$qa/node_modules/.bin/playwright" install chromium &&
PLAYWRIGHT_MODULE="file://$qa/node_modules/playwright/index.mjs" \
  node dev/qa/dashboard-lifecycle-browser.mjs
```

The check binds a loopback-only fixture and does not connect to Telegram or Production. It verifies the dashboard within a single browser document. An authenticated full-stack staging pass remains separate. No Production publication was performed.
