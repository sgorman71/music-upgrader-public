"""Exercise real Git archive context boundaries without NAS access."""
import importlib.util
import io
from pathlib import Path
import subprocess
import shutil
import tarfile
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("nas_build", Path(__file__).resolve().parents[1] / "scripts/nas-build.py")
nas = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nas)

class NasBuildTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('git'), 'Mac deployment context test requires Git; verified locally')
    def test_context_contains_source_but_not_unrelated_tracked_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("Dockerfile", "requirements.lock", ".dockerignore", "src/app.py", "migrations/001.sql", "secrets/token", "audio/song.flac"):
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("example")
            def git(*args):
                return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL).decode().strip()
            git("init")
            git("add", ".")
            git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "test")
            revision = git("rev-parse", "HEAD")
            archive = nas.source_context(revision, cwd=root)
            with tarfile.open(fileobj=io.BytesIO(archive)) as context:
                names = context.getnames()
            self.assertIn("src/app.py", names)
            self.assertIn("migrations/001.sql", names)
            self.assertFalse(any(n.startswith(("secrets", "audio", ".git/")) for n in names))
            self.assertEqual(nas.image_tag(revision), "music-upgrader:" + revision[:12])

    def test_rejects_unresolved_or_injected_revision(self):
        for value in ("main", "abc", "a" * 40 + "?x=1"):
            with self.assertRaises(ValueError):
                nas.image_tag(value)

    def test_engine_build_errors_fail_before_deployment(self):
        with self.assertRaises(SystemExit):
            nas.consume_build([b'{"stream":"Step 1/2"}\n', b'{"error":"build failed"}\n'])
        with self.assertRaises(SystemExit):
            nas.consume_build([b'{"errorDetail":{"message":"failed"}}\n'])


class PortainerArgumentsTests(unittest.TestCase):
    def valid_args(self):
        return ['--portainer-url', 'https://portainer.example.invalid', '--endpoint-id', '7', '--endpoint-name', 'build-engine', '--api-key-file', '/protected/api-key']

    def test_explicit_target_and_credentials(self):
        args = nas.parse_args(self.valid_args())
        self.assertEqual(args.endpoint_id, 7)
        self.assertEqual(args.endpoint_name, 'build-engine')
        self.assertEqual(args.portainer_url, 'https://portainer.example.invalid')

    def test_missing_or_unsafe_target_is_rejected(self):
        from contextlib import redirect_stderr
        for argv in ([], self.valid_args() + ['--keychain-service', 'example'], self.valid_args() + ['--endpoint-id', '0'], self.valid_args() + ['--portainer-url', 'https://user:password@example.invalid']):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                nas.parse_args(argv)

    def test_empty_key_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / 'key'
            key.write_text('  ')
            key.chmod(0o600)
            args = nas.parse_args(self.valid_args() + ['--api-key-file', str(key)])
            with self.assertRaises(SystemExit):
                nas.read_api_key(args)
            key.write_text('example-key\n')
            self.assertEqual(nas.read_api_key(args), 'example-key')

    def test_stack_update_requires_explicit_stack(self):
        from contextlib import redirect_stderr
        for extra in (['--stack-file', 'stack.yaml'], ['--stack-id', '8']):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                nas.parse_args(self.valid_args() + extra)
        self.assertEqual(nas.parse_args(self.valid_args() + ['--stack-file', 'stack.yaml', '--stack-id', '8']).stack_id, 8)

    def test_api_key_permissions_and_symlinks_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / 'key'
            key.write_text('example-key')
            key.chmod(0o644)
            args = nas.parse_args(self.valid_args() + ['--api-key-file', str(key)])
            with self.assertRaises(ValueError):
                nas.read_api_key(args)
            key.chmod(0o600)
            link = Path(directory) / 'link'
            link.symlink_to(key)
            args.api_key_file = link
            with self.assertRaises(ValueError):
                nas.read_api_key(args)

    def test_authenticated_redirects_are_blocked(self):
        self.assertIsNone(nas.NoRedirect().redirect_request(None, None, 302, 'Found', {}, 'https://other.example.invalid'))
