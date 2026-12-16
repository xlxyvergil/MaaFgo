"""选卡动画探测。只决定何时复核整手牌，不生成可点击的宝具。"""
from functools import cache

import cv2
import numpy as np

import mfaalog
from ..card_composer import CommandCardComposer
from ..core.enums import CardColor

# 国服 10 段 30 FPS、1 段 60 FPS 回放。五槽最低分在展开前 <= .18，
# 首个摆正帧 >= .67。日服沿用合成器的原生文字尺寸，低分时走原等待。
_LABEL_MIN = .50
# 先缩小抑制压缩噪点。任一通道变化超过 80 的像素占比，展开首帧
# 空槽最高 1.64%，有宝具最低 8.97%。中间取 5% 只用于要求进一步验证。
_CHANNEL_DELTA = 80
_CHANGED_FRACTION = .05


@cache
def _labels(region):
    composer = CommandCardComposer()
    size = (79, 41) if region == "CN" else (94, 46)  # 720p 合成尺寸的一半
    labels = []
    try:
        for color in (CardColor.ARTS, CardColor.BUSTER, CardColor.QUICK):
            source = composer.face_label(color.name.lower(), region)
            small = cv2.resize(source, size, interpolation=cv2.INTER_AREA)
            # 仅比较主体笔画，排除透明背景与半透明描边。
            labels.append((color, cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY),
                           (small[:, :, 3] > 180).astype(np.uint8)))
    except (OSError, ValueError, cv2.error) as exc:
        mfaalog.warning(f"[AutoBattle] {region} 指令卡文字不可用，保留展开等待 {exc}")
        return ()
    return tuple(labels)


def supports_labels(region):
    return bool(_labels(region))


def np_patches(image):
    if not isinstance(image, np.ndarray) or image.shape != (720, 1280, 3) or image.dtype != np.uint8:
        return None
    return np.stack([cv2.resize(image[115:325, x-90:x+90], (45, 53), interpolation=cv2.INTER_AREA)
                     for x in (410, 640, 870)])


def changed_slots(before, current):
    diff = np.abs(current.astype(np.int16) - before)
    ratios = (diff.max(axis=3) > _CHANNEL_DELTA).mean(axis=(1, 2))
    return {i for i, ratio in enumerate(ratios, 1) if ratio >= _CHANGED_FRACTION}


def expanded_colors(image, region):
    """仅匹配本帧五个固定卡位，未确认区服的旧资源包不提前放行。"""
    labels = _labels(region)
    if not labels:
        return ()
    gray = cv2.cvtColor(image[510:638], cv2.COLOR_BGR2GRAY)
    strip = cv2.resize(gray, (640, 64), interpolation=cv2.INTER_AREA)
    colors = []
    half_width = 44 if region == "CN" else 54
    for x in range(64, 640, 128):
        roi = strip[:, x-half_width:x+half_width+5]
        best, selected = _LABEL_MIN, None
        for color, template, mask in labels:
            scores = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED, mask=mask)
            score = cv2.minMaxLoc(scores)[1]
            if np.isfinite(score) and score >= best:
                best, selected = score, color
        if selected is None:
            return ()
        colors.append(selected)
    return tuple(colors)
