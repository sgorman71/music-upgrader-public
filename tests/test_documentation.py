"""Keep current documentation and build inputs aligned with the source tree."""
import ast
import importlib.util
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_docs', ROOT / 'scripts/check-docs.py')
docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docs)


class DocumentationTests(unittest.TestCase):
    def test_current_links_fences_and_source_paths(self):
        errors, count = docs.check(ROOT)
        self.assertGreater(count, 2)
        self.assertEqual(errors, [])

    def test_checker_catches_broken_links_and_unlabelled_examples(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'docs').mkdir()
            (root / 'AGENTS.md').write_text('# Instructions\n')
            (root / 'README.md').write_text('# App\n[Missing](docs/missing.md)\n```\nexample\n```\n')
            errors, _ = docs.check(root)
            self.assertTrue(any('broken link' in error for error in errors))
            self.assertTrue(any('needs a language' in error for error in errors))
            (root / 'docs/guide.md').write_text('# Guide\n## Setup\n')
            (root / 'README.md').write_text('# App\n[Setup](docs/guide.md#setup)\n```bash\ntrue\n```\n')
            self.assertEqual(docs.check(root)[0], [])

    def test_documented_server_flags_cover_parser(self):
        tree = ast.parse((ROOT / 'src/music_upgrader/__main__.py').read_text())
        guide = (ROOT / 'docs/configuration.md').read_text()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'add_argument':
                for argument in node.args:
                    if isinstance(argument, ast.Constant) and isinstance(argument.value, str) and argument.value.startswith('--'):
                        with self.subTest(flag=argument.value):
                            self.assertIn(argument.value, guide)

    def test_documented_cli_command_index_covers_help(self):
        import os
        environment = dict(os.environ, PYTHONPATH=str(ROOT / 'src'))
        result = subprocess.run([sys.executable, '-m', 'music_upgrader.cli', '--help'], cwd=ROOT,
            env=environment, capture_output=True, text=True, check=True)
        choices = re.search(r'\{([^}]+)\}', result.stdout).group(1).split(',')
        guide = (ROOT / 'docs/configuration.md').read_text()
        for command in choices:
            with self.subTest(command=command):
                self.assertIn('`' + command + '`', guide)

    def test_docker_cli_allowlist_includes_each_runtime_asset(self):
        rules = (ROOT / '.dockerignore').read_text().splitlines()
        runtime = ROOT / 'src/music_upgrader'
        assets = [*runtime.joinpath('templates').glob('*.html'), *runtime.joinpath('static').iterdir()]
        for asset in assets:
            if asset.is_file():
                with self.subTest(asset=asset.name):
                    self.assertIn('!' + asset.relative_to(ROOT).as_posix(), rules)

    def test_ci_workflow_script_references_exist(self):
        for workflow in (ROOT / '.github/workflows').glob('*.yml'):
            for path in re.findall(r'scripts/[\w-]+\.(?:py|sh)', workflow.read_text()):
                with self.subTest(workflow=workflow.name, path=path):
                    self.assertTrue((ROOT / path).is_file())

    def test_copyable_shell_examples_have_valid_syntax(self):
        for path in (ROOT / 'README.md', *sorted((ROOT / 'docs').glob('*.md'))):
            for example in re.findall(r'```(?:bash|sh)\n(.*?)```', path.read_text(), re.S):
                with self.subTest(document=path.name, example=example.splitlines()[0]):
                    result = subprocess.run(['bash', '-n'], input=example, text=True, capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
