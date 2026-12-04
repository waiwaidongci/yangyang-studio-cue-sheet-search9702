import unittest

from service.domain import timecode_search


class FrameRules(unittest.TestCase):
    def test_equivalent_frame_rates_share_tick_range(self):
        a = {"fps": 25, "in": 50, "out": 75}
        b = {"fps": 60, "in": 120, "out": 180}
        self.assertEqual(timecode_search.bounds(a), timecode_search.bounds(b))

    def test_invalid_timecode_frame_rejected(self):
        with self.assertRaisesRegex(ValueError, "out of range"):
            timecode_search.frame("00:00:02:24", 24)

    def test_endpoints_may_touch_without_intersection(self):
        self.assertIsNone(timecode_search.intersection({"start_tick": 0, "end_tick": 20},
                                              {"start_tick": 20, "end_tick": 40}))

    def test_coverage_unions_nested_and_adjacent_intervals(self):
        self.assertEqual(timecode_search.coverage([(13, 15), (10, 15), (19, 20), (10, 12), (15, 18)]), 9)

    def test_prefer_approved_over_longer_provisional_take(self):
        approved = ((140, 150), {"details": {"take": "approved", "priority": 2}, "source": "b"})
        provisional = ((120, 150), {"details": {"take": "provisional", "priority": 5}, "source": "a"})
        self.assertEqual(timecode_search.pick([provisional, approved]), approved)

    def test_artist_matching_uses_whole_normalized_words(self):
        self.assertEqual(timecode_search.terms("Noémie Frédéric"), {"noemie", "frederic"})
