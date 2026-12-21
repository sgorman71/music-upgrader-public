# Configuration and CLI

Configuration uses flags, not environment variables or `.env`. Credentials are owner-only regular files, stored outside Git/build contexts and mounted read-only in the container. Session secrets and CLI tokens must contain at least 32 characters. Use `scripts/provision-local-secrets.py` for interactive local provisioning; never print or commit the generated files.

## Server flags

| Flag | Purpose / default |
| --- | --- |
| `--database` | Required SQLite path; container example `/state/workflow.sqlite` |
| `--admin-password-hash-file` | Required admin password hash file |
| `--cli-token-file` | Required bearer-token file |
| `--session-secret-file` | Required session-secret file |
| `--host`, `--port` | Default `127.0.0.1`, `8787` |
| `--lidarr-url` | Lidarr origin; example `http://lidarr.example:8686` |
| `--lidarr-api-key-file` | Protected Lidarr API key |
| `--tidarr-url` | Existing Tidarr origin; example `http://tidarr.example:8484` |
| `--tidal-country` | Catalog country, defaults to US when sources are configured |
| `--tidarr-staging` | Coordinator-visible staging directory; container example `/staging` |
| `--tidarr-processing-root` | Read-only Tidarr processing directory for temporary-storage accounting |
| `--tidarr-api-key-file` | Optional protected Tidarr API authentication |
| `--lidarr-staging` | Same staging seen by Lidarr; default `/data/staging` |
| `--allow-multi-album-downloads` | Accepted compatibility/no-op flag; it does not enable a gate. The current existing-Tidarr adapter supports sequential multi-album plans |

Supply Lidarr URL, Lidarr key file and Tidarr URL together to enable metadata. A Tidal country alone is not a usable source configuration. Refer to `python -m music_upgrader --help` with `PYTHONPATH=src` for the authoritative parser.

## Enable metadata in local development

The provisioning helper creates the admin hash, CLI token and session secret. It requires a password of at least 16 characters and refuses to overwrite existing files. It does not create a Lidarr key file.

Copy the API key from **Lidarr → Settings → General → Security → API Key** into a new owner-only file using an interactive prompt:

```bash
.venv/bin/python - <<'PYTHON'
import getpass
import os
from pathlib import Path

path = Path('/tmp/music-upgrader-secrets/lidarr-api-key')
value = getpass.getpass('Lidarr API key: ').strip()
if not value:
    raise SystemExit('API key is empty')
with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as handle:
    handle.write(value + '\n')
PYTHON
```

After stopping the local development server, restart it with source configuration:

```bash
PYTHONPATH=src .venv/bin/python -m music_upgrader \
  --database /tmp/music-upgrader-runtime/workflow.sqlite \
  --admin-password-hash-file /tmp/music-upgrader-secrets/admin-password-hash \
  --cli-token-file /tmp/music-upgrader-secrets/cli-token \
  --session-secret-file /tmp/music-upgrader-secrets/session-secret \
  --lidarr-url http://lidarr.example:8686 \
  --lidarr-api-key-file /tmp/music-upgrader-secrets/lidarr-api-key \
  --tidarr-url http://tidarr.example:8484 \
  --tidal-country US
```

This local example enables metadata browsing and planning, without configuring a download worker or import connection. Use the container deployment with shared staging for real acquisitions. Existing Tidarr must already be signed in to Tidal; do not provision another Tidarr instance for local development.

## Container mounts

See [Deployment](deployment.md) and the [Compose template](local-deployment.portainer.yaml). Supply your host paths, service origins, bind address and runtime UID/GID. `/state` holds protected writable state; `/run/secrets` holds individual read-only credentials; `/staging` is shared writable staging; `/tidarr-processing` provides optional read-only accounting. Do not mount the music library or Docker socket.

The coordinator and Lidarr must see the same staged files. Set `--lidarr-staging` to the path inside Lidarr mapping to the coordinator's `/staging`. Tidarr must write its output to the same host directory. Verify these mappings before enabling downloads.

