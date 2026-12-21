import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from music_upgrader.runtime_configuration import RuntimeConfiguration, ConfigurationGate


class RuntimeConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.secret = {'lidarr_url':'http://lidarr:8686','lidarr_api_key':'hidden','tidarr_url':'http://tidarr:3000','tidarr_api_key':'optional'}
        self.store = SimpleNamespace(config=lambda:dict(self.secret))
        self.runtime = RuntimeConfiguration(None,self.store,None,None,None,None,ConfigurationGate())

    def test_blank_keys_retain_and_optional_key_can_be_cleared(self):
        merged = self.runtime.merged({'lidarr_api_key':'','tidarr_api_key':''})
        self.assertEqual(merged,self.secret)
        self.assertEqual(self.runtime.merged({'clear_tidarr_api_key':True})['tidarr_api_key'],'')
        self.assertNotIn('hidden',str(self.runtime.public_config()))
        self.assertTrue(self.runtime.public_config()['lidarr_api_key_configured'])

    def test_invalid_origin_and_header_rejected_without_echoing_values(self):
        for value in ('file:///private','http://user:secret@host','http://host/path','http://host?key=secret','http://host:not-a-port','http://host:65536','http://host:0'):
            with self.subTest(value=value),self.assertRaises(ValueError) as error:
                self.runtime.merged({'lidarr_url':value})
            self.assertNotIn(value,str(error.exception))
        with self.assertRaises(ValueError):
            self.runtime.merged({'lidarr_api_key':'bad\nheader'})

    def test_connection_failure_is_sanitized(self):
        self.runtime.clients = Mock(side_effect=RuntimeError('private response secret'))
        with self.assertRaises(ValueError) as error:
            self.runtime.test('lidarr',{})
        self.assertNotIn('secret',str(error.exception))

    def test_distinct_readers_can_run_together(self):
        gate = ConfigurationGate()
        with gate.read(),gate.read():
            self.assertEqual(gate.readers,2)
        with gate.write():
            self.assertTrue(gate.writing)
        self.assertFalse(gate.writing)

    def test_live_activation_and_origin_changes_invalidate_only_current_discovery(self):
        import tempfile,json
        from pathlib import Path
        from music_upgrader.workflow import Service
        from music_upgrader.settings import SettingsStore
        from music_upgrader.planning import PlanningService
        from music_upgrader.discovery import AutomationService
        from music_upgrader.lidarr_sync import LidarrSync
        from music_upgrader.imports import ImportService
        with tempfile.TemporaryDirectory() as folder:
            service=Service(Path(folder)/'state.sqlite')
            planning=PlanningService(service,None)
            automation=AutomationService(planning)
            automation.lidarr_sync=LidarrSync(service,None)
            automation.lidarr_sync.tick()
            acquisition=SimpleNamespace(planning=planning,worker=None)
            imports=ImportService(service,planning,staging=folder)
            store=SettingsStore(service,Path(folder)/'settings.json',initial_config=self.secret)
            runtime=RuntimeConfiguration(service,store,planning,acquisition,automation,imports,ConfigurationGate(),staging=folder)
            with service.connect() as db:
                db.execute("INSERT INTO discovery_scans(id,state,created_at) VALUES('old','complete',1),('new','running',2)")
                db.execute('UPDATE lidarr_sync_state SET inventory_at=123,inventory_attempt_at=123')
                db.execute("INSERT INTO discovery_batches(id,state,created_at,requests) VALUES('batch','running',1,7)")
                db.execute("INSERT INTO catalog_steps VALUES('batch',1,'lookup','{}')")
                for scan in ('old','new'):
                    db.execute("INSERT INTO discovery_items(scan_id,album_id,state,result_json) VALUES(?,1,'candidate',?)",(scan,json.dumps({'tidal':{'id':4},'last_checked_at':123,'state':'matched'})))
            original_merge=runtime.merged
            def merge_while_exclusive(values):
                self.assertTrue(runtime.gate.writing)
                return original_merge(values)
            runtime.merged=merge_while_exclusive
            runtime.save({'lidarr_url':'http://new-lidarr:8686'})
            self.assertIsNotNone(imports.client)
            self.assertIs(planning.metadata,automation.lidarr_sync.source)
            with service.connect() as db:
                self.assertIsNone(db.execute('SELECT inventory_at FROM lidarr_sync_state').fetchone()[0])
                self.assertEqual(db.execute('SELECT count(*) FROM catalog_steps').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT requests FROM discovery_batches').fetchone()[0],7)
                old=db.execute("SELECT state FROM discovery_items WHERE scan_id='old'").fetchone()[0]
                new=db.execute("SELECT * FROM discovery_items WHERE scan_id='new'").fetchone()
            self.assertTrue(automation._inventory_stale)
            self.assertEqual(old,'candidate');self.assertEqual(new['state'],'pending')
            details=json.loads(new['result_json']);self.assertNotIn('tidal',details)
            self.assertEqual(details['last_checked_at'],123)

    def test_saved_keys_skip_missing_bootstrap_files_and_retain_explicit_empty_key(self):
        import tempfile,json,os
        from pathlib import Path
        from unittest.mock import patch
        from music_upgrader.__main__ import connection_settings
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'settings.json'
            path.write_text(json.dumps({'lidarr_api_key':'saved','tidarr_api_key':''}))
            os.chmod(path,0o600)
            args=SimpleNamespace(database=str(Path(folder)/'state.sqlite'),lidarr_url='http://lidarr',tidarr_url='http://tidarr',lidarr_api_key_file='missing',tidarr_api_key_file='missing')
            with patch('music_upgrader.__main__.read_secret',side_effect=AssertionError('Unused bootstrap opened')):
                config=connection_settings(None,args).config()
            self.assertEqual(config['lidarr_api_key'],'saved')
            self.assertEqual(config['tidarr_api_key'],'')
