"""Keep readable text and primary controls above WCAG AA contrast."""
import re
import unittest
from pathlib import Path


def luminance(color):
    color = color.lstrip('#')
    if len(color) == 3:
        color = ''.join(character * 2 for character in color)
    channels = [int(color[index:index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4 for value in channels]
    return sum(value * weight for value, weight in zip(linear, (.2126, .7152, .0722)))


class ContrastTests(unittest.TestCase):
    def test_light_and_dark_text_and_primary_buttons(self):
        css = (Path(__file__).resolve().parents[1] / 'src/music_upgrader/static/app.css').read_text()
        themes = re.findall(r':root(?:\[data-theme=dark\])?\s*\{([^}]+)\}', css)
        self.assertEqual(len(themes), 2)
        for theme in themes:
            colors = dict(re.findall(r'--([a-z-]+):\s*(#[0-9a-fA-F]+)', theme))
            for foreground in ('text', 'link', 'alert'):
                for background in ('background', 'surface'):
                    values = sorted((luminance(colors[foreground]), luminance(colors[background])))
                    contrast = (values[1] + .05) / (values[0] + .05)
                    with self.subTest(foreground=foreground, background=background, colors=colors):
                        self.assertGreaterEqual(contrast, 4.5)