## Authentication and CLI

The browser uses admin-password login and CSRF-protected forms; sessions default to one hour and retain their absolute expiry across coordinator restarts. The CLI uses `Authorization: Bearer` with its protected token file. Plain HTTP provides no transport encryption. The deployment example binds to loopback; use a trusted private connection for remote administration and do not expose it directly to the Internet.

```bash
PYTHONPATH=src .venv/bin/python -m music_upgrader.cli \
  --url http://127.0.0.1:8787 \
  --token-file /protected/path/cli-token plan-list
```

| Command family | Operations |
| --- | --- |
| `library-artists`, `library-albums` | Browse cached metadata |
| `plan-create`, `plan-list`, `plan-show`, `plan-edit`, `plan-abandon`, `plan-archive` | Manage plans |
| `edition-search`, `edition-preview`, `edition-confirm` | Review editions |
| `candidates-find`, `candidates-show`, `candidates-resume`, `candidates-plan`, `candidates-recheck` | Saved candidate scans and plan creation |
| `downloads-status`, `downloads-start`, `downloads-pause`, `downloads-resume`, `downloads-reconcile` | Explicit download control |
| `import-status`, `import-accept`, `import-reject`, `import-cleanup` | Explicit import decisions and cleanup |

Run CLI `--help` and each subcommand's `--help` for required IDs, revision fields and options. `candidates-find --include-previous` intentionally rechecks prior results; `downloads-start --retry-rejected` intentionally retries a previously rejected edition. Legacy `create`, `confirm`, `execute-next`, `list`, `show` and `pause` serve synthetic workflows; they are not a shortcut to real acquisitions. [example-candidate.json](example-candidate.json) is a synthetic smoke-test fixture, not a production request template.

## Shared API reference

Use a bearer token for CLI/API requests. Browser sessions use a cookie and require `csrf` form data or `X-CSRF-Token` on POST. JSON POST bodies reject unknown fields. Optional `Idempotency-Key` identifies repeated plan/confirmation/download-start requests.

All paths below begin with `/api/v1`; `{plan}`, `{album}`, `{scan}` and `{job}` are saved identifiers.

| Method | Path | Input |
| --- | --- | --- |
| GET | `/library/artists`, `/library/albums` | Query `query`, `refresh`; albums also require `artist_id` |
| GET / POST | `/plans` | POST `album_ids`, optional `test_run` |
| GET | `/plans/{plan}` | None |
| POST | `/plans/{plan}/edit` | `revision`, optional `title`, `add_ids`, `remove_ids`, `test_run` |
| POST | `/plans/{plan}/abandon`, `/plans/{plan}/archive` | Empty object |
| GET / POST | `/candidates/scans` | POST optional `include_previous`; GET returns latest scan and accepts the same filters as the saved scan endpoint |
| GET | `/candidates/scans/{scan}` | Optional `quality`, `codec`, `bits`, `rate`, `sort`, `direction`, `check_status`, `checked`, `checked_from`, `checked_to` filters |
| POST | `/candidates/scans/{scan}/resume` | Empty object |
| POST | `/candidates/scans/{scan}/retry` | `album_ids` selected from saved results |
| POST | `/candidates/scans/{scan}/plans` | `album_ids` selected from saved results |
| GET | `/plans/{plan}/albums/{album}/editions` | Query `query`, `offset`, `refresh` |
| GET | `/plans/{plan}/albums/{album}/editions/{tidal_id}` | Query `refresh`; returns comparison and snapshot/revision references |
| POST | `/plans/{plan}/albums/{album}/confirm` | `snapshot_id`, `revision`, `intent`, optional `reason`, `decision` |
| GET | `/plans/{plan}/downloads` | None |
| POST | `/plans/{plan}/downloads/start` | Optional `retry_rejected` |
| POST | `/plans/{plan}/downloads/pause`, `/resume`, `/reconcile` | Empty object; suffixes share the full preceding plan/download path |
| GET | `/plans/{plan}/downloads/{job}/status` | None |
| POST | `/plans/{plan}/downloads/{job}/accept`, `/reject`, `/cleanup` | Optional `reason` for reject; suffixes share the full job path |
| GET | `/plans/{plan}/downloads/{job}/review` | Read-only staged-file/current-track mapping and review token |
| POST | `/plans/{plan}/downloads/{job}/accept-reviewed` | `mapping` array of `{path, track_id}` and `review_token` from the review |
| GET | `/session` | Returns browser CSRF state to an authenticated client |

