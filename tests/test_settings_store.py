import tempfile
import unittest
from pathlib import Path
from music_upgrader.workflow import Service
from music_upgrader.settings import SettingsStore,DEFAULTS,discovery_settings

class SettingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.service=Service(Path(self.temp.name)/'state.sqlite')
        self.store=SettingsStore(self.service,Path(self.temp.name)/'connections.json')

    def test_defaults_validation_and_durable_preferences(self):
        self.assertEqual(self.store.discovery(),DEFAULTS)
        self.assertEqual(self.store.login_duration(),3600)
        values=dict(DEFAULTS,albums_per_batch=25,wait_min_minutes=10)
        self.store.save_discovery(values);self.store.save_login_duration(604800)
        self.assertEqual(SettingsStore(self.service).discovery(),values)
        self.assertEqual(self.store.login_duration(),604800)
        for invalid in (dict(values,albums_per_batch=0),dict(values,wait_min_minutes=100),dict(values,recheck_days='bad')):
            with self.assertRaises(ValueError):self.store.save_discovery(invalid)
        with self.assertRaises(ValueError):self.store.save_login_duration(1)

    def test_protected_configuration_and_batch_snapshot(self):
        self.store.save_config({'lidarr_url':'http://fixture','lidarr_api_key':'fixture-key'})
        self.assertEqual(self.store.config()['lidarr_api_key'],'fixture-key')
        self.assertEqual(self.store.path.stat().st_mode & 0o777,0o600)
        with self.service.connect() as db:
            self.assertEqual(discovery_settings(db,{'settings_json':'{"albums_per_batch":3}'})['albums_per_batch'],3)
        self.store.save_discovery(dict(DEFAULTS,albums_per_batch=40))
        with self.service.connect() as db:
            self.assertEqual(discovery_settings(db,{'settings_json':'{"albums_per_batch":3}'})['albums_per_batch'],3)

    def test_connection_symlinks_and_unprotected_files_are_rejected(self):
        target=Path(self.temp.name)/'other'
        target.write_text('original')
        self.store.path.symlink_to(target)
        with self.assertRaises(ValueError):self.store.config()
        with self.assertRaises(ValueError):self.store.save_config({'key':'new'})
        self.assertEqual(target.read_text(),'original')
        self.assertTrue(self.store.path.is_symlink())
        self.store.path.unlink();self.store.path.write_text('{}');self.store.path.chmod(0o644)
        with self.assertRaises(ValueError):self.store.save_config({})
