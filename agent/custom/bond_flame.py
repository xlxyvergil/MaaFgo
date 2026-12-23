"""为已选定的自有从者提交一次梦火，以开放成功界面确认结果。"""
from __future__ import annotations

import numpy as np

import mfaalog
from bond_rotation_inspect import _step, close_flame_detail, open_flame_detail


def _hit(context, image, name):
    result = context.run_recognition("梦火-" + name, image)
    return bool(result and result.hit)


def _wait(context, controller, probe, error, *, twice=False, animation=False):
    """按钮亮度可能随过渡变化，连续两次确认。其余页面按专属模板放行。"""
    previous = None
    for attempt in range(70 if animation else 16):
        if attempt:
            _step(context, "梦火-等待演出" if animation else "羁绊换人-等待下一次读数", error)
        if context.tasker.stopping:
            raise RuntimeError(error)
        try:
            image = controller.post_screencap().wait().get()
            value = probe(image) if image is not None else None
        except Exception as exc:
            raise RuntimeError(error) from exc
        if value and (not twice or value == previous) and not context.tasker.stopping:
            return value
        previous = value
    raise RuntimeError(error)


def _button_state(context, image):
    if not (_hit(context, image, "道具") and _hit(context, image, "返回详情")
            and _hit(context, image, "开放按钮")):
        return None
    # 开放前后的按钮文字形状接近，不能只比较归一化模板。国日服 720p 实拍亮底
    # 65 分位约 221～226，暗底约 114～115。保留过渡区，不把加载中或半透明遮罩当成置灰。
    strength = np.percentile(image[641:696, 1055:1225, :3].mean(axis=2), 65)
    if strength >= 195:
        return "enabled"
    if 85 <= strength <= 135:
        return "disabled"
    return None


def use_flame(context, controller, slot, level: int | None) -> bool | None:
    """仅喂梦火时传入 None 跳过等级检查。无入口返回 None，开放页置灰返回 False。"""
    box = open_flame_detail(context, controller, slot, level)
    if box is None:
        close_flame_detail(context, slot)
        return None
    error = (f"未能确认{slot}号位羁绊上限开放页的「开放」按钮状态，未使用梦火。"
             "请检查游戏画面是否被遮挡，返回队伍确认页后重试。")
    _step(context, "梦火-进入开放", error, {"action": {"type": "Click", "param": {"target": list(box)}}})
    state = _wait(context, controller, lambda im: _button_state(context, im), error, twice=True)
    ready = state == "enabled"
    if ready:
        error = (f"未能确认{slot}号位的羁绊上限开放弹窗和「决定」按钮，未确认消费。"
                 "请检查游戏画面，取消弹窗后返回队伍确认页重试。")
        _step(context, "梦火-打开确认", error)

        _wait(context, controller, lambda im: _hit(context, im, "确认标题") and _hit(context, im, "决定"), error)
        mfaalog.progress(f"即将为{slot}号位使用梦火开放羁绊上限。")
        if context.tasker.stopping:
            raise RuntimeError(f"任务已停止，{slot}号位未提交梦火消费。请在游戏中取消确认框后再继续。")
        error = (f"{slot}号位已尝试使用梦火，未能确认上限提升结果，不会再次点击或换人。"
                 "请手动核对从者的羁绊上限和梦火余量后再继续。")
        _step(context, "梦火-提交一次", error)
        _wait(context, controller, lambda im: _hit(context, im, "上限开放成功") and _hit(context, im, "提升箭头"),
              error, animation=True)
        error = f"{slot}号位羁绊上限已开放，未能返回从者详情。请手动返回队伍确认页后继续。"
        _step(context, "梦火-关闭成功提示", error)
        _wait(context, controller, lambda im: _hit(context, im, "返回详情"), error)
    else:
        error = f"{slot}号位的「开放」按钮已置灰，未能返回从者详情。请手动返回队伍确认页后重试。"
    _step(context, "梦火-回到详情", error)
    close_flame_detail(context, slot)
    return ready
