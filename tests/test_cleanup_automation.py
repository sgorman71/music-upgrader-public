"""Real cleanup decisions with tag-only changes and bounded retries."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import test_imports as fixtures
from music_upgrader.capture import audio_fingerprint


def flac(tags, frames=b'unchanged-audio-frames'):
    return b'fLaC' + b'\x00\x00\x00\x22' + bytes(34) + b'\x84' + len(tags).to_bytes(3, 'big') + tags + frames


class CleanupAutomationTests(unittest.TestCase):
    setUp = fixtures.WorkflowTests.setUp

    def test_fingerprint_ignores_tag_edits_but_detects_audio_changes(self):
        self.audio.write_bytes(flac(b'old tags'))
        expected = audio_fingerprint(self.audio)
        self.audio.write_bytes(flac(b'a different tag block and length'))
        self.assertEqual(audio_fingerprint(self.audio), expected)
        self.audio.write_bytes(flac(b'new tags', b'different recording'))
        self.assertNotEqual(audio_fingerprint(self.audio), expected)

    def test_successful_import_retagging_cleans_staging(self):
        from music_upgrader.capture import digest
        self.audio.write_bytes(flac(b'original'))
        manifest_path = self.service.artifact_root / self.artifact / 'manifest.json'
        manifest = json.loads(manifest_path.read_text())
        manifest['files'][0].update(size_bytes=self.audio.stat().st_size, sha256=digest(self.audio))
        manifest_path.write_text(json.dumps(manifest))
        self.imports.accept(self.job)
        self.audio.write_bytes(flac(b'Lidarr changed the tags'))
        self.imports.poll()
        self.assertEqual(self.imports.status(self.job)['cleanup_state'], 'complete')
        self.assertFalse(self.audio.exists())
        self.assertTrue(self.preserved.exists())
        self.assertEqual(self.client.calls, 1)

    def test_permission_failure_retries_without_reimporting(self):
        with patch.object(Path, 'unlink', side_effect=PermissionError()):
            decision = self.imports.reject(self.job)
        self.assertIn('Permission denied', decision['cleanup']['remaining'][0]['reason'])
        self.assertIsNotNone(decision['cleanup']['next_retry_at'])
        with patch('music_upgrader.imports.now', return_value=decision['cleanup']['next_retry_at']):
            self.imports.poll()
        self.assertEqual(self.imports.status(self.job)['cleanup_state'], 'complete')
        self.assertEqual(self.client.calls, 0)

    def test_automatic_retry_stops_after_three_failures(self):
        with patch.object(Path, 'unlink', side_effect=PermissionError()):
            decision = self.imports.reject(self.job)
            for _ in range(2):
                with patch('music_upgrader.imports.now', return_value=decision['cleanup']['next_retry_at']):
                    self.imports.poll()
                decision = self.imports.status(self.job)
        self.assertEqual(decision['cleanup']['attempts'], 3)
        self.assertIsNone(decision['cleanup']['next_retry_at'])
        self.imports.poll()
        self.assertTrue(self.audio.exists())

    def test_symlink_never_removed_even_when_target_is_missing(self):
        self.audio.unlink()
        self.audio.symlink_to(self.album / 'missing.flac')
        result = self.imports.reject(self.job)
        self.assertTrue(self.audio.is_symlink())
        self.assertIn('link', result['cleanup']['remaining'][0]['reason'])

    def test_previous_rejection_allows_lookup_and_incomplete_evidence_requires_review(self):
        from music_upgrader.discovery import AutomationService
        self.imports.reject(self.job)
        self.planning.metadata.artists = lambda: [{'id': 1}]
        self.planning.metadata.albums = lambda _: [{'id': 1, 'file_count': 1, 'artist': 'Artist', 'title': 'Album'}]
        automation = AutomationService(self.planning)
        calls = []
        def match(aid):
            calls.append(aid)
            return {'state':'matched','reason':'Matched','library':self.planning.metadata.library_snapshot(aid),'tidal':self.planning.metadata.tidal_snapshot(11)}
        automation.match = match
        with self.service.connect() as db:
            db.execute("UPDATE import_decisions SET details_json='{}' WHERE job_id=?", (self.job,))
            db.execute("UPDATE review_snapshots SET canonical_json='{}' WHERE source='tidal'")
            jobs_before = db.execute('SELECT count(*) FROM download_jobs').fetchone()[0]
        scan = automation.start_scan()
        with self.service.connect() as db:
            db.execute('INSERT OR REPLACE INTO discovery_schedule VALUES(1,0)')
        for _ in range(6): automation.tick()
        item = automation.scan(scan['id'])['items'][0]
        self.assertEqual(calls, [1])
        self.assertEqual(item['state'], 'needs_review')
        self.assertIn('incomplete', item['reason'])
        with self.service.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM download_jobs').fetchone()[0], jobs_before)
