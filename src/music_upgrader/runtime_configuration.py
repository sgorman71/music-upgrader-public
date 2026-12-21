"""Exclusive connection changes with concurrent read-only worker operation."""
from contextlib import contextmanager
import threading
from urllib.parse import urlsplit


class ConfigurationGate:
    def __init__(self):
        self.condition = threading.Condition(threading.RLock())
        self.readers = 0
        self.writing = False

    @contextmanager
    def read(self):
        with self.condition:
            while self.writing:
                self.condition.wait()
            self.readers += 1
        try:
            yield
        finally:
            with self.condition:
                self.readers -= 1
                self.condition.notify_all()

    @contextmanager
    def write(self):
        with self.condition:
            while self.writing:
                self.condition.wait()
            self.writing = True
            while self.readers:
                self.condition.wait()
        try:
            yield
        finally:
            with self.condition:
                self.writing = False
                self.condition.notify_all()


class RuntimeConfiguration:
    def __init__(self, service, store, planning, acquisition, automation, imports, gate, staging=None, processing_root=None, country='US'):
        self.service, self.store, self.planning = service, store, planning
        self.acquisition, self.automation, self.imports = acquisition, automation, imports
        self.gate, self.staging, self.processing_root, self.country = gate, staging, processing_root, country
        self.plannings = [planning]

    def read(self):
        return self.gate.read()

    def register_planning(self, planning):
        self.plannings.append(planning)

    def public_config(self):
        config = self.store.config()
        return {k:config.get(k,'') for k in ('lidarr_url','tidarr_url')} | {k+'_configured':bool(config.get(k)) for k in ('lidarr_api_key','tidarr_api_key')}

    def merged(self, values):
        config = self.store.config()
        for field in ('lidarr_url','tidarr_url'):
            config[field] = str(values.get(field,config.get(field,''))).strip().rstrip('/')
            url = urlsplit(config[field])
            try:
                port = url.port
            except ValueError:
                raise ValueError('Service port must be between 1 and 65535') from None
            if port == 0:
                raise ValueError('Service port must be between 1 and 65535')
            if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.path or url.query or url.fragment:
                raise ValueError('Enter service URLs as HTTP(S) origins without credentials or paths')
        for field in ('lidarr_api_key','tidarr_api_key'):
            value = str(values.get(field,'')).strip()
            if value:
                config[field] = value
            if any(c in config.get(field,'') for c in ('\r','\n')):
                raise ValueError('API key is invalid')
        if values.get('clear_tidarr_api_key'):
            config['tidarr_api_key'] = ''
        if not config.get('lidarr_api_key'):
            raise ValueError('Lidarr API key is required')
        return config

    def clients(self, config):
        from .adapters import LidarrClient, TidarrCatalogClient
        from .metadata import MetadataService
        return MetadataService(LidarrClient(config['lidarr_url'],config['lidarr_api_key']), TidarrCatalogClient(config['tidarr_url'],self.country,headers={'X-Api-Key':config['tidarr_api_key']} if config.get('tidarr_api_key') else None))

    def save(self, values):
        from .worker import TidarrWorker, UnavailableWorker
        from .imports import LidarrImportClient
        with self.gate.write():
            config = self.merged(values)
            with self.service.connect() as db:
                active = db.execute("SELECT 1 FROM download_jobs WHERE state IN ('queued','submitting','downloading','verifying','needs_reconciliation') LIMIT 1").fetchone()
                pending = db.execute("SELECT 1 FROM import_decisions WHERE state IN ('pending','importing') LIMIT 1").fetchone()
                if active or pending:
                    raise ValueError('Finish or reconcile active downloads and imports before changing connections')
            metadata = self.clients(config)
            metadata.set_catalog_policy(self.automation.policy)
            worker = TidarrWorker(config['tidarr_url'],self.staging,config.get('tidarr_api_key'),processing_root=self.processing_root) if self.staging else UnavailableWorker()
            import_client = LidarrImportClient(config['lidarr_url'],config['lidarr_api_key'])
            old_config = self.store.config()
            changed = config != old_config
            origins_changed = any(config.get(k) != old_config.get(k) for k in ('lidarr_url','tidarr_url'))
            self.store.save_config(config)
            for planning in self.plannings:
                planning.metadata = metadata
            self.automation.planning.metadata = metadata
            self.acquisition.planning.metadata = metadata
            self.acquisition.worker = worker
            if self.imports:
                self.imports.client = import_client
                self.imports.planning.metadata = metadata
            self.automation.lidarr_sync.source = metadata
            if changed:
                with self.service.connect() as db:
                    db.execute('UPDATE lidarr_sync_state SET inventory_attempt_at=NULL')
                    db.execute("UPDATE lidarr_albums SET error='Connection changed; awaiting refresh',attempted_at=NULL")
                if origins_changed:
                    with self.service.connect() as db:
                        db.execute('UPDATE lidarr_sync_state SET inventory_at=NULL,inventory_attempt_at=NULL')
                        db.execute("DELETE FROM catalog_steps WHERE batch_id IN (SELECT id FROM discovery_batches WHERE state='running')")
                    self.automation._inventory_stale = True
                    import json
                    with self.service.connect() as db:
                        rows = db.execute("SELECT * FROM discovery_items WHERE scan_id=(SELECT id FROM discovery_scans ORDER BY (state='running') DESC,rowid DESC LIMIT 1) AND state NOT IN ('planned','unavailable')").fetchall()
                        for row in rows:
                            details = json.loads(row['result_json'])
                            for key in ('library','tidal','catalog_evidence','library_evidence','matching_state','state'):
                                details.pop(key, None)
                            details.update(refresh_requested=True, check_status='queued', reason='Connection changed; fresh matching is required')
                            db.execute("UPDATE discovery_items SET state='pending',result_json=? WHERE scan_id=? AND album_id=?", (json.dumps(details), row['scan_id'], row['album_id']))
                self.automation._inventory = None
                self.automation._inventory_refresh_at = 0
                self.automation._inventory_synced = None
                self.automation._projected_baselines.clear()

    def test(self, source, values):
        config = self.merged(values)
        try:
            metadata = self.clients(config)
            if source == 'lidarr':
                metadata.lidarr.artists()
            elif source == 'tidarr':
                from .worker import TidarrWorker
                worker = TidarrWorker(config['tidarr_url'],self.staging or '/tmp',config.get('tidarr_api_key'))
                worker._json('/api/queue/list?offset=0&limit=1')
            else:
                raise ValueError('Choose Lidarr or Tidarr')
        except Exception:
            raise ValueError('Connection test failed; check URL, authentication and service availability') from None
        return 'Connection successful'
