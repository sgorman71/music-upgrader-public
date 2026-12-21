# Troubleshooting

| Symptom | Meaning and next step |
| --- | --- |
| Sign-in required after an update | Unexpired browser sessions normally survive restarts. Sessions expire at their configured deadline; a password change revokes all browser sessions. Sign in again using the current admin credential. |
| Track coverage requires review | Open **Review track mapping** from the attempt. Map each staged file to one track in the current library release, then explicitly accept. Wrong-release track IDs require your choice. If Lidarr has not identified a staged file, open Lidarr to correct its identification, then refresh the review. If track counts or songs differ, correct the release in Lidarr and refresh; no partial import is submitted. Staged files remain available. |
| Invalid credentials | Use the coordinator admin entry, not Portainer/Tidal credentials. Do not paste passwords into reports or chat. |
| Library unavailable | Configure all three metadata inputs: Lidarr URL/key file and Tidarr URL. Check origins, protected-file permissions and connectivity. |
| Candidates shows many albums | Use **Likely upgrades** for clear potential upgrades. **Needs review** contains unresolved metadata/edition choices; **All results** also includes queued, excluded and unavailable historical rows. The header separates the full library total from checked and queued work. A five-minute Lidarr inventory refresh discovers additions in bulk; metadata checks run sequentially afterward. |
| Metadata source is rate-limited | Check Status for the persisted cooldown and request history. A 429 suspends background requests with adaptive backoff, honoring longer Retry-After values. Pending work resumes under the shared batch schedule; cached browsing remains available. Queue Tidal recheck does not bypass scheduling or cooldowns. |
| Matching needs intervention | Compare editions manually. Ambiguous versions, track mismatches, availability or incomplete evidence cannot be automatically confirmed. Repeated rechecks do not resolve genuine ambiguity. |
| Start is disabled | Wait for matching; check source readiness and whether any unattempted albums are ready. Test-run plans must contain exactly one album. |
| Only part of a plan downloaded | Read the full-plan progress and **Not started** entries. A completed batch is not necessarily a completed plan. **Start remaining** skips previously attempted albums. |
| MAX delivered 16-bit audio | MAX is a request, not proof of availability. Check the measured report and current Tidarr authentication profile. Consult the pinned hi-res fix; do not resample files to manufacture an upgrade. |
| Accept import takes time | The button immediately disables and shows **Submitting…**. Wait for the returned import status; do not resubmit through another tab. |
| Import failed or unknown | Staged files are retained. Inspect Lidarr's command and resulting inventory before any retry; uncertain submissions do not automatically resubmit. |
| Imported, cleanup needs attention | Import and staging cleanup are separate. Expand remaining-file reasons. Normal FLAC tag changes are handled by saved audio fingerprints; changed audio or permission failures are retained. Temporary errors retry up to three times; use **Retry cleanup** after resolving the cause. |
| “Existing library” still says 16-bit after import | The report keeps the baseline recorded at that attempt. It is not a live post-import library reading. |
| Storage hold | Check the 20 GiB tracked candidate budget, attributable temporary files and preserved copies. Do not delete an uncertain writer's output. The budget is admission accounting, not a hard filesystem quota. |
| Tidarr work is uncertain after restart | Use **Check Tidarr state** and inspect the exact known job. Do not blindly queue a second download. Pausing prevents the next submission; it does not cancel an active shared Tidarr writer. |
| Shared paths appear missing from a client | Refresh share listings and verify directly on the storage host. SMB caches/locking are not authoritative for database updates or final file checks. |

## Collect useful diagnostics

Record the plan URL, album, attempt date, visible state/reason, coordinator image tag and relevant sanitized container/Lidarr/Tidarr errors. Keep credentials, authentication responses, SQLite files and audio out of issues/Git. Use History to distinguish earlier attempts from current work.

For functional checks without real sources, run the two README smoke tests. They exercise disposable synthetic workflows and do not establish that a particular real album or Tidal session is currently available.


When edition selection waits while a scan is running, leave its waiting page open. The page automatically retries after the source's cooldown, and interactive metadata requests go ahead of subsequent background requests. An already running source request finishes normally. API users should honour the returned `Retry-After`; repeated refreshes cannot bypass the source cooldown.

Background backlog is intentionally gradual: up to 10 albums per 45–90 minute scheduled window, with longer waits after source rate limits. Startup and inventory refreshes do not authorize a whole-library burst. Check Status for next wake, batch progress, exclusions, failed checks and recent request totals before treating a slow queue as stuck. The coordinator cannot report direct Tidarr UI request counts or promise a numeric upstream quota. Do not repeatedly restart or issue searches to discover the limit.


Album history and request activity measure different things: backfilled successful lookup dates can increase Albums checked without increasing Requests. Estimated dates are not observed throughput. A blank backlog graph before tracking started is expected because previous last-check dates cannot reconstruct past backlog. Check the health explanation, next eligible deadline, cooldown, last real progress and recent batch outcomes before declaring the scheduler stalled. A growing backlog can reflect newly discovered albums; an overdue saved deadline with eligible work is a different signal from a scheduled wait or no eligible work.
