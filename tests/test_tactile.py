from __future__ import annotations

import unittest

from helpers import config
from heartmuse.core.tactile import TactileProcessor
from heartmuse.core.types import Finger, TactileFrame, matrix_from_backend


def make_frame(ts, values):
    matrix = [[[0] * 6 for _ in range(12)] for _ in range(5)]
    for finger, value in values.items():
        for r in range(3, 9):
            for c in range(1, 5):
                matrix[int(finger)][r][c] = value
    return TactileFrame(timestamp_ms=ts, matrix=matrix_from_backend(matrix))


class TactileTest(unittest.TestCase):
    def setUp(self):
        self.processor = TactileProcessor(config())

    def test_contact_confirm_and_release(self):
        contacts = []
        for i in range(3):
            feats = self.processor.update(make_frame(i * 10, {Finger.INDEX: 200}))
            contacts.append(feats[1].contact)
        self.assertFalse(contacts[0])
        self.assertTrue(contacts[-1])
        self.assertGreaterEqual(feats[1].peak, 100)

        released = False
        for i in range(3, 6):
            feats = self.processor.update(make_frame(i * 10, {}))
        self.assertFalse(feats[1].contact)
        self.assertTrue(self.processor.all_fingers_released())

    def test_no_cross_talk(self):
        for i in range(3):
            feats = self.processor.update(make_frame(i * 10, {Finger.THUMB: 220}))
        self.assertTrue(feats[0].contact)
        for finger in (1, 2, 3, 4):
            self.assertFalse(feats[finger].contact)

    def test_baseline_subtraction(self):
        self.processor.capture_baseline([make_frame(0, {Finger.MIDDLE: 30})])
        feats = self.processor.update(make_frame(10, {Finger.MIDDLE: 30}))
        self.assertEqual(feats[2].peak, 0)
        self.assertFalse(feats[2].contact)


if __name__ == "__main__":
    unittest.main()
