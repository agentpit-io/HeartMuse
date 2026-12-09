from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from helpers import config
from heartmuse.core.dialog import DialogController
from heartmuse.core.logger import EventLogger
from heartmuse.core.types import InputEvent


class FakeHand:
    def data_healthy(self):
        return True


class FakeTactile:
    def __init__(self):
        self.released = True

    def all_fingers_released(self):
        return self.released

    def get_finger_features(self):
        return []


class FakeInputDetector:
    def __init__(self):
        self.started = []
        self.stopped = 0

    def start_session(self, session_id):
        self.started.append(session_id)

    def stop_session(self):
        self.stopped += 1


class FakeArbiter:
    def __init__(self):
        self.estop = False
        self.locked_for_input = False
        self.busy = False
        self.requests = []
        self.cancelled = 0
        self.auto_done = True

    def request_output(self, pattern, session_id="", priority=0, speed_scale=1.0,
                       pause_scale=1.0, on_done=None):
        if self.estop or self.locked_for_input:
            return False
        self.requests.append((pattern, speed_scale, pause_scale))
        if on_done and self.auto_done:
            on_done(True)
        return True

    def cancel_output(self, reason=""):
        self.cancelled += 1

    def lock_for_input(self):
        self.locked_for_input = True
        return True

    def unlock_after_release(self, tactile):
        if not tactile.all_fingers_released():
            return False
        self.locked_for_input = False
        return True

    def emergency_stop(self, reason=""):
        self.estop = True
        self.locked_for_input = True

    def reset_estop(self, confirmed=False):
        if not confirmed:
            return False
        self.estop = False
        self.locked_for_input = False
        return True


def make_event(event, finger="thumb", gesture="single", duration=150):
    return InputEvent(
        event=event,
        source="test",
        finger_id=finger,
        gesture=gesture,
        duration_ms=duration,
        timestamp_ms=1000,
        session_id="s1",
    )


class DialogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logger = EventLogger(Path(self.tmp.name) / "events.jsonl", echo_console=False)
        self.cfg = config()
        self.hand = FakeHand()
        self.tactile = FakeTactile()
        self.arbiter = FakeArbiter()
        self.detector = FakeInputDetector()
        self.dialog = DialogController(
            self.cfg, self.hand, self.tactile, self.arbiter, self.detector, self.logger
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_ack_yes_confirms(self):
        self.assertTrue(self.dialog.select_message("WAIT"))
        self.assertTrue(self.dialog.send())
        self.assertEqual(self.dialog.state.value, "INPUT")
        self.dialog.handle_input(make_event("ACK_YES"))
        self.assertEqual(self.dialog.state.value, "CONFIRMED")

    def test_repeat_resends_with_slower_params(self):
        self.assertTrue(self.dialog.select_message("WAIT"))
        self.assertTrue(self.dialog.send())
        self.dialog.handle_input(make_event("REPEAT", finger="index"))
        self.assertEqual(self.dialog.state.value, "RETRY")
        self.dialog.tick()
        self.assertEqual(self.dialog.state.value, "INPUT")
        self.assertEqual(self.dialog.repeat_count, 1)
        pattern, speed, pause = self.arbiter.requests[-1]
        self.assertLess(speed, 1.0)
        self.assertGreater(pause, 1.0)

    def test_need_water_sets_alert(self):
        self.assertTrue(self.dialog.select_message("WAIT"))
        self.assertTrue(self.dialog.send())
        self.dialog.handle_input(make_event("NEED_WATER", finger="middle"))
        self.assertEqual(self.dialog.state.value, "NEED_ALERT")

    def test_help_cancels_output(self):
        self.assertTrue(self.dialog.select_message("WAIT"))
        self.assertTrue(self.dialog.send())
        self.dialog.handle_input(make_event("HELP", finger="ring", gesture="long", duration=900))
        self.assertEqual(self.dialog.state.value, "HELP")
        self.assertEqual(self.arbiter.cancelled, 1)

    def test_disabled_event_ignored(self):
        self.assertTrue(self.dialog.select_message("WAIT"))
        self.assertTrue(self.dialog.send())
        self.dialog.handle_input(make_event("FAMILY", finger="little"))
        self.assertEqual(self.dialog.state.value, "INPUT")

    def test_input_requires_release(self):
        self.assertTrue(self.dialog.select_message("WAIT"))
        self.assertTrue(self.dialog.send())
        # 用户手指还按着时确认：输入会话退出，但运动保持锁定
        self.tactile.released = False
        self.dialog.handle_input(make_event("ACK_YES"))
        self.dialog.select_message("SOMEONE")
        self.assertFalse(self.dialog.send())
        # 手指释放后允许输出
        self.tactile.released = True
        self.assertTrue(self.dialog.send())


if __name__ == "__main__":
    unittest.main()
