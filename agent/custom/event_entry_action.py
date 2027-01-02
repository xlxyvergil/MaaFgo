import cv2
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog
from fresh_frame import CaptureError, capture_frame


FIRST_ROW_Y = 379
ROW_SPACING = 170
LAST_VISIBLE_Y = 575
CLICK_NODE = "通用活动-点击入口"


def _row_displacement(before, after, row_y):
    """用滑动前可见入口的图案量出实际位移，消除手势误差。"""
    half_height = 14
    max_displacement = 245
    top = row_y - half_height
    bottom = row_y + half_height
    template = before[top:bottom, 780:1010]
    search = after[top - max_displacement:bottom, 780:1010]
    scores = cv2.matchTemplate(search, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, (_, offset) = cv2.minMaxLoc(scores)
    return max_displacement - offset if score >= 0.90 else None


@AgentServer.custom_action("select_event_entry")
class EventEntryAction(CustomAction):
    def run(self, context, argv):
        controller = context.tasker.controller

        def run_task(name, pipeline_override=None):
            if context.tasker.stopping:
                return False
            result = context.run_task(name, pipeline_override)
            return bool(result and result.status.succeeded)

        def main_frame():
            if context.tasker.stopping:
                return None
            try:
                image = capture_frame(context, controller)
            except CaptureError:
                return None
            if image is None or image.shape[0] != 720 or image.shape[1] < 1010:
                return None
            result = context.run_recognition("幕间-主界面确认", image)
            return image if result and result.hit else None

        config = context.get_node_data("通用活动-入口配置") or {}
        index = config.get("attach", {}).get("entry_index", 1)
        if type(index) is not int or index < 1:
            mfaalog.warning(f"「活动处于主界面第几个」需要填写正整数，当前值为 {index}。")
            return CustomAction.RunResult(success=False)

        if main_frame() is None or not run_task("通用活动-入口列表归位"):
            return CustomAction.RunResult(success=False)
        image = main_frame()
        target_y = FIRST_ROW_Y + (index - 1) * ROW_SPACING
        while image is not None and target_y > LAST_VISIBLE_Y:
            # 取仍在屏内的最后一行，滑动前后均完整显示其中心图案。
            anchor_y = LAST_VISIBLE_Y - (LAST_VISIBLE_Y - target_y) % ROW_SPACING
            if not run_task("通用活动-入口列表下滑"):
                return CustomAction.RunResult(success=False)
            next_image = main_frame()
            if next_image is None:
                return CustomAction.RunResult(success=False)
            displacement = _row_displacement(image, next_image, anchor_y)
            if displacement is None or displacement < 20:
                mfaalog.warning(f"查找主界面第 {index} 个入口时，列表已无法继续确认下移。")
                return CustomAction.RunResult(success=False)
            target_y -= displacement
            image = next_image

        if image is None:
            return CustomAction.RunResult(success=False)
        mfaalog.info(f"点击主界面第 {index} 个入口，坐标 (924, {target_y})。")
        clicked = run_task(CLICK_NODE, {
            CLICK_NODE: {"action": {"param": {"target": [924, target_y, 1, 1]}}}
        })
        return CustomAction.RunResult(success=clicked)
