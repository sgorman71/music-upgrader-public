"""Shared UI identity and accessible navigation remain present on every page."""
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

class DesignAssetTests(unittest.TestCase):
 def test_local_identity_and_accessible_shell(self):
  root=Path(__file__).resolve().parents[1]/'src/music_upgrader'
  for name in ('logo.svg','favicon.svg'):
   self.assertTrue(ET.parse(root/'static'/name).getroot().tag.endswith('svg'))
  shell=(root/'templates/base.html').read_text()
  for token in ('rel="icon"','Skip to content','aria-label="Main navigation"','aria-current="page"','id="main-content"'):
   self.assertIn(token,shell)
  for template in (root/'templates').glob('*.html'):
   if template.name!='base.html':self.assertIn('class="page-content page-',template.read_text())
