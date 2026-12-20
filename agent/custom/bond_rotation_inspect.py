"""在队伍确认页或编队编辑页核对已确认身份的自有从者。号位从 1 开始。"""
from __future__ import annotations

import re

import numpy as np
from maa.pipeline import JOCR

import mfaalog
from resource_package import resolve_resource_package


_EDIT = "羁绊换人-等待编队编辑"
_CONFIRM = "羁绊换人-等待队伍确认"
_OPEN_CONFIRM = "羁绊换人-确认页打开详情"
_CLOSE_CONFIRM = "羁绊换人-详情返回确认页"
_FLAME = "羁绊换人-详情上限开放"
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
    """详情页是否有标签、同帧的（当前等级，上限）。"""
    anchor, pair = _detail_progress(context, image)
    return anchor is not None, pair


def _detail_progress(context, image):
    """返回标签左上角和同帧的 (当前等级, 上限)。两者均不可猜测。"""
    if image is None:
        return None, None
    marker = context.run_recognition(_LABEL, image)
    if not marker or not marker.hit:
        return None, None
    x, y, _, _ = marker.best_result.box
    # 国日服的普通与冠位详情共用相对位置。only_rec 一次读取完整的“等级/上限”。
    return (x, y), read_flame_pair(context, image, (x + 60, y - 26, 124, 56))


def read_flame_pair(context, image, roi) -> tuple[int, int] | None:
    """仅接受局部 OCR 读出的完整羁绊数值，禁止用空白或单个数字推断上限。"""
    if image is None:
        return None
    detail = context.run_recognition_direct(
        "OCR", JOCR(roi=tuple(roi), only_rec=True, threshold=0.90), image
    )
    if not detail or not detail.hit:
        return None
    raw = detail.best_result.text.strip()
    match = re.fullmatch(r"([0-9]|1[0-5])\s*[/／]\s*([1-9]|1[0-5])", raw)
    if match:
        level, limit = map(int, match.groups())
        if level <= limit:
            return level, limit
    mfaalog.warning(f"[羁绊检查] 无法确认羁绊等级与上限，读数为 {raw!r}")
    return None


def _flame_entry(context, image, anchor, *, cn):
    """只返回按钮内的安全落点。仅靠文字模板无法区分可用、禁用两种同形按钮。"""
    x, y = anchor
    left, top = x + 333, y + 115
    crop = image[top:top + 26, left:left + 100]
    if crop.shape[:2] != (26, 100):
        return None
    b, g, r = np.moveaxis(crop[:, :, :3], 2, 0)
    # 1280x720 实测可用入口的亮蓝色约占 13%、白字约占 17%，编辑页置灰时均为 0。
    if (np.mean((b > 170) & (g > 90) & (b.astype(int) - r > 60)) < 0.06
            or np.mean((r > 175) & (g > 175) & (b > 175)) < 0.06):
        return None
    if cn:
        # 国服尚无可用入口模板，限定在按钮内部，仅允许完整的上限开放文字。
        found = context.run_recognition_direct(
            "OCR", JOCR(roi=(left - 6, top, 112, 26), only_rec=True, threshold=0.90), image
        )
        if not found or not found.hit or re.sub(r"\s+", "", found.best_result.text) not in (
            "牵绊上限开放", "羁绊上限开放", "牵绊上限解放", "羁绊上限解放"
        ):
            return None
    else:
        found = context.run_recognition(_FLAME, image)
        if not found or not found.hit:
            return None
        bx, by, _, _ = found.best_result.box
        if abs(bx - left) > 6 or abs(by - top) > 6:
            return None
    return left + 33, top + 8, 32, 10


def _open(context, slot, *, confirm):
    from formation_action import SLOT_ROIS

    x, y, w, h = SLOT_ROIS[slot - 1]
    target = [round(x + w / 2), round(y + h / 2), 1, 1]
    error = f"未能打开{slot}号位的从者详情，无法检查羁绊。请确认该位置是自有从者，且长按头像能打开详情后重试。"
    _step(context, _OPEN_CONFIRM if confirm else _OPEN, error,
          {"action": {"type": "LongPress", "param": {"target": target}}})


def _close(context, slot, *, confirm):
    page = "队伍确认页" if confirm else "编队编辑页"
    error = f"检查{slot}号位羁绊后，未能确认已回到{page}。请检查游戏画面并返回队伍确认页后重试。"
    _step(context, _CLOSE_CONFIRM if confirm else _CLOSE, error)
    _step(context, _CONFIRM if confirm else _EDIT, error)


