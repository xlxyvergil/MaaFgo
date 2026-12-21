import sys
import os

# ================= 1. 环境初始化 =================
AGENT_ROOT = os.path.dirname(os.path.abspath(__file__))

# 添加自定义业务逻辑路径 (custom 目录)
CUSTOM_PATH = os.path.join(AGENT_ROOT, 'custom')
if os.path.exists(CUSTOM_PATH) and CUSTOM_PATH not in sys.path:
    sys.path.insert(0, CUSTOM_PATH)

# ================= 2. 导入核心模块 =================
from maa.agent.agent_server import AgentServer
from maa.tasker import Tasker

# 导入自定义 Action (从 custom 目录)
import mfaalog
mfaalog.debug(f"[Agent Init] Root: {AGENT_ROOT}")
mfaalog.debug(f"[Agent Init] Custom loaded: {os.path.exists(CUSTOM_PATH)}")
# MaaFwApp 的 Python 运行时不安装 Windows BBC / psutil 依赖。
IS_ANDROID = sys.platform == "android" or os.environ.get("MAAFGO_PLATFORM") == "android"
if not IS_ANDROID:
    import bbc_action
    import bbc_start
    import bbc_stop
    import chaldea_import_action
    import bbc_to_chaldea_action
    import battle_editor_action
import box_action
import expball_action
import ticket_summon_action
import formation_action
import teapot_action
import bond_completion_action
import bond_rotation_action
import current_bond_completion_action
import inventory_scan_action
import servant_up_action
import general_navigation_action
import ocr_logger
import support_action
import auto_battle_action
import auto_battle_repeat_action
import apple_refill_action
import event_entry_action
import finale_recognition
import bond_stop_action
import main_story_recognition
import main_story_action
import main_interlude_action
import interlude_recognition
import interlude_action
import strengthening_recognition
import strengthening_action
import free_quest_recognition
import free_quest_action
import ordeal_call_action


def main():
    # 设置工作目录为项目根目录
    project_root_dir = os.path.dirname(AGENT_ROOT)
    if os.getcwd() != project_root_dir:
        os.chdir(project_root_dir)
        mfaalog.debug(f"[Agent] Working directory changed to: {project_root_dir}")

    # AgentServer 只需设置日志目录。
    Tasker.set_log_dir("debug")

    if len(sys.argv) < 2:
        mfaalog.error("Agent 启动缺少连接参数，无法连接客户端。请从 MaaFGO 客户端启动任务，不要直接运行 agent/main.py。")
        sys.exit(1)

    socket_id = sys.argv[-1]
    mfaalog.debug(f"[Agent] Starting Agent Server with socket_id: {socket_id}")

    AgentServer.start_up(socket_id)
    AgentServer.join()
    AgentServer.shut_down()


if __name__ == "__main__":
    main()
