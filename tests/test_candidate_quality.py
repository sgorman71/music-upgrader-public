"""Album quality categories preserve mixed and incomplete evidence honestly."""
import copy
import unittest
from flask import Flask, render_template
from pathlib import Path
from music_upgrader.web import candidate_quality_summary


class CandidateQualityTests(unittest.TestCase):
    def test_categories_ranges_and_missing_properties(self):
        cases = [
            ([{'codec': 'mp3', 'bits': None}], 'MP3 Lossy'),
            ([{'codec': 'AAC', 'sample_rate_hz': 44100}] * 10, 'AAC Lossy'),
            ([{'codec': 'flac', 'bits': 16}], '16-bit Lossless'),
            ([{'codec': 'alac', 'bits': 24}], '24-bit Lossless'),
            ([{'codec': 'mp3'}, {'codec': 'aac'}], 'MP3 / AAC Lossy'),
            ([{'codec': 'flac', 'bits': 24}, {'codec': 'alac', 'bits': 16}], '16-bit – 24-bit Lossless'),
            ([{'codec': 'mp3'}, {'codec': 'flac', 'bits': 24}], 'MP3 Lossy – 24-bit Lossless'),
            ([{'codec': 'flac'}], 'FLAC Lossless'),
            ([{'codec': 'flac', 'bits': 24}, {'codec': 'alac'}], '24-bit Lossless; Lossless (bit depth varies or unreported)'),
            ([{'codec': 'mp3'}, {'codec': 'flac'}], 'MP3 Lossy; FLAC Lossless'),
            ([{'sample_rate_hz': 44100}], '44.1 kHz'),
            ([{'bits': 24}], '24-bit'),
            ([{'codec': 'unknown'}], 'Unknown quality'),
            ([{'codec': 'flac', 'bits': 0}], 'FLAC Lossless'),
            ([], 'Unknown quality'),
        ]
        for files, expected in cases:
            with self.subTest(expected=expected):
                original = copy.deepcopy(files)
                self.assertEqual(candidate_quality_summary(files), expected)
                self.assertEqual(files, original)
                self.assertNotIn('?', candidate_quality_summary(files))
                self.assertEqual(candidate_quality_summary(list(reversed(files))), expected)

    def test_template_renders_one_category_for_repeated_files_and_escapes_labels(self):
        app = Flask(__name__, template_folder=str(Path(__file__).resolve().parents[1] / 'src/music_upgrader/templates'))
        app.add_template_filter(candidate_quality_summary, 'candidate_quality_summary')
        files = [{'id': index, 'codec': 'aac', 'bits': None, 'sample_rate_hz': 44100} for index in range(10)]
        item = dict(album_id=7, state='candidate', artist='Artist', title='Album', library={'files': files})
        scan = dict(id='scan', state='complete', completed=1, total=1, items=[item])
        with app.test_request_context():
            html = render_template('candidates.html', scan=scan, csrf='fixture')
            self.assertEqual(html.count('AAC Lossy'), 1)
            self.assertNotIn('?-bit', html)
            item['library']['files'] = [{'codec': '<unsafe>'}]
            html = render_template('candidates.html', scan=scan, csrf='fixture')
            self.assertIn('&lt;UNSAFE&gt;', html)
            self.assertNotIn('<UNSAFE>', html)
