import os
import sys

import psutil
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context

# 确保 custom 目录在 sys.path 中
_custom_dir = os.path.dirname(os.path.abspath(__file__))
if _custom_dir not in sys.path:
    sys.path.insert(0, _custom_dir)

from bbc_process_utils import is_bbc_process
import mfaalog


def close_bbc_processes(*, scan_cmdline: bool) -> bool:
    try:
        mfaalog.info("[StopBbc] 正在终止 BBC 进程...")
        killed_count = 0
        attributes = ["name", "cmdline"] if scan_cmdline else ["name"]
        for proc in psutil.process_iter(attributes):
            try:
                if is_bbc_process(proc.info.get("name"), proc.info.get("cmdline")):
                    # 有弹窗时也必须能关闭。
                    proc.kill()
                    killed_count += 1
                    mfaalog.info(f"[StopBbc] 已强制结束 BBC 进程 PID: {proc.pid}")
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        if killed_count:
            mfaalog.info(f"[StopBbc] 已终止 {killed_count} 个 BBC 进程")
        else:
            mfaalog.info("[StopBbc] 未找到运行中的 BBC 进程")
        return True
    except Exception as e:
        mfaalog.error(f"[StopBbc] 终止进程时出错: {e}")
        return False


@AgentServer.custom_action("stop_bbc")
class StopBbc(CustomAction):
    """强制关闭 BBC 进程。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        return CustomAction.RunResult(success=close_bbc_processes(scan_cmdline=True))
