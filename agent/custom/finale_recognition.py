"""终章地图与地点列表共用的地名判定及地图补点。"""

import json
import re
import unicodedata

import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition


# https://api.atlasacademy.io/nice/CN/war/407，mapId=40707，2048×2048。
# spot 40712–40719 的 (x, y, nameOfsY)，nameOfsX 均为 0。不能当作屏幕坐标。
ATLAS_SPOTS = {
    "Lostbelt-No.1": (1414, 730, -8),
    "Lostbelt-No.2": (1519, 1172, -8),
    "Lostbelt-No.3": (1260, 1510, -8),
    "Lostbelt-No.4": (801, 1510, -8),
    "Lostbelt-No.5": (529, 1180, -8),
    "Lostbelt-No.6": (620, 740, -8),
    "Lostbelt-No.7": (1024, 555, -8),
    "Lostbelt-NO_No.": (1024, 1567, -15),
}


def _edge_position(target):
    """地图缩至屏宽并拖到最近的纵向边界后，估算地名位置，仅供局部 OCR。"""
    if target == "迦勒底亚斯内部外围":
        # 40705 独立地图，不能混入 40707 的同屏参照点。
        x, y, dy, height = 1035, 326, -4, 1440
    elif target in ATLAS_SPOTS:
        x, y, dy = ATLAS_SPOTS[target]
        height = 2048
    else:
        return None
    scale = 1280 / 2048
    edge = "top" if y < height / 2 else "bottom"
    offset = 0 if edge == "top" else 720 - height * scale
    # 40705 实测图标中心 (647,204)、地名中心 (645,229)，含 nameOfsY。
    return edge, (round(x * scale), round((y + 45 + dy) * scale + offset))


def label_key(text):
    """只对 Lostbelt 编号忽略分隔符。其他地名按字面匹配，不执行用户正则。"""
    text = unicodedata.normalize("NFKC", text).casefold().replace("內", "内")
    text = re.sub(r"\s+", "", text).replace("\\", "/").replace("∕", "/").replace("⁄", "/")
    compact = re.sub(r"[-‐‑‒–—−_./·・:。]", "", text)
    # No.0 是地图标题，No.10、残缺的 No. 和孤立数字均不能指向 1 或 NO_No.。
    match = re.fullmatch(r"(?:l[o0]stbe[li1]t)?n[o0]([1-7]|n[o0])", compact)
    if match:
        suffix = match[1]
        return "Lostbelt-NO_No." if len(suffix) == 2 else f"Lostbelt-No.{suffix}"
    if compact in {"lostbelt", "lostbeltno", "lostbeltn0", "no", "n0"} or compact.isdigit():
        # 手动只输入公共前缀或纯数字，也不能命中截断的地名或地图上的数量标记。
        return ""
    return text


