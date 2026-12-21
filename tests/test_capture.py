import os
import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import unittest
from pathlib import Path
from music_upgrader.capture import capture_workspace, cleanup_workspace, reserve_capture

class CaptureTests(unittest.TestCase):
    def test_capture_cleanup_and_retention(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); work = root / 'work'; work.mkdir(); artifacts = root / 'artifacts'; artifacts.mkdir()
            (work / 'track.flac').write_bytes(b'example')
            result = capture_workspace(work, artifacts, 'attempt', writer_complete=True)
            with self.assertRaises(ValueError):
                cleanup_workspace(work, result, writer_complete=True)
            cleanup_workspace(work, result, writer_complete=True, durable_recorded=True)
            self.assertEqual(list(work.iterdir()), [])
            self.assertTrue((Path(result['path']) / 'audio/track.flac').exists())
    def test_link_and_budget_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); (root / 'file').write_bytes(b'123')
            with self.assertRaises(ValueError): reserve_capture([root], 2, budget=4)
            (root / 'link').symlink_to(root / 'file')
            with self.assertRaises(ValueError): reserve_capture([root], 1)

    def test_overlap_and_changed_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); work = root / 'work'; work.mkdir(); artifacts = root / 'artifacts'; artifacts.mkdir()
            (work / 'track').write_bytes(b'first')
            nested = work / 'artifacts'; nested.mkdir()
            with self.assertRaises(ValueError): capture_workspace(work,nested,'attempt',writer_complete=True)
            nested.rmdir()
            result = capture_workspace(work,artifacts,'attempt',writer_complete=True)
            (work / 'track').write_bytes(b'changed')
            with self.assertRaises(ValueError): cleanup_workspace(work,result,writer_complete=True,durable_recorded=True)
            self.assertTrue((work / 'track').exists())

    def test_sealed_symlink_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); work = root / 'work'; work.mkdir(); artifacts = root / 'artifacts'; artifacts.mkdir()
            (work / 'track').write_bytes(b'first')
            result = capture_workspace(work,artifacts,'attempt',writer_complete=True)
            (Path(result['path']) / 'link').symlink_to(work / 'track')
            with self.assertRaises(ValueError): cleanup_workspace(work,result,writer_complete=True,durable_recorded=True)


    def test_capture_accepts_access_time_only_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            work = root / 'work'; work.mkdir()
            artifacts = root / 'artifacts'; artifacts.mkdir()
            source = work / 'track'; source.write_bytes(b'unchanged')
            original_stat = Path.stat
            copied = False
            original_copy = shutil.copyfile

            def copy(*args, **kwargs):
                nonlocal copied
                result = original_copy(*args, **kwargs)
                copied = True
                return result

            def stat(path, *args, **kwargs):
                observed = original_stat(path, *args, **kwargs)
                if path == source and copied:
                    fields = {name: getattr(observed, name) for name in dir(observed)
                              if name.startswith('st_')}
                    fields.update(st_atime=observed.st_atime + 1,
                                  st_atime_ns=observed.st_atime_ns + 1_000_000_000)
                    return SimpleNamespace(**fields)
                return observed

            with patch('music_upgrader.capture.shutil.copyfile', side_effect=copy), patch.object(Path, 'stat', stat):
                result = capture_workspace(work, artifacts, 'attempt', writer_complete=True)
            self.assertEqual((Path(result['path']) / 'audio/track').read_bytes(), b'unchanged')
            cleanup_workspace(work, result, writer_complete=True, durable_recorded=True)
            self.assertFalse(source.exists())

    def test_capture_rejects_source_changes_and_copy_corruption(self):
        for change in ('replacement', 'same-size-content', 'permissions', 'copy-corruption', 'mtime-nanosecond'):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                work = root / 'work'; work.mkdir()
                artifacts = root / 'artifacts'; artifacts.mkdir()
                source = work / 'track'; source.write_bytes(b'original')
                before = source.stat()
                original_copy = shutil.copyfile

                def copy(source_path, destination):
                    # Copy the changed content too: equal hashes must not conceal a write.
                    if change == 'same-size-content':
                        source.write_bytes(b'modified')
                        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
                    result = original_copy(source_path, destination)
                    if change == 'replacement':
                        replacement = work / 'replacement'
                        replacement.write_bytes(b'original')
                        replacement.replace(source)
                    elif change == 'permissions':
                        source.chmod(0o400)
                    elif change == 'copy-corruption':
                        Path(destination).write_bytes(b'corrupt!')
                    elif change == 'mtime-nanosecond':
                        os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
                    return result

                with patch('music_upgrader.capture.shutil.copyfile', side_effect=copy):
                    with self.assertRaisesRegex(ValueError, 'source changed or copy mismatch'):
                        capture_workspace(work, artifacts, 'attempt', writer_complete=True)
                self.assertTrue(source.exists())
                self.assertTrue(all(path.name.endswith('.partial') for path in artifacts.iterdir()))


class StagedObservationTests(unittest.TestCase):
    def test_manifest_preserves_audio_and_survives_source_removal(self):
        from music_upgrader.capture import observe_workspace, verify_artifact
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); work = root / 'staging'; work.mkdir()
            artifacts = root / 'artifacts'; artifacts.mkdir()
            audio = work / 'track.flac'; audio.write_bytes(b'original audio')
            result = observe_workspace(work, artifacts, 'attempt')
            self.assertEqual(audio.read_bytes(), b'original audio')
            self.assertFalse((Path(result['path']) / 'audio').exists())
            self.assertEqual(verify_artifact(result)['version'], 2)
            audio.unlink()
            self.assertEqual(verify_artifact(result)['files'][0]['size_bytes'], 14)
