"""Battle dialog checks. Panel edges alone can only block an action."""
import time

import numpy as np


def confirmation_panel(image):
    """Detect the four edges of the 720p confirmation panel. This can only veto input."""
    if hasattr(image, "to_numpy"):
        image = image.to_numpy()
    if not isinstance(image, np.ndarray) or image.shape != (720, 1280, 3) or image.dtype != np.uint8:
        return False

    def edge(strip):
        contrast = np.abs(np.diff(strip.astype(np.int16), axis=0))
        strength = (contrast >= 15).mean(axis=1)
        return int(strength.argmax()) if strength.max() >= .70 else None

    # The two vertical borders move together, as do the top and bottom rims.
    left = edge(image[124:600:5, 158:193, 1].T)
    if left is None:
        return False
    right = edge(image[124:600:5, 1088:1122, 1].T)
    if right is None or abs(right - left) > 4:
        return False
    top = edge(image[65:98, 230:1050:5, 1])
    bottom = edge(image[622:655, 230:1050:5, 1])
    return top is not None and bottom is not None and abs(bottom - top) < 5


class BattleDialogs:
    """Track short-lived prompts within one wait, without resetting its deadline."""

    def __init__(self):
        self.attempts = 0
        self.clear_frames = 0
        self.blocked_frames = 0
        self.story_confirmed = False

    def allow_retry(self, deadline):
        if self.attempts and self.clear_frames < 2:
            return "download_retry_stalled"
        if self.attempts >= 3:
            return "download_retry_exhausted"
        if time.monotonic() + 2 > deadline:
            return "download_retry_timeout"
        self.attempts += 1
        self.clear_frames = self.blocked_frames = 0
        return None

    def check_panel(self, ctx, image, deadline, panel, handle_story, *, clear_scene):
        if ctx.tasker.stopping:
            return "stopped"
        if panel:
            self.clear_frames = 0
            if handle_story and not self.story_confirmed:
                get_node = getattr(ctx, "get_node_data", None)
                skip = get_node("跳过剧情-点击跳过") if get_node else None
                confirm = get_node("跳过剧情-确认跳过") if get_node else None
                if (isinstance(skip, dict) and skip.get("enabled", True)
                        and isinstance(confirm, dict) and confirm.get("enabled", True)):
                    node = "战斗-复核已打开的剧情跳过"
                    story = ctx.run_recognition(node, image)
                    if story and story.hit:
                        if ctx.tasker.stopping or time.monotonic() + 2 > deadline:
                            return "story_confirmation_interrupted"
                        detail = ctx.run_task(node)
                        if not detail or not detail.status.succeeded or ctx.tasker.stopping:
                            return "story_confirmation_failed"
                        self.story_confirmed = True
                        self.blocked_frames = 0
                        return "story"
            self.blocked_frames += 1
            if self.blocked_frames >= 2:
                return "unconfirmed_battle_dialog"
            time.sleep(min(.25, max(0., deadline - time.monotonic())))
            return "wait"
        self.blocked_frames = 0
        # 连续漏识别按钮和面板不等于已恢复。只接受明确识别到的战斗场景。
        self.clear_frames = self.clear_frames + 1 if clear_scene else 0
        if self.clear_frames >= 2:
            self.story_confirmed = False
        return None
