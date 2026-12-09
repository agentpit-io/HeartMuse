from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from helpers import config
from heartmuse.core.logger import EventLogger
from heartmuse.core.recovery import RecoveryManager


class FakeHand:
    def __init__(self, recover_after=1):
        self.healthy = False
        self.recover_after = recover_after
        self.replaced = []

    def data_healthy(self):
        return self.healthy

    def replace_backend(self, backend):
        self.replaced.append(backend)
        if len(self.replaced) >= self.recover_after:
            self.healthy = True


class FakeDialog:
    def __init__(self):
        self.faults = []
        self.recovered = 0

    def fault(self, reason):
        self.faults.append(reason)

    def recover_from_fault(self, reason=""):
        self.recovered += 1
        return True


def make_manager(hand, dialog, logger, power_cmd="", recoverable_timeout=0.3):
    cfg = config()
    cfg.system["recovery"] = {
        "enabled": True,
        "auto_recover": True,
        "can_reset_cmd": "true",
        "usb_reset": False,
        "power_cycle_cmd": power_cmd,
        "boot_wait_s": 0,
        "verify_timeout_s": recoverable_timeout,
        "cooldown_s": 0,
    }
    return RecoveryManager(
        cfg, hand, dialog, logger,
        backend_factory=lambda _cfg: object(),
    )


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logger = EventLogger(Path(self.tmp.name) / "events.jsonl", echo_console=False)

    def tearDown(self):
        self.tmp.cleanup()

    def wait(self, predicate, timeout=3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def test_backend_restart_recovers(self):
        hand = FakeHand(recover_after=1)
        dialog = FakeDialog()
        manager = make_manager(hand, dialog, self.logger)
        manager.on_unhealthy("all -1")

        self.assertEqual(dialog.faults, ["all -1"])  # 先冻结
        self.assertTrue(self.wait(lambda: dialog.recovered == 1))
        self.assertEqual(len(hand.replaced), 1)

    def test_failure_keeps_fault(self):
        hand = FakeHand(recover_after=99)
        dialog = FakeDialog()
        manager = make_manager(hand, dialog, self.logger)
        manager.on_unhealthy("all -1")

        self.assertTrue(self.wait(lambda: len(dialog.faults) >= 2))
        self.assertEqual(dialog.recovered, 0)
        self.assertIn("自动恢复失败", dialog.faults[-1])

    def test_power_cycle_is_used_when_configured(self):
        # 第一次重开后端仍不健康，必须靠断电重启（第二次重开）才恢复
        hand = FakeHand(recover_after=2)
        dialog = FakeDialog()
        marker = Path(self.tmp.name) / "powered"
        manager = make_manager(hand, dialog, self.logger, power_cmd=f"touch {marker}")
        manager.on_unhealthy("all -1")

        self.assertTrue(self.wait(lambda: dialog.recovered == 1))
        self.assertTrue(marker.exists())
        self.assertEqual(len(hand.replaced), 2)


if __name__ == "__main__":
    unittest.main()