Edition intent values are `same_edition`, `different_release` and `uncertain`; decisions are `confirmed` or `review_required`. A different release needs a reason. IDs and optimistic revisions must match the saved plan/evidence. Selection-draft and legacy synthetic endpoints also exist; consult the [route definitions](../src/music_upgrader/web.py) and [CLI parser](../src/music_upgrader/cli.py) for their complete contracts.

Handled application failures return JSON `error` with HTTP status: authentication 401, CSRF 403, invalid fields 400, absent resources 404, stale/conflicting workflow state 409, rate-limited metadata 429 with a `Retry-After` header, or unavailable metadata/worker 503. Framework routing/method/content-type failures can return Flask HTML responses, including 405; clients must check the response type. Browser pages normally use redirects or rendered error messages. These are operational errors; do not treat a failed import request as proof that no external submission occurred.

## Candidate controls

Candidate table headers contain existing-quality, result, check-status and last-checked filters. Click a sortable heading to switch ascending/descending order; the arrow shows the current direction. Expand the quality or date filter for its detailed controls, then choose **Apply filters**. Sorting keeps applied filters, and applying filters keeps the sort order. Sort by artist, album, quality, result, check status or last checked; detailed quality controls also offer bit-depth/sample-rate sorting. Quality sorting uses the lowest reported bit depth/sample rate within each album; mixed and unknown properties remain explicitly labelled. These display filters do not query metadata sources.

Select rows and choose **Queue Tidal recheck** to queue only those albums for fresh library-quality and Tidal matching checks. Known library quality remains visible if a later catalog lookup fails. Rechecks follow the shared throttle and cooldown; they never start downloads or imports.

CLI: `candidates-recheck SCAN_ID ALBUM_ID...` uses `POST /api/v1/candidates/scans/{scan}/retry` with `album_ids`.

**Check status** describes the metadata attempt, separately from the edition/result: Queued, Checking, Checked, Failed, Waiting for source, Not required, or Not recorded. **Last checked** displays completion or failure in US Eastern time. Rate-limited/interrupted work stays pending; queued rechecks retain the previous completed-attempt date. Older results without this field show **Not recorded**, even if their library quality was checked previously. No historical timestamps are fabricated; missing successful evidence remains eligible for scheduled discovery.

Date query options are `checked=all|recorded|unrecorded`, `checked_from=YYYY-MM-DD`, and `checked_to=YYYY-MM-DD`. Browser date endpoints are inclusive US Eastern calendar dates; API/CLI date endpoints retain UTC calendar semantics. Date ranges exclude undated rows. `check_status` accepts `all`, `queued`, `checking`, `checked`, `failed`, `rate_limited`, `not_required`, or `not_recorded`. Use `sort=last_checked` for date order; undated rows stay last in both directions. CLI options use hyphens, such as `--checked-from 2026-12-20 --check-status failed --sort last_checked`.

Use `candidates-show SCAN_ID --quality unknown --sort bits --direction desc` to filter saved results from the CLI. Optional filters are `--codec`, `--bits` and `--rate` (sample rate in Hz). The ID-specific scan GET endpoint accepts the same query names.

## Change the admin password

Open **Settings → Account → Change password** while signed in. Enter the current password, a new password of 8–1024 characters, and its confirmation. Saving signs out all browser sessions. Sign in with the new password and update any saved password in your password manager separately.

