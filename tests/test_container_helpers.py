import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('container_smoke', Path(__file__).resolve().parents[1] / 'scripts/container-smoke.py')
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


class ContainerHelperTests(unittest.TestCase):
    def test_root_runtime_rejected(self):
        with patch.object(helper.os, 'getuid', return_value=0):
            with self.assertRaisesRegex(RuntimeError, 'identity'):
                helper.check_contract()

    def test_writable_source_rejected(self):
        with patch.object(helper.os, 'getuid', return_value=10001), patch.object(helper.os, 'getgid', return_value=10001), patch.object(helper.os, 'access', return_value=True):
            with self.assertRaisesRegex(RuntimeError, 'Application'):
                helper.check_contract()

    def test_readonly_state_rejected(self):
        with patch.object(helper.os, 'getuid', return_value=10001), patch.object(helper.os, 'getgid', return_value=10001), patch.object(helper.os, 'access', return_value=False):
            with self.assertRaisesRegex(RuntimeError, 'State'):
                helper.check_contract()

    def test_arbitrary_nonroot_identity_supported(self):
        with patch.object(helper.os, 'getuid', return_value=23456), patch.object(helper.os, 'getgid', return_value=23456), patch.object(helper.os, 'access', side_effect=[False, False, False, True]):
            helper.check_contract()

    def test_root_group_rejected(self):
        with patch.object(helper.os, 'getuid', return_value=10001), patch.object(helper.os, 'getgid', return_value=0):
            with self.assertRaisesRegex(RuntimeError, 'identity'):
                helper.check_contract()
