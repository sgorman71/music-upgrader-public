"""Source-only Tidarr build context; runtime data stays out of the image."""
import importlib.util
import io
from pathlib import Path
import tarfile
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('tidarr_build', Path(__file__).resolve().parents[1]/'scripts/build-tidarr-hires.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class TidarrBuildTests(unittest.TestCase):
    def test_context_excludes_external_runtime_and_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for name in ('api/src/app.ts','app/src/app.tsx','Dockerfile','pnpm-lock.yaml','secrets/token','shared/.tiddl/auth.json','staging/song.flac','.git/config'):
                file = source/name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text('fixture')
            with tarfile.open(fileobj=io.BytesIO(module.build_context(source))) as archive:
                names = archive.getnames()
            self.assertIn('api/src/app.ts',names)
            self.assertIn('app/src/app.tsx',names)
            self.assertFalse(any(n.startswith(('secrets','shared','staging','.git')) for n in names))


class PortainerArgumentsTests(unittest.TestCase):
    def valid_args(self):
        return ['--portainer-url', 'https://portainer.example.invalid', '--endpoint-id', '7', '--endpoint-name', 'build-engine', '--api-key-file', '/protected/api-key']

    def test_explicit_target_and_credentials(self):
        args = module.parse_args(self.valid_args())
        self.assertEqual(args.endpoint_id, 7)
        self.assertEqual(args.endpoint_name, 'build-engine')
        self.assertEqual(args.portainer_url, 'https://portainer.example.invalid')

    def test_missing_or_unsafe_target_is_rejected(self):
        from contextlib import redirect_stderr
        for argv in ([], self.valid_args() + ['--keychain-service', 'example'], self.valid_args() + ['--endpoint-id', '0'], self.valid_args() + ['--portainer-url', 'https://user:password@example.invalid']):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                module.parse_args(argv)

    def test_empty_key_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / 'key'
            key.write_text('  ')
            key.chmod(0o600)
            args = module.parse_args(self.valid_args() + ['--api-key-file', str(key)])
            with self.assertRaises(SystemExit):
                module.read_api_key(args)
            key.write_text('example-key\n')
            self.assertEqual(module.read_api_key(args), 'example-key')

    def test_prepare_only_needs_no_portainer_configuration(self):
        self.assertTrue(module.parse_args(['--prepare-only']).prepare_only)

    def test_api_key_permissions_and_symlinks_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / 'key'
            key.write_text('example-key')
            key.chmod(0o644)
            args = module.parse_args(self.valid_args() + ['--api-key-file', str(key)])
            with self.assertRaises(ValueError):
                module.read_api_key(args)
            key.chmod(0o600)
            link = Path(directory) / 'link'
            link.symlink_to(key)
            args.api_key_file = link
            with self.assertRaises(ValueError):
                module.read_api_key(args)

    def test_authenticated_redirects_are_blocked(self):
        self.assertIsNone(module.NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://other.example.invalid'))