The application keeps the configured `--admin-password-hash-file` as the read-only bootstrap. A UI-set hash is saved atomically as an owner-only `admin-password-hash` alongside the database: `/state/admin-password-hash` in the example container. This protected state file overrides the bootstrap after restarts. Plaintext passwords are never saved. CLI, Lidarr and Tidarr credentials are unchanged.

Password changes require a browser session, CSRF token and the current password; a CLI bearer token alone cannot change it. Incorrect current passwords share the existing five-attempt/five-minute sign-in budget. New-password confirmation errors do not consume that budget.

For a forgotten password, stop the coordinator and preserve its state backup. Using administration tools on the deployment host, move the state override aside into the protected backup and provision a replacement owner-only bootstrap hash outside Git. Preserve the existing CLI/session secrets. Start the coordinator and sign in with that bootstrap password, then use Settings → Account to set the desired password. Do not remove only the override unless the existing bootstrap password is known and intentionally being restored. Backups of the state directory must include the override; restoring an older backup can also restore its older password.


## Interactive metadata priority

Browser and API metadata reads take precedence over background discovery and automatic matching. Background work yields before its next source request and remains pending; an existing in-flight request is allowed to finish. Each interactive source lookup reserves a 15-second browsing window before background source requests resume. During a source-imposed cooldown, that window extends until 15 seconds after the cooldown expires so the waiting UI can go first. Cached reads remain immediate and do not extend the pause; polling Candidates or Plans alone does not starve discovery.

**Choose Tidal edition** and **Compare** render a waiting page when the metadata source returns 429. The page reloads its same GET URL after `Retry-After`, retaining search and pagination parameters. It never retries a POST or starts a download/import. API callers continue to receive HTTP 429 and `Retry-After` and should retry after that delay. Priority does not bypass upstream rate limits. Background progress and workflow state survive a yield or restart.


## Library inventory and scan progress

The authenticated **Status** tab at `/status` shows the library total, latest saved scan coverage, scheduling and request activity. The denominator is albums for which Lidarr reports at least one track file, not every album tracked by Lidarr. Inventory uses read-only Lidarr artist/album endpoints, refreshes every five minutes while the coordinator runs, and displays its observation time. It does not query Tidal to enumerate the library.

| Indicator | Meaning |
| --- | --- |
| Discovered | Available albums enumerated into the selected scan; a full inventory normally discovers them all at once |
| Checked | Finished metadata attempts, including failures and ambiguous matches; excludes queued retries and albums excluded without a check |
| Queued | Available albums still pending a check, including currently checking or waiting for a source |
| Excluded | Albums skipped without a check because of an active plan or prior decision |
| Unavailable | Saved scan rows no longer reported by Lidarr as having files; retained outside the current library denominator |

The latest scan automatically picks up new albums, even after completion; it returns to running when new checks are queued. New and restored albums use the shared scheduled matching queue and existing skip rules. Already checked albums are not reset on each refresh. Removed albums keep results, dates and plan links; restoring a previously planned album does not create a duplicate plan. Historical scans remain retained; an explicitly resumed older scan takes precedence over the latest completed scan for reconciliation. Discovery starts automatically when sources are configured.

Filesystem changes become visible after Lidarr scans the files and the next inventory refresh. Quality changes refresh independently through Lidarr metadata synchronization; saved Tidal evidence can be reevaluated locally. A failed or invalid inventory read never marks albums removed; last known inventory is shown as stale and retried after 30 seconds. After restart, counts reload from Lidarr and saved scan items are reconciled without repeating completed checks.

The full Lidarr album response has a 64 MiB limit to support large libraries. Other metadata responses retain the 8 MiB limit. The coordinator retains only normalized summaries in its in-memory inventory; scan availability and history stay in existing SQLite rows. Completed Candidates pages refresh every 30 seconds, active scans every 5 seconds; checkbox selections are retained and refresh yields while filter controls are being edited.

## Background catalog schedule and Status

