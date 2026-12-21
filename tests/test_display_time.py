"""Eastern dates honor daylight saving and distinguish repeated hours."""
import unittest
from datetime import datetime, timezone, timedelta
from music_upgrader.display_time import EASTERN, local_time, local_label

class DisplayTimeTests(unittest.TestCase):
    def stamp(self, text):return int(datetime.fromisoformat(text).timestamp()*1000)
    def test_winter_and_summer_offsets(self):
        self.assertEqual(local_time(self.stamp('2026-12-21T13:27:00+00:00')),'2026-12-21 08:27:00 EST (-0500)')
        self.assertEqual(local_time(self.stamp('2026-07-01T12:00:00+00:00')),'2026-07-01 08:00:00 EDT (-0400)')
        self.assertEqual(local_time(None),'Unknown')
    def test_fall_repeated_hours_are_distinct(self):
        self.assertNotEqual(local_label(self.stamp('2026-11-01T05:30:00+00:00')),local_label(self.stamp('2026-11-01T06:30:00+00:00')))
    def test_local_date_spans_23_and_25_hours(self):
        for day,hours in [(datetime(2026,3,8,tzinfo=EASTERN),23),(datetime(2026,11,1,tzinfo=EASTERN),25)]:
            self.assertEqual(((day+timedelta(days=1)).timestamp()-day.timestamp())/3600,hours)
