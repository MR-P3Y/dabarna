# PR77 card layout and AUTO draw intervals

Base `release/davarna-v1-candidate-20261109` at `c5c35ec257609450907a3dea290f30d815d8e0d5`. PR75 and PR76 are ancestors of this base.

## Root cause and reproduction

V2 generation and purchase persistence use 27 row-major integers with explicit zero slots. The ordered SHA-256 fingerprint is created alongside the purchased array. CSS already used left-to-right grid flow for both languages. The active-card refresh merged the purchase list with each snapshot by card ID and silently let the snapshot replace the purchased cell array. The focus view accepted an incoming array after checking only its shape. The Bot winner report also coerced and skipped individual invalid elements in its display projection.

The Chromium regression first passed several refreshes with identical input, then failed on the original code when a snapshot supplied a second structurally valid arrangement for the same card ID. The old active-card view drew all 27 replacement slots. The new view reports the discrepancy and withholds that grid while leaving the unaffected card visible. The test reproduces the vulnerable rendering path with controlled input. It does not identify which upstream payload caused the reported production occurrence.

## Card changes

- Public card reads, Mini App HTTP/WS snapshots, history and admin/winner card projections validate a V2 array against the stored layout and ordered purchase fingerprint. An invalid layout logs the card ID and sends no displayable cells. The projection leaves the stored array, fingerprint, winning checks and financial logic intact.
- The Mini App compares card sources and remembers observed V2 positions by account, game and card. Each cell has explicit row/column coordinates and the grid stays LTR in both locales. A called number changes highlighting while blanks and all 27 positions remain intact.
- Telegram uses the same fixed-width row order and checks the ordered fingerprint when available for a player card. The admin report now validates its display cells before serializing them.

## AUTO draw changes and pacing

- The accepted integer intervals are **1–10 and 15 seconds**. The Backend advertises the same options for all three Autopilot levels and games created manually with AUTO draw. Mini App and Telegram expose the options. The Telegram save callback requires the existing game-admin role and writes only the selected level's interval.
- Migration `20261211_0016` changes the interval clause in the MySQL start guard and retains the after-start lock and arm/sequence checks. It adds microsecond precision to AUTO start/deadline timestamps and the activation trigger, so one-second deadlines do not get rounded to whole seconds. It does not rewrite purchased card values or change game/rule/prize data.
- The Worker checks due games every 250 ms, sorts earliest deadline first and rechecks the deadline under the row lock. It schedules from the actual draw and never rushes through missed calls after an outage.
- In disposable MySQL 8.0 and Redis 7.4.7, three simultaneous AUTO games at one second produced three ordered calls and one persisted `NUMBER_CALLED` per call for each game. Observed gaps were approximately **1.05–1.07 seconds** in the final run. The trigger accepted the 33 level/interval combinations, rejected 11 seconds, and refused changing an already locked interval to another valid value.
- Delivery is asynchronous. Mini WebSocket snapshots can arrive less often than once per second and can contain more than one new number. They contain the complete called sequence. A browser check covered this coalescing without losing card highlights. Telegram still reads events on its existing polling cadence. Both channels have bounded recent-event windows, so the measured case does not establish one message per draw during long outages, or a production latency guarantee.

## Verification

| Check | Result |
| --- | --- |
| Backend with Python 3.13 and disposable Redis | 359 passed, 4 skipped, 304 subtests passed |
| JavaScript regression suite | 12 passed |
| Chromium, Persian and English | Both passed positions/blank count, repeated refresh, grouped WebSocket calls, theme, focus, history, winner grid, source mismatch, and all interval options |
| PR76 Chromium lifecycle, Persian and English | Both passed |
| Disposable MySQL migration/trigger/worker | Passed |
| Telegram Bot tests | 80 passed, including card layout and game-admin authorization |

## Reproduce in isolated staging

With the existing local QA images preloaded, run `python3 dev/release/validate-worker-shutdown-staging.py --mysql-migrations` to validate the fresh/repeated migration, lock and timing matrix. The harness provisions its own MySQL database and disposable Redis. Run the card browser check with Node.js and Playwright 1.65.0:

```bash
qa="$(mktemp -d /tmp/davarna-pr77.XXXXXX)" &&
npm install --prefix "$qa" --no-save playwright@1.65.0 &&
"$qa/node_modules/.bin/playwright" install chromium &&
PLAYWRIGHT_MODULE="file://$qa/node_modules/playwright/index.mjs" \
  node dev/qa/card-stability-browser.mjs
```

**GO for review and isolated staging. NO-GO for production without a separately approved Core/Player/Bot and migration rollout.** Measure one-second cadence with representative load on the exact staging images, verify live Telegram rendering and delivery, and inspect persisted V2 fingerprints read-only before enabling the faster intervals. Migration downgrade refuses expanded interval history/configuration and active AUTO draws. No production migration, data change, merge or deployment was performed.
