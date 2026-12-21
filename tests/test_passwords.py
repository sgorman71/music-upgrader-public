import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from werkzeug.security import generate_password_hash, check_password_hash
from music_upgrader.authentication import PasswordStore, PasswordError


class PasswordTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'admin-password-hash'
        self.initial = generate_password_hash('old-password')
        self.store = PasswordStore(self.path, self.initial)

    def test_bootstrap_and_persistent_override(self):
        self.assertEqual(self.store.current_hash, self.initial)
        self.assertFalse(self.path.exists())
        self.store.change('old-password', 'new-password', 'new-password')
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        restarted = PasswordStore(self.path, self.initial)
        self.assertTrue(check_password_hash(restarted.current_hash, 'new-password'))
        self.assertFalse(check_password_hash(restarted.current_hash, 'old-password'))

    def test_invalid_input_does_not_change_password(self):
        for current, new, confirmation in [('wrong', 'new-password', 'new-password'), ('old-password', 'short', 'short'), ('old-password', 'new-password', 'different'), ('old-password', 'x'*1025, 'x'*1025)]:
            with self.subTest(current=current, length=len(new)), self.assertRaises(PasswordError):
                self.store.change(current, new, confirmation)
        self.assertEqual(self.store.current_hash, self.initial)
        self.assertFalse(self.path.exists())

    def test_failed_replace_preserves_previous_file_and_memory(self):
        self.store.change('old-password', 'new-password', 'new-password')
        previous = self.path.read_text()
        with patch('music_upgrader.authentication.os.replace', side_effect=OSError()), self.assertRaises(PasswordError):
            self.store.change('new-password', 'next-password', 'next-password')
        self.assertEqual(self.path.read_text(), previous)
        self.assertTrue(check_password_hash(self.store.current_hash, 'new-password'))
        self.assertEqual(list(self.path.parent.glob('.admin-password-*')), [])

    def test_unsafe_override_rejected(self):
        self.path.write_text(self.initial)
        self.path.chmod(0o644)
        with self.assertRaises(PasswordError): PasswordStore(self.path, self.initial)
        self.path.unlink(); self.path.symlink_to(self.path.parent / 'missing')
        with self.assertRaises(PasswordError): PasswordStore(self.path, self.initial)

    def test_malformed_override_rejected(self):
        self.path.write_text('not-a-hash');self.path.chmod(0o600)
        with self.assertRaises(PasswordError): PasswordStore(self.path, self.initial)
