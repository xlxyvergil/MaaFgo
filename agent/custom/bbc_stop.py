import os
import sys

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context

# 确保 custom 目录在 sys.path 中
_custom_dir = os.path.dirname(os.path.abspath(__file__))
if _custom_dir not in sys.path:
    sys.path.insert(0, _custom_dir)

from bbc_connection_manager import stop_owned_bbc
import mfaalog


def close_bbc_processes(*, scan_cmdline: bool) -> bool:
    """保留现有调用参数，但无论显式停止还是任务清理都只操作本实例。"""
    try:
        return stop_owned_bbc()
    except Exception as exc:
        mfaalog.error(f"[StopBbc] 停止本实例 BBC 失败: {exc}")
        return False


@AgentServer.custom_action("stop_bbc")
class StopBbc(CustomAction):
    """关闭本实例启动的 BBC 进程。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        return CustomAction.RunResult(success=close_bbc_processes(scan_cmdline=True))
