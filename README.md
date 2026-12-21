# Music Upgrader

Music Upgrader helps a single library administrator find potential audio upgrades, download selected editions through an existing Tidarr instance, and review measured results before importing through Lidarr. Python, SQLite and a server-rendered web interface track work across restarts; an HTTP CLI uses the same authenticated API.

Automatic edition matching, candidate discovery and periodic catalog rechecks prepare upgrade plans. Downloads and imports require explicit actions.

## Documentation

| Guide | Contents |
| --- | --- |
| [Architecture](docs/architecture.md) | Components, data flow, state and quality policy |
| [Configuration](docs/configuration.md) | Server flags, credentials, mounts and CLI |
| [Deployment](docs/deployment.md) | Portable Docker deployment, permissions and verification |
| [Operations](docs/operations.md) | Backup, migrations, rollback and maintenance |
| [Troubleshooting](docs/troubleshooting.md) | Matching, imports, cleanup and recovery |
| [Tidarr hi-res fix](docs/tidarr-hires-fix.md) | Pinned upstream authentication patch and maintenance |

## Prerequisites

- Python 3.11 or later; the development and container runtime is pinned to Python 3.15.3.
- Git and permission to install the hash-locked packages in `requirements.lock`.
- FFmpeg on `PATH` for complete audio/decode verification. The container image pins FFmpeg in [Dockerfile](Dockerfile).
- Optional Node.js for local JavaScript behavior tests; it is not a runtime or frontend-build requirement. Those tests skip when Node is absent.
- For real operation: reachable existing Lidarr and Tidarr, a valid Tidal session in Tidarr, and the configured staging mounts.

No `.env` file is used. Configuration uses command-line flags and protected credential files.

## Local setup

Clone the repository and install the locked dependencies:

```bash
git clone https://github.com/sgorman71/music-upgrader-public.git
cd music-upgrader-public
```

The direct application dependencies are Flask 3.1.3, Waitress 3.0.2 and Mutagen 1.48.1. [requirements.lock](requirements.lock) pins their complete transitive dependency set and artifact hashes; install that lock rather than only the direct packages.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.lock
scripts/check.sh
.venv/bin/python scripts/check-docs.py
.venv/bin/python scripts/smoke-test.py
.venv/bin/python scripts/metadata-smoke-test.py
```

`check.sh` runs unittest, Python compilation and build-pin validation; there is no separate configured linter/typechecker. Both smoke tests use temporary loopback servers and synthetic data, not real services or acquisitions. Decoder-dependent checks skip without FFmpeg; JavaScript checks skip without Node. CI uses the pinned Python image and runs `check.sh`, without image publication.

Create owner-only local credentials outside Git and start a metadata-unconfigured development instance:

```bash
.venv/bin/python scripts/provision-local-secrets.py /tmp/music-upgrader-secrets
mkdir -p /tmp/music-upgrader-runtime
chmod 700 /tmp/music-upgrader-runtime
PYTHONPATH=src .venv/bin/python -m music_upgrader \
  --database /tmp/music-upgrader-runtime/workflow.sqlite \
  --admin-password-hash-file /tmp/music-upgrader-secrets/admin-password-hash \
  --cli-token-file /tmp/music-upgrader-secrets/cli-token \
  --session-secret-file /tmp/music-upgrader-secrets/session-secret