By default, Tidal discovery and stale rechecks share one persisted schedule: up to 10 distinct albums per batch, followed by a random 45–90 minute wait measured from batch completion. Queue priority is missing/never-successful catalog data first, explicit rechecks next, and stale successful results oldest first. Due technical retries use the same scheduled batches. Lower-quality existing files break ties: lossy, unknown, 16-bit lossless, then higher-resolution lossless. Fresh results wait for the configured recheck interval unless explicitly queued or meaningfully invalidated. Startup, inventory reconciliation and Queue Tidal recheck queue work without bypassing the schedule. Batches, progress and cooldowns survive restart. Active-plan and unavailable exclusions remain in force. Imported albums return to periodic discovery; unchanged rejected edition evidence suppresses recommendations rather than future checks.

Background Tidal requests are spaced at least five seconds apart and each batch permits at most 60 outbound catalog requests, including retries. A 429 suspends background catalog traffic for at least 90 minutes; repeated rate limits increase the backoff to 3, 6, 12 and 24 hours. A longer upstream Retry-After is always honored. A clean completed batch reduces the penalty gradually. These are conservative coordinator policies, not a guaranteed Tidal quota or a guarantee against account restrictions. Direct Tidarr browsing also uses upstream capacity but is outside coordinator request accounting.

SQLite retains 30 days of sanitized request history: time, endpoint category, album association, interactive/background origin, status, duration and retry delay. Credentials, headers, response bodies and search text are excluded. Cache hits and locally deferred work are distinct from outbound requests. Completed lookup steps are reused across cooldowns, previous edition matches are tried before another search, and identical concurrent lookups share their in-flight work. Existing edition identity, track and import safeguards still apply.

Status refreshes every 30 seconds using saved state only, without catalog lookups. Successful checks and failed checks are shown separately; finished checks include both. Queued albums may have prior completed checks, so coverage counts overlap. Unavailable albums remain outside the current library denominator. Recent batches show selected/completed album counts, outbound requests and outcomes. Downloads and imports still require explicit actions.


## Album history and progress health

Status separates **Albums checked · last day** from catalog HTTP request counts. Album metrics count distinct albums in the current scan, splitting actual timestamps from owner-approved estimated timestamps; failed attempts are separate from successful checks. Backfilled dates establish processing history but do not invent HTTP requests, cache hits, rate limits, or measured throughput. Oldest and newest recorded checks identify estimated provenance. Repeated live checks are retained as events rather than overwriting their history, while each album's current result remains available to Candidates.

Status is ordered **General status**, **Tidal Status**, then **Lidarr Status**. General status contains library coverage; Tidal Status contains schedule health, activity, album history, charts and recent batches; Lidarr Status contains metadata freshness. Choose the default **24-hour** view or **7-day** view for progress graphs. Actual and estimated check dates are visibly separate. The backlog graph uses recorded snapshots, not reconstructed history. Periods without observations remain unavailable. Both graphs stay chronological. The hourly lookup statistics table is no longer displayed; backend history collection is unchanged.

Schedule health distinguishes **On schedule**, **Working**, **Cooling down**, **Overdue**, and **No eligible work**, with an explanation. Compare the saved deadline and source cooldown with the current time; the randomized 45–90 minute interval is not a fixed hourly production target. Last batch completion, batch duration, overdue duration and time since actual progress help distinguish an expected wait from stalled work. The backlog and stale counts describe eligible work using the existing exclusions. Status reads saved state without catalog calls or database writes.

Existing current-scan check timestamps seed the history once with their actual/estimated provenance; this does not change historical scans. Imported latest-known observations cannot reconstruct repeated older checks or historical backlog levels. New append-only check events and periodic snapshots provide reliable progress history from deployment onward. UI dates and hourly labels use America/New_York with EST/EDT and UTC offset; persisted timestamps and API timestamp values remain UTC.

Oldest/newest check dates describe the current last-check timestamps of available albums, not the first event ever retained in the journal. Daily album totals count each album once using its latest result within the rolling 24-hour window; hourly buckets may count the same album again when it is rechecked in another hour.

