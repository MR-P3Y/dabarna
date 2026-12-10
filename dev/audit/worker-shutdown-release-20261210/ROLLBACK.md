# Rollback plan for the worker shutdown release

Status as of 2026-12-10. This plan has not been executed. It applies only after approval of a future cutover.

## Recovery targets

| Service | Restore target for this release |
| --- | --- |
| `davarna-backend` | Running PR72 core image `dabarna-backend:pr72-core-8a843d57dbf9` and its saved runtime config |
| `davarna-player-ui-pr70` | Running PR72 player image `dabarna-backend:pr72-player-8a843d57dbf9` and its saved runtime config |
| `davarna-bot` | Keep the current PR71 hotfix container running on `dabarna-bot:hotfix-include-counts-20261208` |

The repository's reconstruction script describes older cold fallback images. Before any cutover, inspect the current `/root/davarna-reconstructed-rollbacks-20261210/manifest.json` in place. Resolve its current entries by full ID and name and verify their image IDs, stopped state and referenced Compose digests. Previous hardcoded container IDs and deployment journals are historical. The reconstructed assets are preserved as existing recovery inventory. The release-specific rollback uses the PR72 services running immediately before this cutover.

Example read-only manifest inventory, for the later approved operator review:

```bash
sudo jq -r '.[] | [.live,.container,.id,.image_id,.compose_sha256] | @tsv' \
  /root/davarna-reconstructed-rollbacks-20261210/manifest.json
```

## Before a future cutover

1. While maintenance is active and LOW, MEDIUM and HIGH remain disabled, record the full current PR72 container IDs, image IDs, image tags, reviewed Compose digests and effective commands in a new private release journal. Record the PR71 bot identity and the independent Redis and MySQL identities for comparison. Keep environment values and other sensitive inspection output private.
2. Keep the two current PR72 containers as the stopped rollback pair after cutover, under release-specific names, with their original configs retained. Record the new names and IDs immediately. Retain the existing reconstructed rollback inventory independently. Verify each stopped container can safely replay its command. If a retained command runs a migration or seed, prepare and test a server-only PR72 Compose fallback before approval.
3. Rehearse the role-specific route checks and Persian/English asset checks in staging. Establish bounded readiness, smoke-test and worker-drain deadlines and confirm who can authorize a rollback.
4. Trigger rollback on failed startup/readiness, wrong route ownership, changed UI assets, broken worker or monitor behavior, or a staged grace period that fails to cover orderly drain.

## During an approved rollback

1. Keep maintenance in effect and all three levels disabled. Verify the journal identities, endpoint ownership, and retained PR72 container IDs immediately before changing anything. Stop only the new core/player containers within their approved grace period.
2. Restore the original core/player names and endpoints for the two retained, verified PR72 containers with checked server-only commands. If a retained asset is unavailable, has the wrong identity, or would replay a migration or seed, use the pre-reviewed recreation from the exact PR72 image with the equivalent server-only listener and original environment, binds and network contract. Pause if the verified fallback is unavailable.
3. Verify core health, route split, both languages, healthy Redis and the current PR71 bot identity. Verify maintenance and all three disabled levels by read-only checks. Record the rollback outcome and keep all rollback assets.
4. Carry forward the current database, Redis data and filesystem state. A routine application rollback never restores a production database or changes financial records. No schema change is part of this release.
