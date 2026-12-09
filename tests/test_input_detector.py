from __future__ import annotations

import unittest

from helpers import config, features
from heartmuse.core.input_detector import InputGestureDetector
from heartmuse.core.types import Finger


class InputDetectorTest(unittest.TestCase):
    def make(self):
        events = []
        detector = InputGestureDetector(config(), events.append)
        detector.start_session("test", now_ms=0)
        return detector, events

    def test_thumb_tap_is_ack_yes(self):
        detector, events = self.make()
        detector.update(features([Finger.THUMB]), 1000)
        detector.update(features([Finger.THUMB]), 1100)
        detector.update(features([]), 1200)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].event, "ACK_YES")
        self.assertEqual(events[0].finger_id, "thumb")

    def test_index_tap_is_repeat(self):
        detector, events = self.make()
        detector.update(features([Finger.INDEX]), 1000)
        detector.update(features([]), 1150)
        self.assertEqual([e.event for e in events], ["REPEAT"])

    def test_middle_tap_is_need_water(self):
        detector, events = self.make()
        detector.update(features([Finger.MIDDLE]), 1000)
        detector.update(features([]), 1150)
        self.assertEqual([e.event for e in events], ["NEED_WATER"])

    def test_long_press_fires_help_immediately(self):
        detector, events = self.make()
        detector.update(features([Finger.RING]), 1000)
        detector.update(features([Finger.RING]), 1700)
        self.assertEqual(events, [])
        detector.update(features([Finger.RING]), 1850)
        self.assertEqual([e.event for e in events], ["HELP"])
        # 释放后不再产生第二个事件
        detector.update(features([]), 2000)
        self.assertEqual([e.event for e in events], ["HELP"])

    def test_multi_finger_is_rejected(self):
        detector, events = self.make()
        detector.update(features([Finger.THUMB, Finger.INDEX]), 1000)
        detector.update(features([]), 1200)
        self.assertEqual(events, [])

    def test_slide_is_rejected(self):
        detector, events = self.make()
        detector.update(features([Finger.INDEX]), 1000)
        detector.update(features([]), 1150)
        self.assertEqual([e.event for e in events], ["REPEAT"])
        # 释放后 100ms 内又碰到另一根手指 → 判滑动，不产生事件
        detector.update(features([Finger.MIDDLE]), 1250)
        detector.update(features([]), 1400)
        self.assertEqual([e.event for e in events], ["REPEAT"])

    def test_disabled_event_suppressed(self):
        cfg = config()
        cfg.enabled_events = {"HELP"}
        events = []
        detector = InputGestureDetector(cfg, events.append)
        detector.start_session("test", now_ms=0)
        detector.update(features([Finger.THUMB]), 1000)
        detector.update(features([]), 1150)
        self.assertEqual(events, [])


if __name__ == "__main__":
    unittest.main()