Paragraphs and explanatory notes across tabs fill their containing page section or card, matching nearby tables. Text wraps within the responsive layout on narrow screens.

## Lidarr metadata freshness

Lidarr inventory and bulk artist file metadata use a separate bounded worker with a five-minute refresh target. No additional flags are required. Status reports last inventory refresh, latest/oldest successful metadata observation, fresh/stale/never-refreshed albums, incomplete quality and failures. Fresh data may contain unknown properties; failed reads retain previous values and do not advance success timestamps. Library size and response time can delay a complete pass.

Tidal batch limits, cooldowns and pause state do not stop Lidarr synchronization. All batch, lookup-history and request metrics refer to Tidal; legacy combined history is labelled. Candidates starts automatically and provides Queue Tidal recheck without the old scan controls.

Candidates summarizes existing quality once per album using major categories, such as **AAC Lossy**, **24-bit Lossless**, or **MP3 Lossy – 24-bit Lossless**. Mixed lossless bit depths show a range. Unreported bit depths are omitted; partially known lossless mixtures are identified without assuming every track has the reported depth. Per-file evidence and existing quality filters/sorting are unchanged.

## Settings tab

Settings replaces Account and groups discovery preferences, connection configuration, password changes and login duration. Browser sign-in and CSRF protection are required for all changes; CLI bearer authentication alone cannot edit Settings.

**Settings → Tidal discovery** controls albums per batch (1–100), minimum/maximum wait (1–1440 minutes), request spacing (1–300 seconds), request budget (1–1000) and recheck age (1–365 days). Existing defaults remain 10 albums, 45–90 minutes, five seconds, 60 requests and 30 days. Saved changes apply to the next batch; an active batch retains its settings snapshot. No save clears a cooldown, bypasses a saved wait, or resets automatic rate-limit backoff. Status displays effective batch limits. Estimated albums/day excludes request time and cooldowns.

**Config** accepts Lidarr and Tidarr HTTP(S) service origins plus API keys. Lidarr requires a key; Tidarr's optional key is sent consistently to its catalog and download endpoints. Blank key inputs keep the saved value; Clear saved Tidarr API key explicitly removes it. Keys are never redisplayed. Read-only connection tests use the submitted URLs and retained/replacement keys without saving them. Finish or reconcile downloads/imports before saving connection changes. Changes apply live to all clients and invalidate affected current metadata; historical evidence remains intact. Staging mounts and catalog country remain deployment configuration.

Protected connection overrides are atomically stored in owner-only `/state/settings.json` beside the database; they take precedence over startup URL/key-file defaults and survive restarts. Back up this file as protected state; never commit it or print its contents. Discovery preferences and sessions are stored in SQLite.

**Account → Stay logged in for** offers 1 hour (default), 8 hours, 24 hours, 7 days or 30 days. Changes apply on the next sign-in. Expiry is absolute from sign-in, survives restarts and does not slide with activity. Logout revokes the current session, and password changes revoke all sessions. Only session-token hashes are saved. The legacy `/account/password` GET redirects to Settings; existing password form submissions remain supported.

## Continuing discovery, exclusions and lookup failures

Imported albums are not permanently excluded. They return to scheduled catalog discovery using refreshed Lidarr quality; import completion itself is not a successful catalog lookup. Active plans are temporarily excluded, and unavailable albums retain their history outside current library totals. An unchanged rejected edition is suppressed as a recommendation, but its album remains eligible for catalog checks. New editions or meaningful changes in catalog quality, audio modes or track identity are reviewable. Rejection fingerprints omit observation timestamps; incomplete legacy evidence requires review rather than permanent exclusion.

Missing/never-successful catalog evidence has first priority, with lower existing quality first and longest waiting as the next tie-breaker. Explicit rechecks precede routine stale work. Stale evidence is ordered oldest successful lookup first, then quality; album IDs break remaining ties. Unknown quality is distinct from high-resolution audio. Mixed albums use the lowest known quality. Codec/bit-depth categories are used; actual MP3/AAC bitrate is not collected.

