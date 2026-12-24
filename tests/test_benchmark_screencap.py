"""Offline coverage for the capture benchmark. No device discovery or input."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tools import benchmark_screencap as bench, maafgo_capture as capture


class CaptureBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.adb = Path("emulator/adb.exe")
        self.address = "127.0.0.1:5555"
        self.discover = self.enterContext(patch.object(capture.Toolkit, "find_adb_devices"))

    def device(self, **changes):
        fields = dict(address=self.address, adb_path=self.adb, config={"extras": {"vendor": {}}},
                      screencap_methods=capture.Capture.Default)
        return SimpleNamespace(**(fields | changes))

    def options(self, mode):
        return bench.capture_options(self.adb, self.address, mode)

    def test_control_and_netcat_skip_discovery(self):
        self.assertEqual(self.options("default"), {})
        self.assertEqual(self.options("netcat"), {"screencap_methods": capture.Capture.RawByNetcat})
        self.discover.assert_not_called()

    def test_only_matching_instance_supplies_configuration(self):
        chosen = self.device()
        self.discover.return_value = [self.device(address="127.0.0.1:5556"),
                                      self.device(adb_path=Path("other/adb.exe")), chosen]
        self.assertIs(self.options("auto")["config"], chosen.config)
        self.assertEqual(self.options("extras")["screencap_methods"], capture.Capture.EmulatorExtras)
        self.assertEqual(self.options("auto")["screencap_methods"], capture.Capture.Default)

    def test_unsupported_or_ambiguous_never_claims_enhanced_result(self):
        for devices in ([], [self.device(config={})], [self.device(), self.device()],
                        [self.device(screencap_methods=capture.Capture.RawWithGzip)]):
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

    def test_runner_configures_only_capture_and_checks_first_frame(self):
        self.discover.return_value = [self.device()]
        with patch.object(capture, "AdbController") as factory:
            controller = factory.return_value
            job = controller.post_screencap.return_value.wait.return_value
            job.get.return_value.shape = (720, 1280, 3)
            self.assertIs(capture.connect_for_play(str(self.adb), self.address), controller)
            factory.assert_called_once_with(str(self.adb), self.address,
                                            screencap_methods=capture.Capture.Default,
                                            config=self.discover.return_value[0].config)
            controller.set_screenshot_target_short_side.assert_called_once_with(720)
            controller.post_screencap.assert_called_once_with()

    def test_bad_enhanced_frame_reconnects_once_with_original_settings(self):
        self.discover.return_value = [self.device()]
        bad, good = Mock(), Mock()
        bad.post_screencap.return_value.wait.return_value.succeeded = False
        good.post_screencap.return_value.wait.return_value.get.return_value.shape = (720, 1280, 3)
        with patch.object(capture, "AdbController", side_effect=[bad, good]) as factory:
            self.assertIs(capture.connect_for_play(self.adb, self.address), good)
            self.assertEqual(factory.call_count, 2)
            factory.assert_called_with(str(self.adb), self.address)

    def test_discovery_failure_and_default_failure_do_not_loop(self):
        self.discover.side_effect = OSError()
        with patch.object(capture, "AdbController") as factory:
            factory.return_value.post_connection.return_value.wait.return_value.succeeded = False
            with self.assertRaises(RuntimeError):
                capture.connect_for_play(self.adb, self.address)
            factory.assert_called_once_with(str(self.adb), self.address)
