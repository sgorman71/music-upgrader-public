import unittest
from music_upgrader.policy import evaluate_track, evaluate_album

class PolicyTests(unittest.TestCase):
    def result(self, baseline, bits=24, rate=96000):
        return evaluate_track(baseline, {'codec':'flac', 'bits':bits, 'sample_rate_hz':rate, 'channels':2, 'atmos':False, 'decode_status':'complete'}, edition_confirmed=True)
    def test_lossy_and_incomparable(self):
        self.assertEqual(self.result({'codec':'mp3'})['outcome'], 'eligible')
        self.assertEqual(self.result({'codec':'flac','bits':16,'sample_rate_hz':192000})['outcome'], 'review_required')
    def test_album_coverage(self):
        track = self.result({'codec':'mp3'})
        self.assertEqual(evaluate_album([track])['outcome'], 'review_required')
        self.assertEqual(evaluate_album([track], complete=True)['outcome'], 'eligible')

    def test_unknown_equal_downgrade_and_unconfirmed(self):
        self.assertEqual(self.result({'codec':'mystery'})['outcome'], 'review_required')
        for baseline in ({'codec':'flac','bits':24,'sample_rate_hz':96000}, {'codec':'flac','bits':32,'sample_rate_hz':44100}, {'codec':'flac'}):
            self.assertEqual(self.result(baseline)['outcome'], 'review_required')
        self.assertEqual(evaluate_track({'codec':'mp3'}, {'codec':'flac'})['outcome'], 'review_required')

    def test_mixed_resolution(self):
        tracks = [self.result({'codec':'mp3'}), self.result({'codec':'mp3'},16,44100)]
        self.assertIn('mixed_resolution', evaluate_album(tracks,complete=True)['reasons'])

    @unittest.skipUnless(__import__('shutil').which('ffmpeg'), 'Full decode is checked locally and in the NAS runtime')
    def test_decode_and_measure_wave(self):
        import tempfile
        import wave
        from pathlib import Path
        from music_upgrader.policy import measure_file, decode_file
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'tiny.wav'
            with wave.open(str(path), 'wb') as output:
                output.setnchannels(2); output.setsampwidth(2); output.setframerate(44100)
                output.writeframes(b'\0' * 4410 * 4)
            measured = measure_file(path)
            self.assertEqual(measured['decode_status'], 'complete')
            self.assertEqual(measured['bits'],16)
            self.assertIsNone(measured['atmos'])
            self.assertEqual(decode_file(path, executable='/nonexistent/decoder'), 'failed')

    def test_measured_stereo_flac_has_no_atmos(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from music_upgrader.policy import measure_file
        audio = type('FLAC', (), {})()
        audio.info = SimpleNamespace(bits_per_sample=24, sample_rate=96000, channels=2, length=1)
        with patch('mutagen.File', return_value=audio), patch('music_upgrader.policy.decode_file', return_value='complete'):
            self.assertIs(measure_file('fixture.flac')['atmos'], False)
        audio.info.channels = 6
        with patch('mutagen.File', return_value=audio), patch('music_upgrader.policy.decode_file', return_value='complete'):
            self.assertIsNone(measure_file('fixture.flac')['atmos'])
