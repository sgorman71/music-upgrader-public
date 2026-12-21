"""Start the authenticated download review and explicit import coordinator."""
import argparse
import fcntl
from contextlib import contextmanager
import os
from pathlib import Path
import stat
from waitress import serve
from .web import create_app
from .workflow import Service
from .planning import PlanningService
from .acquisition import AcquisitionService
from .worker import AcquisitionRunner, MetadataRunner, UnavailableWorker, TidarrWorker


def configure_metadata(lidarr_url=None, api_key_file=None, tidarr_url=None, country=None):
    supplied = (lidarr_url, api_key_file, tidarr_url)
    if not any(supplied) and country is None:
        return None
    if not all(supplied):
        raise ValueError('Configure all metadata origins and the protected Lidarr key file')
    from .adapters import LidarrClient, TidarrCatalogClient
    from .metadata import MetadataService
    return MetadataService(LidarrClient(lidarr_url, read_secret(api_key_file)),
                           TidarrCatalogClient(tidarr_url, country or 'US'))



def read_secret(filename):
    path = Path(filename)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError('Secret files must be regular files accessible only to their owner')
    value = path.read_text().strip()
    if not value:
        raise ValueError('Empty secret file')
    return value


@contextmanager
def coordinator_lock(database):
    """Keep two server processes from owning one database/workspace."""
    with open(str(database) + '.lock', 'a') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another coordinator owns this database') from None
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def connection_settings(service, args):
    """Saved keys take precedence without opening unused bootstrap files."""
    from .settings import SettingsStore
    store = SettingsStore(service, Path(args.database).resolve().parent / 'settings.json', initial_config={
        'lidarr_url': args.lidarr_url or '', 'tidarr_url': args.tidarr_url or ''})
    saved = store.config()
    for key, filename in (('lidarr_api_key', args.lidarr_api_key_file), ('tidarr_api_key', args.tidarr_api_key_file)):
        if key not in saved:
            store.initial_config[key] = read_secret(filename) if filename else ''
    return store


def main():
    parser = argparse.ArgumentParser(description='Music download review and explicit Lidarr import coordinator')
    parser.add_argument('--database', required=True)
    parser.add_argument('--admin-password-hash-file', required=True)
    parser.add_argument('--cli-token-file', required=True)
    parser.add_argument('--session-secret-file', required=True)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8787)
    parser.add_argument('--lidarr-url')
    parser.add_argument('--lidarr-api-key-file')
    parser.add_argument('--tidarr-url')
    parser.add_argument('--tidal-country')
    parser.add_argument('--tidarr-staging')
    parser.add_argument('--tidarr-api-key-file')
    parser.add_argument('--tidarr-processing-root')
    parser.add_argument('--lidarr-staging', default='/data/staging')
    parser.add_argument('--allow-multi-album-downloads', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    session_secret = read_secret(args.session_secret_file)
    token = read_secret(args.cli_token_file)
    password_hash = read_secret(args.admin_password_hash_file)
    metadata = None
    if len(session_secret) < 32 or len(token) < 32:
        parser.error('Session secret and CLI token must contain at least 32 characters')
    with coordinator_lock(args.database):
        service = Service(args.database)
        from .settings import SettingsStore
        from .runtime_configuration import RuntimeConfiguration, ConfigurationGate
        settings_store = connection_settings(service, args)
        config = settings_store.config()
        if config.get('lidarr_url') and config.get('tidarr_url') and config.get('lidarr_api_key'):
            from .adapters import LidarrClient, TidarrCatalogClient
            from .metadata import MetadataService
            metadata = MetadataService(LidarrClient(config['lidarr_url'],config['lidarr_api_key']), TidarrCatalogClient(config['tidarr_url'],args.tidal_country or 'US',headers={'X-Api-Key':config['tidarr_api_key']} if config.get('tidarr_api_key') else None))
        worker = TidarrWorker(config['tidarr_url'], args.tidarr_staging, config.get('tidarr_api_key'), processing_root=args.tidarr_processing_root) if args.tidarr_staging and config.get('tidarr_url') else UnavailableWorker()
        planning = PlanningService(service, metadata)
        from .imports import ImportService, LidarrImportClient
        imports = ImportService(service, planning, LidarrImportClient(config['lidarr_url'], config['lidarr_api_key']) if config.get('lidarr_url') and config.get('lidarr_api_key') else None,
            staging=args.tidarr_staging, lidarr_staging=args.lidarr_staging) if args.tidarr_staging else None
        acquisition = AcquisitionService(service, planning, worker)
        acquisition.imports = imports
        from .discovery import AutomationService
        automation = AutomationService(planning)
        metadata_runner = MetadataRunner(automation)
        lidarr_runner = MetadataRunner(automation.lidarr_sync) if automation.lidarr_sync else None
        from .authentication import PasswordStore
        password_store = PasswordStore(Path(args.database).resolve().parent / 'admin-password-hash', password_hash)
        from .lidarr_sync import LidarrSync
        if automation.lidarr_sync is None:
            automation.lidarr_sync = LidarrSync(service, metadata)
            lidarr_runner = MetadataRunner(automation.lidarr_sync)
        gate = ConfigurationGate()
        configuration = RuntimeConfiguration(service, settings_store, planning, acquisition, automation, imports, gate, args.tidarr_staging, args.tidarr_processing_root, args.tidal_country or 'US')
        metadata_runner.configuration_gate = gate
        lidarr_runner.configuration_gate = gate
        app = create_app(service, session_secret, password_hash, token, metadata=metadata, acquisition=acquisition, imports=imports, automation=automation, password_store=password_store, settings_store=settings_store, configuration=configuration)
        runner = AcquisitionRunner(acquisition)
        runner.configuration_gate = gate
        runner.start()
        metadata_runner.start()
        if lidarr_runner:
            lidarr_runner.start()
        try:
            serve(app, host=args.host, port=args.port, threads=4, clear_untrusted_proxy_headers=True)
        finally:
            metadata_runner.stop()
            if lidarr_runner:
                lidarr_runner.stop()
            runner.stop()


if __name__ == '__main__':
    main()