def _observe(context, controller, slot, *, confirm, opening_level=None):
    read_error = f"未能确认{slot}号位的羁绊等级和上限。请检查从者详情中的羁绊数字是否完整显示后重试。"
    cn = opening_level is not None and resolve_resource_package(context, caller="喂梦火") == "cn"
    previous = None
    for attempt in range(20 if confirm else 8):
        if attempt:
            _step(context, _WAIT, read_error)
        if context.tasker.stopping:
            raise RuntimeError("任务已停止，已取消羁绊检查。")
        try:
            # 要求两次独立截图的等级和上限都相同。切页途中不使用缓存帧兜底。
            image = controller.post_screencap().wait().get()
            anchor, progress = _detail_progress(context, image)
            box = None
            if opening_level is not None and progress == (opening_level, opening_level):
                box = _flame_entry(context, image, anchor, cn=cn)
        except Exception as exc:
            raise RuntimeError(read_error) from exc
        if context.tasker.stopping:
            raise RuntimeError("任务已停止，已取消羁绊检查。")
        if progress is not None and (progress, box) == previous:
            return progress, box
        previous = progress, box

    # 未识别到详情页时不能盲按返回，这可能会取消正在编辑的队伍。
    if anchor is None:
        raise RuntimeError(f"未能确认{slot}号位的从者详情，无法检查羁绊。请核对当前画面和从者后重试。")
    if not confirm:
        _close(context, slot, confirm=False)
    raise RuntimeError(read_error)


def _validate_slots(slots):
    from formation_action import SLOT_ROIS

    if any(type(slot) is not int or not 1 <= slot <= len(SLOT_ROIS) for slot in slots):
        raise ValueError("无法定位需要检查羁绊的从者。请在编队编辑器中核对各号位和助战标记后重试。")


def inspect_bonds(context, slots: list[int], *, controller=None, confirm=False) -> dict[int, tuple[int, bool]]:
    """长按调用方已排除助战和空位的各槽。成功后仍留在原页面。"""
    _validate_slots(slots)
    if not slots:
        return {}
    if controller is None:
        controller = context.tasker.controller
    if confirm:
        _step(context, _CONFIRM, "未能确认队伍确认页，无法长按从者检查羁绊。请返回显示开始任务按钮的编队后重试。")
    else:
        _step(context, _EDIT, "未能确认编队编辑页，无法长按从者检查羁绊。请确认点击“变更配置”能进入显示“决定”的编辑页后重试。")
    result = {}
    for slot in dict.fromkeys(slots):
        _open(context, slot, confirm=confirm)
        (level, limit), _ = _observe(context, controller, slot, confirm=confirm)
        _close(context, slot, confirm=confirm)
        mfaalog.info(f"[羁绊检查] {slot}号位羁绊 {level}/{limit}")
        result[slot] = level, level == limit
    return result


def _validate_flame(slot, level):
    _validate_slots([slot])
    if type(level) is not int or not 10 <= level < 15:
        raise ValueError(f"无法为{slot}号位使用梦火。请检查该从者是否已满羁绊且上限在 10 至 14 级。")


def open_flame_detail(context, controller, slot, level) -> tuple[int, int, int, int]:
    """由队伍确认页进入详情，只核对上限开放入口，不点击或消耗道具。"""
    _validate_flame(slot, level)
    _step(context, _CONFIRM, "未能确认队伍确认页，无法安全使用梦火。请返回显示开始任务按钮的编队后重试。")
    _open(context, slot, confirm=True)
    progress, box = _observe(context, controller, slot, confirm=True, opening_level=level)
    if progress != (level, level):
        raise RuntimeError(
            f"{slot}号位的羁绊变为 {progress[0]}/{progress[1]}，与此前的 {level}/{level} 不符，未使用梦火。"
            "请核对当前从者和编队位置后重试。"
        )
    if box is None:
        raise RuntimeError(
            f"未能确认{slot}号位的「羁绊上限开放」按钮可用，未使用梦火。"
            "请从队伍确认页长按该从者，检查右下角是否可以开放羁绊上限。"
        )
    return box


def verify_flame_detail(context, controller, slot, level, *, raised: bool) -> None:
    """仅在从者详情两次确认上限恰好符合预期时，才允许关闭详情回到队伍确认页。"""
    _validate_flame(slot, level)
    progress, _ = _observe(context, controller, slot, confirm=True)
    expected = level, level + int(raised)
    if progress != expected:
        raise RuntimeError(
            f"{slot}号位羁绊显示 {progress[0]}/{progress[1]}，预期为 {expected[0]}/{expected[1]}，已停止操作。"
            "请先核对该从者的羁绊上限和剩余梦火数量。"
        )
    _close(context, slot, confirm=True)
