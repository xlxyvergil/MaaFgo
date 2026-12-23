"""Offline coverage for the capture benchmark. No device discovery or input."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import benchmark_screencap as bench


class CaptureBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.adb = Path("emulator/adb.exe")
        self.address = "127.0.0.1:5555"
        self.discover = self.enterContext(patch.object(bench.Toolkit, "find_adb_devices"))

    def device(self, **changes):
        fields = dict(address=self.address, adb_path=self.adb, config={"extras": {"vendor": {}}},
                      screencap_methods=bench.Capture.Default)
        return SimpleNamespace(**(fields | changes))

    def options(self, mode):
        return bench.capture_options(self.adb, self.address, mode)

    def test_control_and_netcat_skip_discovery(self):
        self.assertEqual(self.options("default"), {})
        self.assertEqual(self.options("netcat"), {"screencap_methods": bench.Capture.RawByNetcat})
        self.discover.assert_not_called()

    def test_only_matching_instance_supplies_configuration(self):
        chosen = self.device()
        self.discover.return_value = [self.device(address="127.0.0.1:5556"),
                                      self.device(adb_path=Path("other/adb.exe")), chosen]
        self.assertIs(self.options("auto")["config"], chosen.config)
        self.assertEqual(self.options("extras")["screencap_methods"], bench.Capture.EmulatorExtras)
        self.assertEqual(self.options("auto")["screencap_methods"], bench.Capture.Default)

    def test_unsupported_or_ambiguous_never_claims_enhanced_result(self):
        for devices in ([], [self.device(config={})], [self.device(), self.device()],
                        [self.device(screencap_methods=bench.Capture.RawWithGzip)]):
            with self.subTest(devices=devices):
                self.discover.return_value = devices
                self.assertEqual(self.options("auto"), {})
                with self.assertRaises(RuntimeError):
                    self.options("extras")

    def test_wrong_orientation_and_failed_capture_abort(self):
        job = Mock()
        controller = Mock()
        controller.post_screencap.return_value.wait.return_value = job
        job.get.return_value.shape = (1280, 720, 3)
        for succeeded in (False, True):
            job.succeeded = succeeded
            with self.assertRaises(RuntimeError):
                bench.read_frame(controller)

    def test_warmup_excluded_and_times_in_ms(self):
        controller = Mock()
        controller.post_screencap.return_value.wait.return_value.get.return_value.shape = (720, 1280, 3)
        with patch.object(bench.time, "perf_counter", side_effect=[0, .5, 1, 1.125, 2, 2.25]):
            self.assertEqual(bench.measure(controller, 3), (250, 500, 500))
        self.assertEqual(controller.post_screencap.call_count, 4)
