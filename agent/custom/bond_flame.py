"""只在已核实身份的自有号位上开放一级羁绊上限。消费后的异常禁止重试。"""
from __future__ import annotations

import re

import numpy as np
from maa.pipeline import JOCR

import mfaalog
from bond_rotation_inspect import _step, open_flame_detail, read_flame_pair, verify_flame_detail
from resource_package import resolve_resource_package


def _hit(context, image, name):
    result = context.run_recognition("梦火-" + name, image)
    return bool(result and result.hit)


def _number(context, image, roi):
    result = context.run_recognition_direct("OCR", JOCR(roi=roi, only_rec=True, threshold=0.94), image)
    if not result or not result.hit:
        return None
    text = result.best_result.text.strip().replace("，", ",")
    if re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", text):
        return int(text.replace(",", ""))
    return None


def _wait(context, controller, probe, error, *, animation=False):
    """不触碰未知画面。连续两次确认同一业务状态，等待演出时只查小模板。"""
    previous = None
    for attempt in range(70 if animation else 16):
        if attempt:
            _step(context, "梦火-等待演出" if animation else "羁绊换人-等待下一次读数", error)
        if context.tasker.stopping:
            raise RuntimeError(error)
        image = controller.post_screencap().wait().get()
        value = probe(image) if image is not None else None
        if value is not None and value == previous and not context.tasker.stopping:
            return value
        previous = value
    raise RuntimeError(error)


def _button_state(context, image, locale):
    if not (_hit(context, image, "道具") and _hit(context, image, locale + "返回详情")
            and _hit(context, image, locale + "开放按钮")):
        return None
    # 开放前后的按钮文字形状接近，不能只比较归一化模板。日服 720p 实拍亮底
    # 中高分位约 221，暗底约 114。保留过渡区，不把加载中或半透明遮罩当成置灰。
    strength = np.percentile(image[641:696, 1055:1225, :3].mean(axis=2), 65)
    if strength >= 195:
        return "enabled"
    if 85 <= strength <= 135:
        return "disabled"
    return None


def _offer(context, image, locale, level):
    state = _button_state(context, image, locale)
    if state is None:
        return None
    if read_flame_pair(context, image, (442, 236, 120, 56)) != (level, level):
        return None
    if state == "disabled":
        return state, 0
    if read_flame_pair(context, image, (898, 236, 120, 56)) != (level, level + 1):
        return None
    if _number(context, image, (494, 538, 54, 25)) != 1:
        return None
    count = _number(context, image, (484, 563, 64, 25))
    qp = _number(context, image, (733, 633, 148, 31))
    if count and qp:
        return state, qp
    return None


def use_flame(context, controller, slot, level) -> bool:
    """False 仅表示消费前两次确认不可用，并已安全返回编队。"""
    box = open_flame_detail(context, controller, slot, level)
    locale = "国服" if resolve_resource_package(context, caller="喂梦火") == "cn" else ""
    error = (f"未能核实{slot}号位的羁绊上限开放页面、提升等级或消耗数量，未使用梦火。"
             "请确认该从者可开放一级、需要 1 个梦火且 QP 足够后重试。")
    _step(context, "梦火-进入开放", error, {"action": {"type": "Click", "param": {"target": list(box)}}})
    state, qp = _wait(context, controller, lambda im: _offer(context, im, locale, level), error)
    ready = state == "enabled"
    if ready:
        error = (f"未能核实{slot}号位的羁绊上限开放确认框或 QP 消耗，已暂停且未确认消费。"
                 "请先核对弹窗，取消后返回队伍确认页重试。")
        _step(context, "梦火-打开确认", error)

        def confirmation(image):
            if (_hit(context, image, locale + "确认标题") and _hit(context, image, locale + "决定")
                    and _number(context, image, (650, 300, 224, 42)) == qp):
                return True

        _wait(context, controller, confirmation, error)
        mfaalog.progress(f"{slot}号位羁绊 {level}/{level}，将使用 1 个梦火和 {qp:,} QP 开放至 {level + 1} 级。")
        if context.tasker.stopping:
            raise RuntimeError(f"任务已停止，{slot}号位未提交梦火消费。请在游戏中取消确认框后再继续。")
        error = (f"{slot}号位已尝试使用梦火，未能确认上限提升结果，不会再次点击或换人。"
                 "请手动核对从者的羁绊上限和梦火余量后再继续。")
        _step(context, "梦火-提交一次", error)
        try:
            _wait(context, controller, lambda im: True if (
                _hit(context, im, "上限开放成功") and _hit(context, im, "提升箭头")
            ) else None, error, animation=True)
            _step(context, "梦火-关闭成功提示", error)
            _wait(context, controller, lambda im: True if (
                _button_state(context, im, locale) == "disabled"
            ) else None, error)
        except Exception as exc:
            raise RuntimeError(error) from exc
    _step(context, "梦火-回到详情", f"未能返回{slot}号位从者详情。请先核对该从者上限和梦火余量后重试。")
    verify_flame_detail(context, controller, slot, level, raised=ready)
    return ready