def _labels(result):
    """合并同一行紧邻的 OCR 片段，保留整个标签框，避免点到末尾数字。"""
    if not result or not result.hit:
        return []
    lines = []
    for item in sorted(result.filtered_results, key=lambda r: r.box[0]):
        x, y, w, h = item.box
        for line in lines:
            left, top, right, bottom, text = line
            unit = min(h, bottom - top)
            if 0 <= x - right <= unit * .65 and abs(y + h / 2 - (top + bottom) / 2) <= unit * .35:
                line[:] = [left, min(top, y), x + w, max(bottom, y + h), text + item.text]
                break
        else:
            lines.append([x, y, x + w, y + h, item.text])
    return [(label_key(text), ((x + r) // 2, (y + b) // 2), text) for x, y, r, b, text in lines]


def _project(target, labels):
    """用同屏其他完整地名估计缩放和平移。参照点不足或相互矛盾时不推算。"""
    anchors = {}
    for name, center, text in labels:
        if name == target or name not in ATLAS_SPOTS or len(text.strip()) < 9:
            continue
        if name in anchors:
            return None
        anchors[name] = center
    if len(anchors) < 2:
        return None

    def position(name):
        x, y, dy = ATLAS_SPOTS[name]
        return np.array([x, y + dy])

    atlas = np.array([position(name) for name in anchors])
    screen = np.array(list(anchors.values()))
    delta = atlas - atlas.mean(axis=0)
    scale = (delta * (screen - screen.mean(axis=0))).sum() / (delta ** 2).sum()
    if scale <= 0 or np.ptp(screen, axis=0).max() < 100:
        return None
    offset = screen.mean(axis=0) - scale * atlas.mean(axis=0)
    if np.linalg.norm(atlas * scale + offset - screen, axis=1).max() > 18:
        return None
    return tuple(map(round, position(target) * scale + offset))


def _local_labels(context, image, predicted, width, height):
    x, y = predicted
    left, top = max(8, x - width // 2), max(88, y - height // 2)
    right, bottom = min(1272, x + width // 2), min(573, y + height // 2)
    if not (left < x < right and top < y < bottom):
        return []
    node = "终章-地图地名"
    return _labels(context.clone().run_recognition(node, image, {
        node: {"recognition": {"param": {"roi": [left, top, right - left, bottom - top]}}}
    }))


@AgentServer.custom_recognition("finale_map_point")
class FinaleMapPoint(CustomRecognition):
    def analyze(self, context, argv):
        config = (context.get_node_data("终章-地名中心") or {}).get("attach", {})
        target = label_key(config.get("target", ""))
        params = json.loads(argv.custom_recognition_param or "{}") or {}
        if params.get("invalid_target"):
            return None if target else self.AnalyzeResult(box=[0, 0, 1, 1], detail="missing_target")
        if not target:
            return None
        if params.get("retry"):
            foreground = context.run_recognition("终章-补点遮挡", argv.image)
            if foreground is None or foreground.hit:
                return None
            # 缩放后相邻地名可能连在一起。先复用局部识别，地图已移动时再按当前画面找地名。
            if context.get_hit_count("终章-坐标选点"):
                point = self._find(context, argv.image, target, atlas="read")
                if point:
                    return point
        return self._find(context, argv.image, target, params.get("atlas"), params.get("panel", False))

    def _find(self, context, image, target, atlas=None, panel=False):
        predicted = None
        if atlas:
            position = _edge_position(target)
            if not position:
                return None
            edge, predicted = position
            if atlas != "read":
                # 只用于选择缩放和固定方向的滑动，不能作为点击依据。
                if atlas not in ("known", edge):
                    return None
                return self.AnalyzeResult(box=[0, 0, 1, 1], detail=edge)
            labels = _local_labels(context, image, predicted, 200, 66)
        else:
            node = "终章-列表地名" if panel else "终章-地图地名"
            labels = _labels(context.run_recognition(node, image))
            if not panel and target in ATLAS_SPOTS:
                predicted = _project(target, labels)
                if predicted and not any(item[0] == target for item in labels):
                    labels = _local_labels(context, image, predicted, 300, 88)
        matches = [item for item in labels if item[0] == target]
        if len(matches) != 1:
            return None
        _, (x, y), text = matches[0]
        if predicted and (abs(x - predicted[0]) > 55 or abs(y - predicted[1]) > 35):
            return None
        return self.AnalyzeResult(
            box=[x, y, 1, 1], detail={"text": text, "target": target, "projected": predicted}
        )


@AgentServer.custom_action("finale_retry_map_point")
class FinaleRetryMapPoint(CustomAction):
    def run(self, context, argv):
        # 打开地点就超时、没翻行，或标记在另一关时，仍需按原顺序从头选关。
        scrolled = context.get_hit_count("终章-换行")
        previous = bool(scrolled and context.get_hit_count("终章-目标行上次执行"))
        if not context.override_pipeline({"终章-补点后重进原关卡": {"enabled": previous}}):
            return False
        if scrolled and not context.clear_hit_count("终章-换行"):
            return False
        result = context.run_action("终章-打开地点", argv.reco_detail.box)
        return bool(result and result.success)
