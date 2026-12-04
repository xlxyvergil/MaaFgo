"""Cover process matching without touching real processes."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent" / "custom"))
import bbc_stop


class BbcStopTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bbc_stop.mfaalog, "info"))

    def test_kills_only_matching_executable_names(self):
        gone = SimpleNamespace(
            pid=41, info={"name": "BBchannel.exe"},
            kill=Mock(side_effect=bbc_stop.psutil.NoSuchProcess(41)),
        )
        bbc = SimpleNamespace(pid=42, info={"name": "BBchannel64_DEBUG.EXE"}, kill=Mock())
        unrelated = SimpleNamespace(pid=43, info={"name": "BBchannel-helper.exe"}, kill=Mock())
        unavailable = SimpleNamespace(pid=44, info={"name": None}, kill=Mock())
        with patch.object(
            bbc_stop.psutil, "process_iter", return_value=[gone, bbc, unrelated, unavailable]
        ) as scan:
            self.assertTrue(bbc_stop.close_bbc_processes(scan_cmdline=False))
            scan.assert_called_once_with(["name"])

        gone.kill.assert_called_once_with()
        bbc.kill.assert_called_once_with()
        unrelated.kill.assert_not_called()
        unavailable.kill.assert_not_called()

    def test_explicit_stop_can_match_executable_by_command_line(self):
        bbc = SimpleNamespace(
            pid=45, info={"name": None, "cmdline": ["C:/BBC/BBchannel.exe"]}, kill=Mock(),
        )
        with patch.object(bbc_stop.psutil, "process_iter", return_value=[bbc]) as scan:
            self.assertTrue(bbc_stop.StopBbc().run(None, None).success)
            scan.assert_called_once_with(["name", "cmdline"])
        bbc.kill.assert_called_once()
