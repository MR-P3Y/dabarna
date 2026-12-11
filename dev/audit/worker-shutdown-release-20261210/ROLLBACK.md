# PR73 Core-only rollback plan

This plan is for a future approved cutover. It has not been executed.

## Recovery target

- Restore only `davarna-backend` to `dabarna-backend:pr72-core-8a843d57dbf9` with its verified pre-cutover runtime configuration and effective command `uvicorn app.main:app --host 0.0.0.0 --port 8000`.
- Keep Player running on its existing PR72 image, command, `player_entry.py` bind mount and runtime configuration. Keep the PR71 Bot running with its current image and runtime configuration.
- Preserve the reconstructed fallback containers and `/root/davarna-reconstructed-rollbacks-20261210/manifest.json`. Treat historical container IDs as invalid. Verify current stopped fallback identities, image IDs and Compose digests from the current manifest. The older reconstructed fallbacks are separate from the PR72 Core retained for this release.

## Before cutover

1. While maintenance remains paused and LOW, MEDIUM and HIGH remain disabled, capture the complete current Core container and image IDs, its reviewed Compose digest, its effective command, binds, aliases, ports and stop timeout in a private release journal. Record Player and Bot identities plus the Player bind path and options for comparison.
2. Keep the verified current Core container as the stopped PR73 rollback asset, under a release-specific name, and capture the ID again. Have a reviewed fallback using the exact Core image and saved config with the inspected server-only listener. Preserve all prior rollback assets.
3. Rehearse Core health and route ownership, verify Player and Bot identities independently, and record the cutoff criteria. Roll back on failed readiness, wrong effective command or route ownership, repeated real worker failures, or forced termination within the approved stop budget.

## During an approved rollback

1. Keep maintenance and the three disabled levels in place. Check the release journal and current identities. Stop only the new Core.
2. Restore the retained PR72 Core container's original name and endpoints and start it with the verified server-only command. If the retained asset cannot be used, pause until the recorded exact image and reviewed server-only fallback are verified. No routine rollback runs migrations, seeds or restores the production database.
3. Check Core readiness and route ownership, healthy Redis, and unchanged Player and Bot identities. Verify maintenance and all three disabled levels with read-only checks. Record the outcome and retain the rollback assets.
