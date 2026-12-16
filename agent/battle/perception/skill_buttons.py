"""从者技能栏与状态详情。坐标使用战斗截图的 1280×720 基准。"""
import cv2
import numpy as np

from .card_owner import _normalize_image


def _frame(image):
    image = _normalize_image(image)
    if image is None:
        return None
    h, w = image.shape[:2]
    if abs(w - h * 1280 / 720) > 1:
        return None
    return image if h == 720 else cv2.resize(image, (1280, 720))


def _edge(strip):
    # 沿边平均，抑制立绘纹理，再横跨边框搜索明暗跳变。
    return np.abs(np.diff(strip.mean(axis=0))).max()


def skill_buttons(image, slot):
    """返回三个按钮的存在性。整排没有定位依据时保留原有识别。"""
    frame = _frame(image)
    if frame is None:
        return None
    # #397 与 main_after_cancel 的 15 个按钮三边均 >=92，3 个空槽均 <=25。
    # 用间隔中点区分边缘，底部有 CD 文字，故只看左右和上沿。
    left = 73 + 318 * (slot - 1)
    row = cv2.cvtColor(frame[539:593, left-41:left+218], cv2.COLOR_BGR2GRAY)
    result = []
    for x in (41, 129, 217):
        edges = (_edge(row[15:, x-41:x-25]), _edge(row[15:, x+26:x+42]),
                 _edge(row[:18, x-23:x+23].T))
        hits = sum(value > (92 + 25) / 2 for value in edges)
        result.append(True if hits >= 2 else False if hits == 0 else None)
    # 剧情助战缺少尾部技能。首技能也不清晰时不能推断整排缺失。
    return result if result[0] is True else None


def servant_status_open(image):
    """仅接受详情页的蓝色选中标签、白色副标签及菱形内深色叉号同时出现。"""
    frame = _frame(image)
    if frame is None:
        return False
    # #397 详情截图：两标签左侧留白，避开本地化文字。
    blue = frame[62:81, 232:251, :3].mean(axis=(0, 1))
    white = frame[62:81, 485:504, :3].mean(axis=(0, 1))
    if not (blue[0] > blue[2] and blue[0] > 180 and white.min() > 180):
        return False
    # 样本蓝底 B=241、白底最暗通道=218，保留压缩余量。
    # X 中心 (1089,63)，采样四条深色笔画和笔画间白底。
    gray = cv2.cvtColor(frame[43:84, 1069:1110], cv2.COLOR_BGR2GRAY)
    for y in range(17, 24):
        for x in range(17, 24):
            ink = [gray[y+i, x+j] for i in (-9, 9) for j in (-9, 9)]
            paper = [gray[y+i, x+j] for i, j in ((0, 10), (0, -10), (10, 0), (-10, 0))]
            if max(ink) < 100 and min(paper) > 180:
                return True
    return False