```

Open [the local interface](http://127.0.0.1:8787). Without metadata configuration, Library explains that the connection is unavailable. Follow [Configuration](docs/configuration.md) to enable sources. HTTP is intended for the trusted LAN only; it does not encrypt credentials or metadata.

## Use the application

1. Open [the configured interface](http://127.0.0.1:8787/library) and sign in. Browser sign-in errors provide an inline retry form.
2. Use **Library**: artists appear A–Z; albums appear oldest year first, with unknown years last and titles breaking year ties. Choose an artist, check albums, add them to the selection, and create a plan. **Test run** requires exactly one album.
3. Open **Candidates** for automatically queued upgrade results. **Status** separates **Lidarr metadata freshness** from **Tidal catalog lookups**, schedule health, history and rate limits. Lidarr inventory and bulk file metadata refresh independently on a five-minute target, including during Tidal cooldowns. Candidates defaults to **Likely upgrades**; **Needs review** and **All results** are separate views. Use table filters and sorting, select albums, and use **Create plan from selected albums** above the table. No scan-start or resume action is needed.
4. Wait for automatic edition matching. Clear matches are selected; ambiguous or unavailable evidence requires **Choose Tidal edition**. Compare tracks and confirm intent. If a saved selection remains blocked, the plan shows its current review issues and links directly to **Review blocking details**. Missing AAC bit depth alone does not block edition confirmation; sample rate and channel information are still required. An intentional different release remains review-required.
   If no edition matches, choose **No match found? Request a Tidal add**. Review the Lidarr artist, album, year and available monitored-release label; unavailable details remain blank. Open the prefilled external form, submit it, then choose **I submitted the request** in Music Upgrader. The plan records **Match not found, Tidal Add requested** and the submitted metadata. Candidates shows **Missing from Tidal — requested** with the request date while a request remains pending in an active plan. Plans separates **Active** from **Pending Tidal Requests**. Plans waiting entirely on requests appear only in Pending; mixed plans also remain Active. Use **Pending Tidal Requests** on Plans to revisit these albums and compare a later match. This does not authorize downloads.
5. Editions explicitly labeled HIGH or LOW (including individual tracks) show **Lossless unavailable for this edition** and cannot be downloaded. Choose another edition. Unrecognized catalog quality shows **Lossless availability unknown**; delivered-file verification remains required. Choose **Start downloads**. Matching must finish first. Existing Tidarr downloads sequentially using MAX stereo, without Atmos. **Start remaining** queues only unattempted albums. Progress includes every selected album, including **Not started** entries.
6. Compare existing library properties with measured downloaded files. **Accept import** disables immediately and shows **Submitting…**, then displays import progress. It submits only verified eligible files to Lidarr in copy mode. If Lidarr cannot identify the tracks, use **Review track mapping**, assign each file to its library track, and choose **Accept reviewed import**. **Reject import & delete staged files** records a dated decision and cleans matching staged files.
7. Edit unstarted work, abandon unfinished plans or archive completed duplicates. History shows completed outcomes and archived work. Deleting a History row hides it while retaining operational evidence. Abandoned unfinished work stays out of History. Change **Appearance** to System, Light or Dark.

Ordinary browser use requires no run IDs or JSON. Catalog hi-res labels indicate potential; they do not prove the resolution delivered. See [quality and state rules](docs/architecture.md).

## Developer entry points

```bash
PYTHONPATH=src .venv/bin/python -m music_upgrader --help
PYTHONPATH=src .venv/bin/python -m music_upgrader.cli --help
PYTHONPATH=src .venv/bin/python -m music_upgrader.cli \
  --url http://127.0.0.1:8787 \
  --token-file /protected/path/cli-token plan-list
```

Follow [Deployment](docs/deployment.md) for a container installation. Documentation-only changes do not require redeployment. Site-specific settings belong outside this repository.

Change the admin password under **Settings → Accounts** while signed in. Saving signs out all browser sessions; the new password survives restarts. See [password configuration and recovery](docs/configuration.md#change-the-admin-password).

See [Configuration](docs/configuration.md#background-catalog-schedule-and-status) for discovery scheduling and cooldowns.

Only Status refreshes automatically (every 30 seconds). Other pages update through explicit actions or manual refresh; use **Refresh progress** on plan details to see matching, download and import updates.

Status charts share a consistent plot area and align bars and observations to time-bucket centers. Missing observations stay blank, without coverage shading. Historical definition changes remain marked.

Settings contains **Tidal Discovery**, **Configuration**, and **Accounts**. The Status backlog chart counts albums without a recorded discovery check; complete manual edition comparisons update discovery history and the backlog using their original observation dates. Reopening cached evidence does not make it fresh.

Manual Tidal album comparisons are recorded separately from HTTP request counts. Complete mismatched or lossy editions still establish a successful lookup, without making them eligible for download. Saved plan evidence is reconciled with historical provenance; existing graph snapshots are preserved.

Edition matching searches up to ten catalog pages and retains candidate rejection reasons under **Matching details**. Searches beyond that bound remain review-required. Track titles normalize apostrophes, dotted initials and trailing parenthesized featured credits. Release/version labels, track coverage, explicit flags and lossless requirements remain enforced. Track durations are informational and never block edition matching.

Before track matching, plausible artist/album search results are checked for upgrade potential. Known lossy-only results are skipped as **No potential upgrade among plausible Tidal editions**. **Upgrade potential unknown** remains separate: a generic LOSSLESS label does not prove improved resolution over existing lossless files. Incomplete searches cannot establish that no upgrade exists. Candidate quality evidence remains available under Matching details; measured-file verification remains the final gate.