The database stores lookup attempts, successes and active errors independently of candidate classification. Candidates displays sanitized error source, stage, category, failure time and retry eligibility. Quality reevaluation never resolves a lookup error. Only a completed successful catalog check clears the active error; historical check events remain. Rate limits and interactive deferrals remain waiting states. No match/ambiguous match is a completed check requiring review rather than a technical failure.

Technical failures retry through normal batch budgets after bounded backoff. Three consecutive failures pause automatic retry until Queue Tidal recheck is explicitly selected. A requeue preserves the active error until success. Legacy errors whose original cause was not retained show cause unavailable; original exceptions are not invented. General Status distinguishes temporary exclusions, rejected editions suppressed, unresolved failures and albums never successfully checked. These counts can overlap with queued work.

The Failed check-status filter includes unresolved errors already queued for retry. Finished-check counts retain completed attempts while those albums wait in the queue. Lidarr vinyl side labels such as A1/B1 use its validated numeric absoluteTrackNumber, preserving the original label; no positions are guessed and duplicate/coverage safeguards still apply.

## Chart provenance, definitions and local time

**Tidal checks completed** separates verified Tidal checks, legacy recorded checks and estimated historical dates. Verified bars count completed attempts, including cache-served catalog checks and failed Tidal attempts; HTTP request counts remain separate. Known Lidarr-only failures are excluded from this chart. A recorded historical timestamp alone does not establish Tidal activity, so pre-provenance events remain legacy. The daily album summary still counts distinct albums and explicitly includes legacy/estimated history. Periods without verified-source observation coverage are shaded rather than interpreted as zero Tidal traffic.

**Albums without a recorded discovery check** preserves snapshots with versioned definitions: version 1 means no recorded attempt, version 2 means no successful lookup, and version 0 means unknown historical definition. Historical counts are never recalculated from today's data. Unknown definitions are gaps; buckets mixing definitions omit their backlog value and change, and no delta or connection crosses a definition boundary. A vertical annotation records the approximate prior deployment boundary when verified evidence exists. If its time is unavailable, the UI explicitly says so.

Chart cards share title, description/legend and plot rows on desktop, aligning plot tops, zero baselines and date labels. Narrow screens stack the cards without fixed description heights. All UI timestamps use America/New_York and display EST/EDT plus the UTC offset, including repeated hours during autumn daylight saving changes. Browser calendar filters use local midnight boundaries, so spring and autumn transition days can contain 23 or 25 hours. UTC storage and API/CLI timestamp/date-filter semantics are retained.

## Plans and completed History

Navigation is ordered Status, Candidates, Plans, History, Library, Settings. Plans shows active work and unfinished selections only. Plan actions are always visible and use matching button styles in this order: Open plan, Edit, Abandon plan, Archive plan. The old Plans Active/Archived and abandoned links and More actions dropdown are removed; legacy /plans?view=history links redirect to History.

History shows completed real outcomes once: Imported, Rejected, Failed, or Archived with no action. Pending decisions and uncertain/running operations remain on Plans, without Awaiting decision rows in History. Simulation records are omitted from this page but retained in the database. Archives without a download still produce an Archived with no action row for each included album.

Delete history row removes only that visible entry through a persistent tombstone. It does not delete plans, attempts, decisions, files or verification evidence, and it cannot reset discovery rejection suppression or enable duplicate imports. Internal prior-attempt queries continue to use the retained records. New outcomes remain separate history entries.

Abandon cancels genuinely unstarted work and removes unfinished/failed work from visible History as an undo. Completed imports and rejections remain recorded; abandonment does not reverse external operations. Archive closes unfinished work as Archived with no action while preserving final outcomes. Both actions reject in-flight or uncertain downloads/imports until reconciled. No lifecycle action deletes staged audio; existing scoped cleanup remains tied to explicit import/reject decisions. Dates display in US Eastern time.
