"""终章从者仓满处理。只在确认关闭仓满弹窗后进入，不重启顶层战斗任务。"""

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog


CLOSE = "终章-关闭从者仓满"
STOP = "终章-从者仓满停止"
HANDOFF = "终章-仓满交接"
RECOVER = "终章-仓满整理"
SUPPORT = "终章-助战确认"

# 子任务共享命中计数。每次整理只归还导航、筛选和选关预算，不重置苹果或周回入口。
_HOME = ("主界面判断-返回", "有弹窗返回", "初始化界面", "判断是否要初始化", "回主界面-检查从者强化")
_NAVIGATION = (
    "地图导航-执行回主界面", "地图导航-归位主界面副本条", "地图导航-主线查找入口",
    "巡-缩小地图后重试", "终章-补点地点", "终章-换行",
    "终章-说明前进", "终章-牵绊说明关闭", "终章-玛修说明关闭",
)


def mode(context):
    node = context.get_node_data(RECOVER) or {}
    return node.get("attach", {}).get("mode", "off") if node.get("enabled") else "off"


def interrupt_override():
    # 在单场内或整理后复查时只交接结果。不能从这里递归调用整理，也不能让
    # JumpBack 把仓满当作已选好助战，直接进入战斗。
    return {CLOSE: {"next": [HANDOFF]}}


def _reset(context, *names):
    for name in names:
        if context.get_hit_count(name) and not context.clear_hit_count(name):
            raise RuntimeError(f"无法重置「{name}」的使用次数")


def _run(context, entry, end, override=None):
    if context.tasker.stopping:
        return False
    _reset(context, end)
    detail = context.run_task(entry, pipeline_override=override or {})
    return bool(not context.tasker.stopping and detail and detail.status.succeeded
                and context.get_hit_count(end))


def _clean(context, step):
    if step == "enhance":
        entry, end = "执行强化从者", "强化从者完成"
        attach = context.get_node_data(entry)["attach"]
        if not attach.get("servant_id"):
            raise ValueError("未选择要强化的从者。请在「终章」的「从者背包满时」下选择从者，再重试。")
        level = str(attach.get("target_level", "")).strip()
        if not level.isdecimal() or not 1 <= int(level) <= 120:
            raise ValueError("无法确定强化到多少级。请在「终章」的「目标等级」中填写 1 到 120 的整数后重试。")
        _reset(context, "强化从者-删除活动筛选点击", "强化从者-已在强化从者-点击缩放按钮")
        # 单独强化任务允许跳过失败项；仓满时不能把跳过当作强化完成。
        params = {"tidy_giftbox": False, "use_current_servant": False}
        label = "强化从者"
    else:
        entry, end = "执行整理礼物盒", "整理礼物盒完成"
        attach = context.get_node_data(entry)["attach"]
        if not any(attach.get(f"sell{star}") is True for star in (3, 4, 5)):
            raise ValueError("未选择要贩卖的狗粮。请在「终章」的「从者背包满时」下开启至少一个贩卖星级。")
        # 整理礼物盒默认一键领取。只复用灵基变还，不领取新卡、不抽奖。
        params = {"lottery": False, "single_batch": True}
        params.update({f"{key}{star}": False for key in ("one_key", "keep") for star in (3, 4, 5)})
        label = "贩卖狗粮"
    _reset(context, *_HOME)
    if not _run(context, "回主界面", "无弹窗"):
        raise RuntimeError("仓满后未能回到主界面，无法整理。请关闭遮挡的弹窗，回到主界面后重试。")
    mfaalog.progress(f"从者背包已满，正在{label}。")
    if not _run(context, entry, end, {entry: {"attach": params, "on_error": []}}):
        raise RuntimeError(f"未能完成「{label}」，已停止周回。请按上方提示处理后重试。")


def recover(context):
    """每个已选操作至多一次。以重新到达原关卡助战页确认腾出了空间。"""
    try:
        steps = {"enhance": ("enhance",), "sell": ("sell",),
                 "enhance_then_sell": ("enhance", "sell")}.get(mode(context))
        if not steps:
            raise ValueError("无法确定仓满后的操作。请重新选择「终章」中的「从者背包满时」。")
        ctx = context.clone()
        if not ctx.override_pipeline({
            "主界面判断-返回": {"max_hit": 12}, "有弹窗返回": {"max_hit": 6},
            "回主界面": {"on_error": []}, "回主界面-继续返回": {"on_error": []}, "其他异常": {"next": []},
        }):
            raise RuntimeError("未能准备仓满处理流程。请更新资源包后重试。")
        for step in steps:
            _clean(ctx, step)
            _reset(ctx, *_HOME, *_NAVIGATION, CLOSE, HANDOFF)
            mfaalog.progress("正在返回终章原地点，优先进入「上次执行」的副本，未找到时按配置选关。")
            restore = {**interrupt_override(), "终章-重进上次执行": {"enabled": True}}
            if _run(ctx, "地图导航", SUPPORT, restore):
                return True
            if not ctx.get_hit_count(HANDOFF):
                raise RuntimeError("整理后未能回到原关卡的助战选择。请检查体力、关卡开放状态和游戏提示后重试。")
        raise RuntimeError("整理后从者背包仍满，已停止周回。请检查强化目标等级或可贩卖的狗粮星级，腾出栏位后重试。")
    except Exception as exc:
        if not context.tasker.stopping:
            mfaalog.error(f"[终章] {exc}")
        return False


@AgentServer.custom_action("finale_inventory_recover")
class FinaleInventoryRecover(CustomAction):
    def run(self, context, argv):
        return CustomAction.RunResult(success=recover(context))
