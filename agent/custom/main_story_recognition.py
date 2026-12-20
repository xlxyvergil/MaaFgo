"""主线 NEXT：BBC 原始 1920 模板的彩色遮罩匹配，不调用 BBC。"""
from functools import lru_cache
import json
from pathlib import Path

import cv2
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_recognition import CustomRecognition


@lru_cache(maxsize=4)
def load_templates(server: str):
    if server not in ("cn", "jp"):
        raise ValueError("主线模板仅支持 cn / jp")
    root = Path(__file__).resolve().parents[2]
    for resources in (root / "resource", root / "assets" / "resource"):
        folder = resources / server / "image" / "main_story"
        if (folder / "next.png").is_file():
            image = cv2.imdecode(np.fromfile(folder / "next.png", np.uint8), cv2.IMREAD_COLOR)
            mask = cv2.imdecode(np.fromfile(folder / "next_mask.png", np.uint8), cv2.IMREAD_GRAYSCALE)
            if image is None or mask is None or image.shape[:2] != mask.shape:
                raise ValueError("主线 NEXT 模板/遮罩损坏")
            return image, np.where(mask > 127, 255, 0).astype(np.uint8)
    raise FileNotFoundError(f"缺少 {server}/image/main_story/next.png")


def _yellow(image):
    # 黄字和箭头的红、绿分量都高于蓝色。消去白云、水晶和深色描边的亮度变化。
    b, g, r = cv2.split(image)
    return cv2.subtract(cv2.min(r, g), b)


def _mictlan_next(crop, template, mask, unit, y0, stopped):
    """米克特兰的远景标记会小于常规最小尺度。仅在箭头邻域比对完整黄字和箭头。"""
    yellow = _yellow(crop)
    pattern = _yellow(template)
    pattern[mask == 0] = 0
    contours, _ = cv2.findContours(cv2.inRange(yellow, 80, 255),
                                   cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best = None
    candidates = 0
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        # 720p 实拍箭头宽 15～52 px，约为完整标记宽度的 60%～68%。
        if not (18 * unit <= w <= 90 * unit and 2 * h <= w <= 5 * h):
            continue
        candidates += 1
        # 防止其他地图的大片金色纹理触发大量局部匹配，异常时交给原识别。
        if candidates > 32 or (candidates % 8 == 1 and stopped()):
            return None
        left, top = max(0, x - w // 2), max(0, y - w)
        roi = yellow[top:y + 2 * h, left:x + w + w // 2]
        for width in range(round(w * 1.4), round(w * 1.8) + 1):
            height = round(width * pattern.shape[0] / pattern.shape[1])
            if height > roi.shape[0] or width > roi.shape[1]:
                continue
            scaled = cv2.resize(pattern, (width, height), interpolation=cv2.INTER_AREA)
            scores = cv2.matchTemplate(roi, scaled, cv2.TM_CCOEFF_NORMED)
            _, score, _, loc = cv2.minMaxLoc(scores)
            if score < 0.87 or (best and score <= best[1]["yellow_score"]):
                continue
            mx, my = left + loc[0], top + loc[1]
            scale = width / (template.shape[1] * unit)
            cx = round(mx + width / 2)
            cy = round(my + height / 2 + 150 * unit * scale)
            if cy >= crop.shape[0]:
                continue
            best = ([cx, y0 + cy, 1, 1], {
                "yellow_score": score, "scale": scale, "panel": False,
                "marker_box": [mx, y0 + my, width, height],
                # 720p 下宽 25～26 的节点不可直接点击，宽 30 的已可打开列表。
                "needs_layer_switch": scale < 0.26,
            })
    return best


def match_next(image, template, mask, *, panel=False, threshold=0.2, stopped=lambda: False,
               mictlan=False, prefer_native_scale=False):
    """返回点击点与证据；坐标随截图尺寸变化，越界候选不点击。"""
    height, width = image.shape[:2]
    unit = width / 1920
    # 列表固定尺寸；地图允许缩放。避开标题栏与下方常驻控件。
    x0, y0 = (round(width * 0.46) if panel else 0), round(height * 0.07)
    y1 = round(height * 0.84)
    crop = image[y0:y1, x0:width]
    if mictlan and not panel:
        result = _mictlan_next(crop, template, mask, unit, y0, stopped)
        if result:
            return result
    scales = [1.0] if panel else [1.0] + [i / 20 for i in range(8, 47) if i != 20]
    best = None
    for scale in scales:
        if stopped():
            return None
        size = (round(template.shape[1] * unit * scale), round(template.shape[0] * unit * scale))
        if min(size) < 8 or size[0] > crop.shape[1] or size[1] > crop.shape[0]:
            continue
        templ = cv2.resize(template, size, interpolation=cv2.INTER_AREA)
        m = cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)
        scores = cv2.matchTemplate(crop, templ, cv2.TM_SQDIFF_NORMED, mask=m)
        scores = np.nan_to_num(scores, nan=1.0, posinf=1.0, neginf=1.0)
        score, _, loc, _ = cv2.minMaxLoc(scores)
        if score > threshold or (best and score >= best[1]["difference"]):
            continue
        x = round(x0 + loc[0] + size[0] / 2)
        offset = 100 * unit if panel else 150 * unit * scale
        y = round(y0 + loc[1] + size[1] / 2 + offset)
        if not (0 <= x < width and y0 <= y < y1):
            continue
        best = ([x, y, 1, 1], {"difference": score, "scale": scale,
                              "marker_box": [x0 + loc[0], y0 + loc[1], *size],
                              "panel": panel})
        # 幻想海沟重进后常用原比例，国服实拍差异 0.019～0.045。
        # 只有完整彩色遮罩强命中且落点有效才提前返回，弱匹配仍比较所有缩放比例。
        if prefer_native_scale and not panel and scale == 1.0 and score <= 0.05:
            break
    return best


@AgentServer.custom_recognition("main_story_next")
class MainStoryNext(CustomRecognition):
    def analyze(self, context, argv):
        params = json.loads(argv.custom_recognition_param or "{}")
        config = context.get_node_data("主线-配置") or {}
        server = config.get("attach", {}).get("server", "cn")
        template, mask = load_templates(server)
        tasker = context.tasker
        panel = params.get("panel", False)
        result = match_next(argv.image, template, mask, panel=panel,
                            prefer_native_scale=params.get("prefer_native_scale", False),
                            mictlan=server == "cn" and config.get("attach", {}).get("mictlan", False),
                            stopped=lambda: tasker.stopping)
        if result:
            box = result[1]["marker_box"] if params.get("marker_only", False) else result[0]
            return CustomRecognition.AnalyzeResult(box=box, detail=result[1])
        return None
