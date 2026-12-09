from __future__ import annotations

import threading
import time
import unittest

from helpers import config
from heartmuse.core.motion_arbiter import MotionArbiter
from heartmuse.core.types import Pattern


class DummyHand:
    def __init__(self):
        self.stopped = False

    def emergency_stop(self):
        self.stopped = True


class DummyPlayer:
    def __init__(self):
        self.played = []
        self.cancel_event = None

    def play(self, pattern, speed_scale=1.0, pause_scale=1.0, cancel_event=None):
        self.played.append(pattern)
        self.cancel_event = cancel_event
        for _ in range(20):
            if cancel_event is not None and cancel_event.is_set():
                return False
            time.sleep(0.01)
        return True


class DummyTactile:
    def __init__(self, released=True):
        self.released = released

    def all_fingers_released(self):
        return self.released


class ArbiterTest(unittest.TestCase):
    def setUp(self):
        self.hand = DummyHand()
        self.player = DummyPlayer()
        self.arbiter = MotionArbiter(self.hand, self.player)
        self.arbiter.start()

    def tearDown(self):
        self.arbiter.close()

    def test_output_runs_and_calls_done(self):
        done = []
        self.assertTrue(self.arbiter.request_output(Pattern.T, on_done=done.append))
        deadline = time.monotonic() + 2
        while not done and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(done, [True])
        self.assertEqual(self.player.played, [Pattern.T])

    def test_input_lock_rejects_output(self):
        self.assertTrue(self.arbiter.lock_for_input())
        self.assertFalse(self.arbiter.request_output(Pattern.T))

    def test_unlock_requires_release(self):
        self.arbiter.lock_for_input()
        self.assertFalse(self.arbiter.unlock_after_release(DummyTactile(released=False)))
        self.assertTrue(self.arbiter.unlock_after_release(DummyTactile(released=True)))
        self.assertTrue(self.arbiter.request_output(Pattern.T))

    def test_estop_cancels_and_blocks(self):
        done = []
        self.arbiter.request_output(Pattern.H, on_done=done.append)
        time.sleep(0.05)
        self.arbiter.emergency_stop("test")
        self.assertTrue(self.arbiter.estop)
        self.assertTrue(self.hand.stopped)
        self.assertFalse(self.arbiter.request_output(Pattern.T))
        self.assertFalse(self.arbiter.reset_estop(confirmed=False))
        self.assertTrue(self.arbiter.reset_estop(confirmed=True))


if __name__ == "__main__":
    unittest.main()
