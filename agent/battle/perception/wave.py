"""额外回合专用的战斗轮次识别。"""

import re
import unicodedata


_NODE = "战斗_当前轮次"
# 先用 Pipeline 默认区域，再收紧左右留白、扩大上下留白，均只覆盖首行数字。
_ROIS = (None, [880, 12, 55, 26], [875, 8, 66, 32])


def read_battle_wave(context, image, previous: tuple[int, int] | None = None) -> tuple[int, int] | None:
    """同帧优先采用完整场次，所有区域都没读到时才修正斜杠。"""
    if image is None:
        return None
    fallback = None
    for roi in _ROIS:
        if context.tasker.stopping:
            return None
        if roi is None:
            result = context.run_recognition(_NODE, image)
        else:
            result = context.run_recognition(_NODE, image, {_NODE: {"recognition": {"param": {"roi": roi}}}})
        if not result or not result.hit or not result.best_result:
            continue
        text = unicodedata.normalize("NFKC", result.best_result.text or "").strip()
        fraction = re.fullmatch(r"([1-9][0-9]?)\s*/\s*([1-9][0-9]?)", text)
        match = fraction or re.fullmatch(r"([1-9])1([1-9])", text)
        if not match:
            continue
        current, total = map(int, match.groups())
        if current > total or (previous and (total != previous[1] or current < previous[0])):
            continue
        if fraction:
            return current, total
        fallback = current, total
    return fallback
