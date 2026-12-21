# Working agreements

- Preserve production automation. The coordinator supports candidate discovery, automatic clear-edition matching, library/edition planning, explicitly authorized existing-Tidarr download/verification jobs and legacy synthetic reports. Explicit owner accept/reject decisions may import verified tracks through Lidarr or clean up their matching staged files; never import automatically. Deployment and real experiments require owner authorization and a working existing Tidarr connection.
- Never commit credentials, authentication responses, runtime databases, audio, or artifact directories.
- Inspect Git status and applicable instructions before editing. Present a preflight for behavior or data changes and obtain approval.
- Use Python 3.11+, standard-library unittest, SQLite migrations, and the shared service behind web/API operations. The CLI uses HTTP only.
- Run `scripts/check.sh` after changes. For documentation, also run `python3 scripts/check-docs.py`. Local smoke checks: `.venv/bin/python scripts/smoke-test.py` and `.venv/bin/python scripts/metadata-smoke-test.py`.
- Keep README as the entry point; current guides are `docs/deployment.md`, `docs/architecture.md`, `docs/configuration.md`, `docs/operations.md`, `docs/troubleshooting.md` and `docs/tidarr-hires-fix.md`. Keep commands, options and links in sync with source.
- Put scripts in scripts/, notes in docs/, and scratch data in inbox/. Do not install dependencies without authorization.
