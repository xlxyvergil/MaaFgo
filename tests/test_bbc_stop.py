"""只模拟本实例句柄，不启动或关闭真实进程。"""

import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent" / "custom"))
import bbc_stop
import bbc_connection_manager as bbc


class BbcStopTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bbc_stop.mfaalog, "info"))

        self.scan = self.enterContext(patch.object(bbc.psutil, "process_iter"))
        self.enterContext(patch.object(bbc, "_manager_instance", None))
        self.enterContext(patch.object(bbc.subprocess, "run"))
        self.enterContext(patch.object(bbc.subprocess, "Popen"))
        self.enterContext(patch.object(bbc.time, "sleep"))
        self.sock = self.enterContext(patch.object(bbc.socket, "socket")).return_value
        self.enterContext(patch.object(bbc.threading, "Thread"))
        self.addCleanup(self.scan.assert_not_called)

    def test_unowned_same_name_is_untouched_on_explicit_stop_or_cancellation(self):
        other = SimpleNamespace(pid=41, info={"name": "BBchannel.exe"}, kill=Mock())
        self.scan.return_value = [other]
        self.assertTrue(bbc_stop.close_bbc_processes(scan_cmdline=False))
        self.assertTrue(bbc_stop.StopBbc().run(None, None).success)
        other.kill.assert_not_called()
        self.sock.bind.assert_not_called()

    def test_stop_uses_exact_child_handle_and_releases_listener(self):
        manager = bbc.get_manager()
        child = manager._state["bbc_process"] = Mock(pid=41)
        child.poll.return_value = None
        stale = Mock(pid=41)
        self.assertFalse(manager._kill_bbc_process(stale))
        stale.terminate.assert_not_called()
        self.assertTrue(bbc_stop.StopBbc().run(None, None).success)
        self.assertTrue(bbc_stop.close_bbc_processes(scan_cmdline=False))
        child.terminate.assert_called_once_with()
        self.sock.close.assert_called_once_with()
        self.assertIsNone(bbc._manager_instance)

    def test_busy_callback_port_never_evicts_listener_and_can_retry(self):
        self.sock.bind.side_effect = [OSError("busy"), None]
        with self.assertRaisesRegex(RuntimeError, str(bbc.BBC_CALLBACK_PORT)):
            bbc.get_manager()
        self.sock.close.assert_called_once()
        self.assertIsNone(bbc._manager_instance)
        bbc.subprocess.run.assert_not_called()
        bbc.subprocess.Popen.assert_not_called()
        self.assertTrue(bbc.get_manager().get_state()["callback_listening"])

    def test_busy_command_port_stops_before_launch(self):
        manager = bbc.get_manager()
        self.sock.__enter__.return_value.bind.side_effect = OSError("busy")
        with patch.object(manager, "_launch_bbc") as launch:
            self.assertFalse(manager.restart_bbc_and_connect("auto", {}))
        launch.assert_not_called()
        self.sock.connect.assert_not_called()

    def test_connection_requires_our_live_child_installation_and_exact_tcp_pair(self):
        manager = bbc.get_manager()
        self.assertFalse(manager.connect_tcp())
        self.sock.connect.assert_not_called()
        child = manager._state["bbc_process"] = Mock(pid=42)
        child.poll.return_value = None
        server = self.sock.getpeername.return_value = (bbc.BBC_TCP_HOST, bbc.BBC_TCP_PORT)
        peer = self.sock.getsockname.return_value = ("127.0.0.1", 49152)
        conn = SimpleNamespace(status=bbc.psutil.CONN_ESTABLISHED, laddr=server, raddr=peer)
        with patch.object(bbc.psutil, "Process") as process, patch.object(bbc.os.path, "samefile") as same:
            owner = process.return_value
            owner.net_connections.return_value = [conn]
            same.return_value = False
            self.assertFalse(manager.connect_tcp())
            same.return_value = True
            owner.net_connections.return_value = [SimpleNamespace(status=conn.status, laddr=server, raddr=None)]
            self.assertFalse(manager.connect_tcp())
            owner.net_connections.return_value = [SimpleNamespace(status=conn.status, laddr=server,
                                                                   raddr=("127.0.0.1", 49153))]
            self.assertFalse(manager.connect_tcp())
            owner.net_connections.side_effect = bbc.psutil.AccessDenied(42)
            self.assertFalse(manager.connect_tcp())
            owner.net_connections.side_effect = None
            owner.net_connections.return_value = [conn]
            child.poll.side_effect = [None, None, 0]
            self.assertFalse(manager.connect_tcp())
            child.poll.side_effect = None
            self.sock.sendall.assert_not_called()
            self.sock.send.assert_not_called()
            self.assertTrue(manager.connect_tcp())
            process.assert_called_with(42)

    def test_overlapping_restart_and_restart_after_shutdown_do_not_launch(self):
        manager = bbc.get_manager()
        with manager._lifecycle_lock:
            self.assertFalse(manager.restart_bbc_and_connect("auto", {}, 1))
        self.assertTrue(manager.shutdown())
        self.assertFalse(manager.restart_bbc_and_connect("auto", {}, 1))
        bbc.subprocess.Popen.assert_not_called()

    def test_cancel_during_start_cleans_up_child_before_connecting(self):
        manager = bbc.get_manager()
        child = Mock()
        child.poll.return_value = None
        stopped = bbc.threading.Event()

        def launch():
            manager._state["bbc_process"] = child
            return child

        with patch.object(manager, "_launch_bbc", side_effect=launch), \
             patch.object(manager, "_wait_for_bbc_ready", side_effect=lambda **_: stopped.set() or True):
            self.assertFalse(manager.restart_bbc_and_connect("auto", {}, 1, stopped.is_set))
        child.terminate.assert_called_once_with()
        self.sock.connect.assert_not_called()

    def test_failed_shutdown_releases_listener_and_keeps_handle_for_retry(self):
        manager = bbc.get_manager()
        child = manager._state["bbc_process"] = Mock()
        child.poll.return_value = None
        child.terminate.side_effect = PermissionError()
        self.assertFalse(bbc.stop_owned_bbc())
        self.sock.close.assert_called_once_with()
        self.assertIs(manager.find_bbc_process(), child)
        child.poll.return_value = 0
        self.assertTrue(bbc.stop_owned_bbc())

    def test_explicit_emulator_must_match_after_connect(self):
        manager = bbc.get_manager()
        args = {"index": 1, "path": "emu", "app_index": 0, "pkg": "game"}
        actual = {"emulator_index": 1, "mumu_path": "emu", "app_index": 0, "pkg": "game"}
        for params, ok in ((actual, True), ({**actual, "emulator_index": 0}, False),
                           ({**actual, "app_index": 1}, False), ({}, False)):
            status = {"connected": True, "device_info": {"emulator_params": params}}
            with patch.object(manager, "send_command", side_effect=[{"success": True}, status]):
                self.assertEqual(manager.connect_emulator("connect_mumu", args), ok)
        self.assertFalse(manager.check_emulator_params_match("connect_ld", {"path": "emu"}, {"ld_path": "emu"}))
        self.assertFalse(manager.check_emulator_params_match("connect_ld", {"path": ""},
                                                             {"ld_path": "", "emulator_index": 0}))
        self.assertFalse(manager.check_emulator_params_match("connect_adb", {"ip": "A"}, {"ip": "B"}))


class LoopbackTests(unittest.TestCase):
    def test_second_listener_cannot_take_an_active_loopback_port(self):
        with socket.socket() as first, socket.socket() as second:
            bbc.BbcConnectionManager._bind_local(first, 0)
            first.listen()
            with self.assertRaises(OSError):
                bbc.BbcConnectionManager._bind_local(second, first.getsockname()[1])
