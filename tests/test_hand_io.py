from __future__ import annotations

import time
import unittest

from helpers import ROOT  # noqa: F401  确保 heartmuse 在 sys.path
from heartmuse.core.hand_io import HandIO, MockBackend, matrix_is_invalid


def matrix(value):
    return [[[value] * 6 for _ in range(12)] for _ in range(5)]


class MatrixValidityTest(unittest.TestCase):
    def test_all_minus_one_is_invalid(self):
        self.assertTrue(matrix_is_invalid(matrix(-1)))

    def test_idle_zeros_are_valid(self):
        self.assertFalse(matrix_is_invalid(matrix(0)))

    def test_pressed_values_are_valid(self):
        m = matrix(0)
        m[1][5][2] = 200
        self.assertFalse(matrix_is_invalid(m))


class RxFreshnessTest(unittest.TestCase):
    """手断电时矩阵是 SDK 缓存，旧值照样可读；只有 RX 计数能揭穿它。"""

    def _io(self, backend, rx_timeout_ms=500) -> HandIO:
        io = HandIO(backend, target_hz=50.0, data_timeout_ms=2000,
                    rx_timeout_ms=rx_timeout_ms)
        io.start()
        self.addCleanup(io.stop)
        return io

    def test_mock_backend_without_rx_channel_stays_healthy(self):
        io = self._io(MockBackend())
        time.sleep(0.2)
        self.assertTrue(io.health_detail()["healthy"])

    def test_frozen_rx_counter_is_unhealthy_despite_valid_matrix(self):
        class Frozen(MockBackend):
            def rx_packets(self):
                return 61

        io = self._io(Frozen())
        time.sleep(0.3)
        detail = io.health_detail()
        self.assertFalse(detail["rx_ok"])
        self.assertFalse(detail["healthy"])
        self.assertIn("can_rx_stale", detail["error"])

    def test_growing_rx_counter_is_healthy_then_goes_stale(self):
        class Growing(MockBackend):
            def __init__(self):
                super().__init__()
                self.count = 100
                self.frozen = False

            def rx_packets(self):
                if not self.frozen:
                    self.count += 1
                return self.count

        backend = Growing()
        io = self._io(backend)
        time.sleep(0.3)
        self.assertTrue(io.health_detail()["healthy"])
        backend.frozen = True
        time.sleep(0.8)
        self.assertFalse(io.health_detail()["rx_ok"])


if __name__ == "__main__":
    unittest.main()
