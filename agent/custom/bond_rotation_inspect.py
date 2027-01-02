"""在队伍确认页或编队编辑页核对已确认身份的自有从者。号位从 1 开始。"""
from __future__ import annotations

import re
import unicodedata

import numpy as np
from maa.define import MaaAdbInputMethodEnum
from maa.pipeline import JOCR

import mfaalog
from fresh_frame import capture_frame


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


def _detail_anchor(context, image):
    if image is None:
        return None
    marker = context.run_recognition(_LABEL, image)
    if not marker or not marker.hit:
        return None
    x, y, _, _ = marker.best_result.box
    return x, y


def _read_progress(context, image):
    """详情页是否有标签、同帧的（当前等级，上限）。"""
    anchor = _detail_anchor(context, image)
    if anchor is None:
        return False, None
    x, y = anchor
    # 国日服的普通与冠位详情共用相对位置。only_rec 一次读取完整的“等级/上限”。
    return True, read_flame_pair(context, image, (x + 60, y - 26, 124, 56))


def read_flame_pair(context, image, roi) -> tuple[int, int] | None:
    """仅接受局部 OCR 读出的完整羁绊数值，禁止用空白或单个数字推断上限。"""
    if image is None:
        return None
    detail = context.run_recognition_direct(
        "OCR", JOCR(roi=tuple(roi), only_rec=True, threshold=0.90), image
    )
    if not detail or not detail.hit:
        return None
    raw = unicodedata.normalize("NFKC", detail.best_result.text).strip()
    # 斜杠误读成 1 时只修正分隔位。上限超过 10 时当前等级也至少为 10，
    # 因此 11/12 对应 11112，四位的 1112 不能解释成 1/12。
    match = re.fullmatch(r"([0-9]|1[0-5])\s*([/1])\s*([1-9]|1[0-5])", raw)
    if match:
        level, limit = int(match[1]), int(match[3])
        if level <= limit and (match[2] == "/" or limit <= 10 or level >= 10):
            return level, limit
    mfaalog.warning(f"[羁绊检查] 无法确认羁绊等级与上限，读数为 {raw!r}")
    return None


def _flame_entry(context, image, anchor):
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
    found = context.run_recognition(_FLAME, image)
    if not found or not found.hit:
        return None
    bx, by, _, _ = found.best_result.box
    if abs(bx - left) > 6 or abs(by - top) > 6:
        return None
    return left + 33, top + 8, 32, 10


def detail_press(controller, target, duration=None):
    """AdbShell 会把 LongPress 降级成单击。用同点滑动保持按压，避免误选从者。"""
    try:
        info = getattr(controller, "info", None)
    except (RuntimeError, ValueError):
        # 控制器可能不支持查询，或返回了无法解析的 JSON。保留原长按方式。
        info = None
    methods = info.get("input_methods") if isinstance(info, dict) else None
    if (isinstance(methods, int) and not isinstance(methods, bool)
            and methods == MaaAdbInputMethodEnum.AdbShell and str(info.get("type")).lower() == "adb"):
        # 起终点必须固定，不能让框架分别在矩形内随机取点。
        point = [*target[:2], 1, 1]
        return {"type": "Swipe", "param": {"begin": point, "end": point, "duration": duration or 3000}}
    params = {"target": target}
    if duration is not None:
        params["duration"] = duration
    return {"type": "LongPress", "param": params}


def _open(context, slot, *, confirm, controller):
    from formation_action import SLOT_ROIS

    x, y, w, h = SLOT_ROIS[slot - 1]
    target = [round(x + w / 2), round(y + h / 2), 1, 1]
    error = f"未能打开{slot}号位的从者详情，无法检查羁绊。请确认该位置是自有从者，且长按头像能打开详情后重试。"
    _step(context, _OPEN_CONFIRM if confirm else _OPEN, error,
          {"action": detail_press(controller, target)})


def _close(context, slot, *, confirm):
    page = "队伍确认页" if confirm else "编队编辑页"
    error = f"检查{slot}号位羁绊后，未能确认已回到{page}。请检查游戏画面并返回队伍确认页后重试。"
    _step(context, _CLOSE_CONFIRM if confirm else _CLOSE, error)
    _step(context, _CONFIRM if confirm else _EDIT, error)


def _observe(context, controller, slot, *, confirm, opening=False, allow_missing=False):
    if opening:
        read_error = (f"未能确认{slot}号位的「羁绊上限开放」按钮可用，未使用梦火。"
                      "请从队伍确认页长按该从者，检查右下角是否可以开放羁绊上限。")
    else:
        read_error = f"未能确认{slot}号位的羁绊等级和上限。请检查从者详情中的羁绊数字是否完整显示后重试。"
    previous = None
    missing_frames = 0
    for attempt in range(20 if confirm else 8):
        if attempt:
            _step(context, _WAIT, read_error)
        if context.tasker.stopping:
            raise RuntimeError("任务已停止，已取消羁绊检查。")
        image = capture_frame(context, controller)
        try:
            if opening:
                # 详情页的标签只用于定位普通 / 冠位入口。
                anchor = _detail_anchor(context, image)
                in_detail = anchor is not None
                value = _flame_entry(context, image, anchor) if in_detail else None
            else:
                in_detail, value = _read_progress(context, image)
        except Exception as exc:
            raise RuntimeError(read_error) from exc
        if context.tasker.stopping:
            raise RuntimeError("任务已停止，已取消羁绊检查。")
        if value is not None and value == previous:
            return value
        if allow_missing:
            # 仅喂梦火时，未满或已到最终上限也可能进入检查。切页及缺帧不计入。
            missing_frames = missing_frames + 1 if in_detail and value is None else 0
            if missing_frames >= 5:
                return None
        previous = value

    # 未识别到详情页时不能盲按返回，这可能会取消正在编辑的队伍。
    if not in_detail:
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
        _open(context, slot, confirm=confirm, controller=controller)
        level, limit = _observe(context, controller, slot, confirm=confirm)
        _close(context, slot, confirm=confirm)
        mfaalog.info(f"[羁绊检查] {slot}号位羁绊 {level}/{limit}")
        result[slot] = level, level == limit
    return result


def open_flame_detail(context, controller, slot, level: int | None) -> tuple[int, int, int, int] | None:
    """由队伍确认页进入详情，只核对上限开放入口，不点击或消耗道具。"""
    _validate_slots([slot])
    if level is not None and (type(level) is not int or not 10 <= level < 15):
        raise ValueError(f"无法为{slot}号位使用梦火。请检查该从者是否已满羁绊且上限在 10 至 14 级。")
    _step(context, _CONFIRM, "未能确认队伍确认页，无法安全使用梦火。请返回显示开始任务按钮的编队后重试。")
    _open(context, slot, confirm=True, controller=controller)
    return _observe(context, controller, slot, confirm=True, opening=True, allow_missing=level is None)


def close_flame_detail(context, slot) -> None:
    """通过详情页的关闭按钮回到队伍确认页。"""
    _close(context, slot, confirm=True)
