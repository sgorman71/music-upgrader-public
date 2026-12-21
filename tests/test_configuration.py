import tempfile
import unittest
from pathlib import Path
from music_upgrader.__main__ import read_secret, coordinator_lock, configure_metadata


class ConfigurationTests(unittest.TestCase):
    def test_optional_metadata_sources_validate_without_network(self):
        self.assertIsNone(configure_metadata())
        with self.assertRaises(ValueError):
            configure_metadata(lidarr_url='http://nas:8686')
        with self.assertRaises(ValueError):
            configure_metadata(country='US')
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / 'lidarr-api-key'
            key.write_text('fixture-api-credential')
            key.chmod(0o600)
            metadata = configure_metadata('http://nas:8686', str(key), 'http://nas:8484', 'us')
            self.assertEqual(metadata.country, 'US')
            key.chmod(0o644)
            with self.assertRaises(ValueError):
                configure_metadata('http://nas:8686', str(key), 'http://nas:8484', 'US')

    def test_protected_files_and_single_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secret = root / 'secret'
            secret.write_text('fixture')
            secret.chmod(0o644)
            with self.assertRaises(ValueError):
                read_secret(secret)
            secret.chmod(0o600)
            self.assertEqual(read_secret(secret), 'fixture')
            link = root / 'link'
            link.symlink_to(secret)
            with self.assertRaises(ValueError):
                read_secret(link)
            with coordinator_lock(root / 'workflow.sqlite'):
                with self.assertRaises(ValueError):
                    with coordinator_lock(root / 'workflow.sqlite'):
                        pass
