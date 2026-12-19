"""在编队编辑页核对已确认身份的自有从者。号位从 1 开始。"""
from __future__ import annotations

import re

from maa.pipeline import JOCR

import mfaalog


_EDIT = "羁绊换人-等待编队编辑"
_OPEN = "羁绊补齐-打开从者详情"
_CLOSE = "羁绊补齐-关闭从者详情"
_LABEL = "羁绊换人-详情等级标签"
_WAIT = "羁绊换人-等待下一次读数"


def _step(context, name, error, override=None):
    if context.tasker.stopping:
        raise RuntimeError("任务已停止，已取消羁绊检查。")
    try:
        # 两个复用的羁绊补齐动作原本继承全局异常恢复。此处失败时不能再点击。
        detail = context.run_task(name, pipeline_override={name: {"on_error": [], **(override or {})}})
    except Exception as exc:
        raise RuntimeError(error) from exc
    if detail is None or not detail.status.succeeded:
        raise RuntimeError(error)


def _read_progress(context, image):
    """返回详情页标签是否可见和该帧的 (当前等级, 上限)。读不到数字不能推断已满。"""
    if image is None:
        return False, None
    marker = context.run_recognition(_LABEL, image)
    if not marker or not marker.hit:
        return False, None
    x, y, _, _ = marker.best_result.box
    # 国日服的普通与冠位详情共用相对位置。only_rec 一次读取完整的“等级/上限”。
    detail = context.run_recognition_direct(
        "OCR", JOCR(roi=(x + 60, y - 26, 124, 56), only_rec=True, threshold=0.90), image
    )
    if not detail or not detail.hit:
        return True, None
    raw = detail.best_result.text.strip()
    match = re.fullmatch(r"([0-9]|1[0-5])\s*[/／]\s*([1-9]|1[0-5])", raw)
    if match:
        level, limit = map(int, match.groups())
        if level <= limit:
            return True, (level, limit)
    mfaalog.warning(f"[满羁绊自动换人] 无法确认详情页的羁绊等级与上限，读数为 {raw!r}")
    return True, None


def _inspect_slot(context, controller, slot, roi):
    x, y, w, h = roi
    target = [round(x + w / 2), round(y + h / 2), 1, 1]
    open_error = f"未能确认{slot}号位的从者详情，无法检查羁绊。请确认该位置是自有从者，且长按头像能打开详情后重试。"
    read_error = f"未能确认{slot}号位的羁绊等级和上限，无法判断是否需要换人。请检查从者详情中的羁绊数字是否完整显示后重试。"
    _step(context, _OPEN, open_error, {"action": {"type": "LongPress", "param": {"target": target}}})
    previous = None
    for attempt in range(8):
        if attempt:
            _step(context, _WAIT, read_error)
        if context.tasker.stopping:
            raise RuntimeError("任务已停止，已取消羁绊检查。")
        try:
            # 要求两次独立截图的等级和上限都相同。切页途中不使用缓存帧兜底。
            image = controller.post_screencap().wait().get()
            visible, progress = _read_progress(context, image)
        except Exception as exc:
            raise RuntimeError(read_error) from exc
        if progress is not None and progress == previous:
            break
        previous = progress
    else:
        progress = None

    # 未识别到详情页时不能盲按返回，这可能会取消正在编辑的队伍。
    if not visible:
        raise RuntimeError(open_error)
    back_error = f"检查{slot}号位羁绊后，未能确认已回到编队编辑页。请检查游戏画面并返回队伍确认页后重试。"
    _step(context, _CLOSE, back_error)
    _step(context, _EDIT, back_error)
    if progress is None:
        raise RuntimeError(read_error)
    level, limit = progress
    mfaalog.info(f"[满羁绊自动换人] {slot}号位羁绊 {level}/{limit}")
    return level, level == limit


def inspect_bonds(context, slots: list[int], *, controller=None) -> dict[int, tuple[int, bool]]:
    """长按调用方已排除助战和空位的各槽，成功后仍留在编队编辑页。"""
    from formation_action import SLOT_ROIS

    if any(type(slot) is not int or not 1 <= slot <= len(SLOT_ROIS) for slot in slots):
        raise ValueError("无法定位需要检查羁绊的从者。请在编队编辑器中核对各号位和助战标记后重试。")
    if not slots:
        return {}
    if controller is None:
        controller = context.tasker.controller
    _step(context, _EDIT, "未能确认编队编辑页，无法长按从者检查羁绊。请确认点击“变更配置”能进入显示“决定”的编辑页后重试。")
    return {slot: _inspect_slot(context, controller, slot, SLOT_ROIS[slot - 1]) for slot in dict.fromkeys(slots)}
