# Operations and maintenance

## Release and deployment

Follow [Deployment](deployment.md). Use committed Git SHA image tags; CI runs checks but does not publish images. The package version is not a release identifier. Keep site-specific commands and infrastructure identifiers in separate private environment documentation.

## Backup and migration

Migrations in `migrations/` run transactionally at startup. Current schema is 13; automatic downgrade is not supported. Before an upgrade, finish or reconcile external downloads/imports, stop only the coordinator, and back up its complete state directory and deployment manifest. Include database sidecars, candidate-storage artifacts, settings.json and the password override when present. Preserve credentials separately with restricted access. Do not copy a live SQLite database over a network share; a SQLite native backup covers the database but does not replace artifact/configuration backup.

Start the new image and verify login, read-only pages, preserved plans/history and scheduling state. From the running container, check:

```bash
docker compose -f /protected/path/compose.yaml exec coordinator python -c "import sqlite3; db=sqlite3.connect('file:/state/workflow.sqlite?mode=ro', uri=True); print(db.execute('PRAGMA integrity_check').fetchone()[0]); print(db.execute('PRAGMA user_version').fetchone()[0])"
```

Expect `ok` and schema `13` for this source version. Startup must retain catalog deadlines/cooldowns and unexpired browser sessions. Do not initiate downloads, imports or catalog probes as deployment checks.

## Rollback

Keep the previous image, manifest and matching pre-upgrade state. Stop the coordinator and restore these together. Never open a newer-schema database with an older image. Restoring older protected state can also restore its older password and connection settings.

## Maintenance

- Keep requirements.lock aligned with pyproject.toml and preserve dependency hashes and Docker build pins. Run `scripts/check.sh`, `python3 scripts/check-docs.py` and both README smoke checks. No separate linter/typechecker is configured.
- Keep secrets, runtime state, audio and rendered deployment manifests out of Git and build contexts.
- Retain uncertain import evidence and manually preserved audio. Scoped cleanup is tied to explicit accept/reject decisions; do not purge shared staging indiscriminately.
- Preserve scheduling state and bounded request history during upgrades. Status reads should not trigger catalog traffic.
- See [Tidarr patch maintenance](tidarr-hires-fix.md) before changing a patched Tidarr image.

## Private environment records

Keep infrastructure addresses, host paths, deployment receipts and personal operational notes in a separate private repository. Store actual credentials outside Git. GitHub has no private-directory permission inside a public repository. Review commits and examples for personal details before publication.
