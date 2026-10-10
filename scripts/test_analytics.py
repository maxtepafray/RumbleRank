#!/usr/bin/env python3
"""Report calculations use complete retained observations, not chart samples."""
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from rumble_rank.analytics import recording_report
from rumble_rank.history import HistoryStore
from rumble_rank.server import history_payload


class Reports(unittest.TestCase):
    def test_live_window_and_weighted_average(self):
        data = [dict(t=1,st=1,v=999,l=1), dict(t=100,st=2,v=10,l=10,r=4,m=2),
                dict(t=130,v=30),dict(t=190,v=50,l=18,r=2,m=8),dict(t=220,st=0,v=999,l=30)]
        report = recording_report(data)
        self.assertEqual(report['peak_viewers'],50)
        self.assertEqual(report['average_viewers'],23.3)
        self.assertEqual(report['viewer_coverage_seconds'],90)
        self.assertEqual(report['likes_change'],8)
        self.assertEqual(report['best_rank'],2)
        self.assertEqual(report['peak_chat_at'],190)
        self.assertEqual(report['alignment_at'],100)

    def test_no_average_across_gaps_or_missing_values(self):
        report = recording_report([dict(t=1,v=5),dict(t=31),dict(t=61,v=10),dict(t=600,v=100)])
        self.assertIsNone(report['average_viewers'])
        self.assertEqual(report['peak_viewers'],100)
        self.assertEqual(report['alignment_basis'],'first_sample')

    def test_upcoming_has_no_live_report(self):
        report = recording_report([dict(t=1,st=1,v=10),dict(t=400,v=20)])
        self.assertEqual(report['samples'],0)
        self.assertIsNone(report['peak_viewers'])

    def test_zero_signed_likes_and_late_start(self):
        report = recording_report([dict(t=100,st=2,s=50,v=0,l=5),dict(t=130,v=0,l=0)])
        self.assertEqual(report['average_viewers'],0)
        self.assertEqual(report['likes_change'],-5)
        self.assertEqual(report['alignment_at'],50)
        self.assertIsNone(recording_report([dict(t=1,v=20,l=5)])['likes_change'])

    def test_report_independent_of_chart_range_and_thinning(self):
        with tempfile.TemporaryDirectory() as tmp, patch('rumble_rank.history._now', return_value=200):
            store=HistoryStore(Path(tmp))
            for p in [dict(t=100,v=500),dict(t=130,v=10),dict(t=160,v=20)]:
                store.record('42',p)
            payload=history_payload(store,'42',since=130,points=1)
            self.assertEqual(payload['report']['peak_viewers'],500)
            self.assertEqual(payload['report']['total_samples'],3)
            self.assertTrue(all(p['t']>=130 for p in payload['points']))


if __name__ == '__main__': unittest.main()
