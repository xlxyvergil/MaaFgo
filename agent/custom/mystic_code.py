# -*- coding: utf-8 -*-
"""编队页御主礼装校验与选择；固定交互维护在御主礼装 Pipeline。"""

from dataclasses import dataclass
from functools import lru_cache
import html
import json
from pathlib import Path
import time

import cv2
import numpy as np

try:
    import mfaalog
except ModuleNotFoundError:
    from . import mfaalog


DATA_PATH = Path(__file__).with_name("mystic_code_data.json")
TEAM_ROI = (10, 640, 85, 80)
SELECTED_ROI = (594, 160, 154, 154)
LIST_ROI = (552, 611, 662, 80)
THRESHOLD = 0.90
# 单帧只接受高分的完整图标匹配，临界分数和内区复核仍需连续两帧确认。
CONFIRMED_FRAME_THRESHOLD = 0.95
TEAM_FALLBACK_PRIMARY_MIN = 0.88
# 面积插值复核须保留同位置的衣缘证据。540p 男款金色庆典套用女款
# 极地服时，去掉衣缘后可达 0.9174，原位置仅 0.6272。最终阈值仍为 0.90。
TEAM_COVERAGE_PRIMARY_MIN = 0.70
# 王室品牌、总耶高中校服男款按 720p 尺寸再缩到 540p 时为 28×40，
# 从原模板直接取整会相差一像素。王室品牌女款在 720p 下也须补一个尺寸。
TEAM_EXTRA_AREA_SIZES = {
    "masterequip00061.png": (38, 54),
    "masterequip00062.png": (49, 53),
    "masterequip00241.png": (37, 54),
}
# 仅对实拍或缩放回放出现漏检的款式复核衣缘。不能全库启用，
# 否则男款总耶高中校服可能被当成月之背面的记忆。
TEAM_COVERAGE_ICONS = {
    f"masterequip{image_id:05d}.png"
    for image_id in (61, 62, 72, 81, 101, 112, 121, 152, 171, 172, 211, 212, 241, 261, 361)
}
MAX_LIST_PAGES = 10


def extract_mystic_code_id(share_data):
    """兼容编辑器/Chaldea 与旧版顶层格式；0/null 表示未指定。"""
    if not isinstance(share_data, dict):
        raise ValueError("invalid_chaldea_team: 编队数据必须是对象")
    team = share_data.get("team")
    team_code = team.get("mysticCode") if isinstance(team, dict) else None
    legacy_code = share_data.get("mysticCode")
    value = None
    for code, key in ((team_code, "mysticCodeId"), (legacy_code, "id")):
        if code is None:
            continue
        if not isinstance(code, dict):
            raise ValueError("invalid_mystic_code: 御主礼装数据必须是对象")
        value = code.get(key)
        if value is not None:
            break
    if value is None or type(value) is int and value == 0:
        return None
    if type(value) is not int or value <= 0:
        raise ValueError(f"invalid_mystic_code: 无效御主礼装 ID {value!r}")
    return value


@lru_cache(maxsize=1)
def _catalog():
    with DATA_PATH.open(encoding="utf-8") as stream:
        data = json.load(stream)
    return {int(item["id"]): item for item in data["mysticCodes"]}


@lru_cache(maxsize=256)
def _read_icon(path):
    image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if image is None or image.ndim != 3 or image.shape[2] != 4:
        raise ValueError(f"resource_missing: 御主礼装图标需要透明 PNG: {path}")
    return image


@dataclass(frozen=True)
class IconMatch:
    score: float
    center: tuple
    template: str
    primary_score: float | None = None
    area_resampled: bool = False


def _icons(formation, item):
    icons = []
    for image_id in (item["maleImageId"], item["femaleImageId"]):
        relative = f"MysticCodes/masterequip{int(image_id):05d}.png"
        for root in formation.image_roots:
            path = Path(root) / relative
            if path.is_file():
                icons.append((str(path), _read_icon(str(path))))
                break
    if not icons:
        raise ValueError(f"resource_missing: 未找到御主礼装 {item['id']} 的识别资源")
    return icons


def _icon_scores(region, template, mask):
    values = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED, mask=mask)
    values[~np.isfinite(values)] = -1
    return values


def _team_coverage_match(region, area, sprite_mask, area_values, path, x, y):
    # 编队小图二次缩放会使细线变软，衣缘还会混入白色按钮。按相同面积
    # 采样 5×5 主掩码，仅比较完全被覆盖的像素，不改 7×7 内区复核。
    height, width = area.shape[:2]
    coverage = cv2.resize(sprite_mask, (width, height), interpolation=cv2.INTER_AREA)
    mask = cv2.compare(coverage, 255, cv2.CMP_EQ)
    if np.count_nonzero(mask) < 20:
        return None
    softened = cv2.GaussianBlur(area, (3, 3), 0.5)
    values = _icon_scores(region, softened, mask)
    values[area_values < TEAM_COVERAGE_PRIMARY_MIN] = -1
    _, score, _, (left, top) = cv2.minMaxLoc(values)
    if score < THRESHOLD:
        return None
    return IconMatch(float(score), (x + left + width // 2, y + top + height // 2),
                     path, float(area_values[top, left]), area_resampled=True)


def match_icon(image, icons, scene, *, roi=None, scale=None):
    """Match clothing interiors without transparent pixels.

    The default keeps the live game's 1280x720 scene coordinates. Screenshot
    import may pass ``roi`` in original-image pixels and ``scale=(sx, sy)`` as
    original pixels per 1280x720 game pixel, avoiding resampling a small icon.
    """
    if image is None or image.size == 0:
        return None
    sx, sy = scale if scale is not None else (image.shape[1] / 1280, image.shape[0] / 720)
    default_roi, scales = {
        "team": (TEAM_ROI, (0.370, 0.375, 0.380)),
        "selected": (SELECTED_ROI, (0.99, 1.00, 1.01)),
        "list": (LIST_ROI, (0.495, 0.500, 0.505)),
    }[scene]
    if roi is None:
        x, y, width, height = default_roi
        x, y, width, height = (round(x * sx), round(y * sy), round(width * sx), round(height * sy))
    else:
        x, y, width, height = roi
    region = image[y:y + height, x:x + width]
    best = None
    fallback = None
    best_area = None
    covered = None
    for path, source in icons:
        # Atlas sprite edges blend with a different background in each screen.
        # Erode at the original size before scaling, retaining interior black
        # fabric reconstructed by the resource builder's exterior flood fill.
        # A clothing silhouette can enclose atlas-black gaps between sleeves
        # and torso; those pixels are transparent in game, so also omit nearly
        # black samples from recognition without deleting their asset colors.
        source_mask = ((source[:, :, 3] >= 245) &
                       (np.max(source[:, :, :3], axis=2) > 25)).astype(np.uint8) * 255
        inner_mask = (cv2.erode(source_mask, np.ones((7, 7), dtype=np.uint8))
                      if scene == "team" else None)
        source_mask = cv2.erode(source_mask, np.ones((5, 5), dtype=np.uint8))
        # 相邻比例取整后可能是同一尺寸，避免重复匹配。
        sizes = {
            (max(1, round(source.shape[1] * factor * sx)),
             max(1, round(source.shape[0] * factor * sy))): False
            for factor in scales
        }
        if scene == "team" and (extra := TEAM_EXTRA_AREA_SIZES.get(Path(path).name)):
            # 截图导入时跟随画面缩放。与常规尺寸重合时保留原有匹配方式。
            sizes.setdefault((max(1, round(extra[0] * sx)), max(1, round(extra[1] * sy))), True)
        candidates = [(size, source, source_mask, area_only) for size, area_only in sizes.items()]
        if scene == "list" and Path(path).name == "masterequip00211.png":
            # 男款决战服在列表中可能偏移半个像素。原图和已腐蚀的掩码对称内收
            # 一像素再减半，改变采样起点，保留衣服比例和中心（100×142 → 49×70）。
            inset = source[1:-1, 1:-1]
            size = (max(1, round(inset.shape[1] * sx / 2)), max(1, round(inset.shape[0] * sy / 2)))
            candidates.append((size, inset, source_mask[1:-1, 1:-1], True))
        for target_size, sprite, sprite_mask, area_only in candidates:
            if target_size[0] > region.shape[1] or target_size[1] > region.shape[0]:
                continue
            mask = cv2.resize(sprite_mask, target_size, interpolation=cv2.INTER_NEAREST)
            if scene == "list":
                # Lv labels overlay the bottom of the carousel sprites. Keep
                # the complete icon box for its click center, exclude text.
                mask[-max(1, round(16 * sy)):] = 0
            if np.count_nonzero(mask) < 20:
                continue
            # 编队和列表图标缩小时，决战服的细线在线性采样时容易丢失。
            # 面积插值沿用 5×5 掩码和列表等级遮挡，不参与 7×7 内区放行。
            if (scene in ("team", "list") and target_size[0] < sprite.shape[1]
                    and target_size[1] < sprite.shape[0]):
                area = cv2.resize(sprite[:, :, :3], target_size, interpolation=cv2.INTER_AREA)
                area_mask = mask
                if scene == "team" and Path(path).name == "masterequip00241.png":
                    # 男款总耶高中校服的深色衣缘紧贴白色按钮。按缩放后像素中心
                    # 取掩码，避免重复缩放的截图混入按钮底色，不扩大内区回退范围。
                    area_mask = cv2.resize(sprite_mask, target_size, interpolation=cv2.INTER_NEAREST_EXACT)
                area_values = _icon_scores(region, area, area_mask)
                _, area_score, _, area_point = cv2.minMaxLoc(area_values)
                if best_area is None or area_score > best_area.score:
                    best_area = IconMatch(float(area_score),
                        (x + area_point[0] + target_size[0] // 2, y + area_point[1] + target_size[1] // 2),
                        path, area_resampled=True)
                if (scene == "team" and TEAM_COVERAGE_PRIMARY_MIN <= area_score < THRESHOLD
                        and best_area.score < THRESHOLD
                        and Path(path).name in TEAM_COVERAGE_ICONS):
                    candidate = _team_coverage_match(region, area, sprite_mask, area_values, path, x, y)
                    if candidate and (covered is None or candidate.score > covered.score):
                        covered = candidate
            if area_only:
                continue
            scaled = cv2.resize(sprite[:, :, :3], target_size, interpolation=cv2.INTER_LINEAR)
            values = _icon_scores(region, scaled, mask)
            _, score, _, point = cv2.minMaxLoc(values)
            if best is None or score > best.score:
                best = IconMatch(float(score), (x + point[0] + target_size[0] // 2, y + point[1] + target_size[1] // 2), path)
            # 小图外缘可能混入按钮底色。仅对原匹配已接近阈值的同一模板、
            # 同一尺寸和同一坐标验证更内侧像素；全面改用7×7会混淆相近黑服。
            if scene == "team" and TEAM_FALLBACK_PRIMARY_MIN <= score < THRESHOLD:
                inner = cv2.resize(inner_mask, target_size, interpolation=cv2.INTER_NEAREST)
                if np.count_nonzero(inner) < 20:
                    continue
                inner_values = _icon_scores(region, scaled, inner)
                inner_values[values < TEAM_FALLBACK_PRIMARY_MIN] = -1
                _, inner_score, _, inner_point = cv2.minMaxLoc(inner_values)
                if inner_score >= THRESHOLD and (fallback is None or inner_score > fallback.score):
                    fallback = IconMatch(float(inner_score),
                        (x + inner_point[0] + target_size[0] // 2, y + inner_point[1] + target_size[1] // 2),
                        path, float(values[inner_point[1], inner_point[0]]))
    result = best if best is not None and best.score >= THRESHOLD else fallback or best
    if best_area is not None and (result is None or best_area.score > result.score):
        result = best_area
    # 原有匹配优先。补充结果保留同一位置的原分，不能单帧放行。
    if covered is not None and (result is None or result.score < THRESHOLD):
        return covered
    return result


def _match(formation, icons, scene, name):
    result = match_icon(formation._shot(), icons, scene)
    if result is not None:
        detail = f" 内区复核前分数={result.primary_score:.4f}" if result.primary_score is not None else ""
        if result.area_resampled:
            detail += " 缩放=面积插值"
        mfaalog.info(f"[御主礼装] {name} scene={scene} 最高分={result.score:.4f} 阈值={THRESHOLD:.2f} 模板={result.template} 坐标={result.center}{detail}")
    return result


def _stable_match(formation, icons, scene, name, *, max_checks=3):
    last = None
    for _ in range(max_checks):
        if formation.context.tasker.stopping:
            return None
        current = _match(formation, icons, scene, name)
        if current is not None and current.score >= THRESHOLD:
            if last is not None and max(abs(current.center[i] - last.center[i]) for i in (0, 1)) <= 6:
                return current
            last = current
        else:
            last = None
        time.sleep(0.25)
    return None


def _error(formation, message):
    context = formation.context
    if not context.tasker.stopping:
        try:
            context.override_pipeline({"御主礼装-用户提示": {"focus": {"Node.Recognition.Starting": html.escape(message, quote=True)}}})
            context.run_task("御主礼装-用户提示")
        except Exception as exc:
            mfaalog.warning(f"[御主礼装] 用户提示输出失败: {exc}")
    return formation._fail(message)


def ensure_mystic_code(formation, mystic_code_id, *, allow_change, confirmed_frame=None):
    """只读校验，或在不匹配时更换；任何失败均原地停止并保留现场。"""
    if mystic_code_id is None:
        return True
    if formation.context.tasker.stopping:
        return False
    try:
        item = _catalog().get(mystic_code_id)
        if item is None:
            return _error(formation, f"御主礼装资源缺失：ID {mystic_code_id}，请更新资源后重试。")
        name = f"{item['name']} (ID {mystic_code_id})"
        icons = _icons(formation, item)
        if confirmed_frame is not None and allow_change:
            match = match_icon(confirmed_frame, icons, "team")
            if formation.context.tasker.stopping:
                return False
            if (match is not None and match.primary_score is None
                    and match.score >= CONFIRMED_FRAME_THRESHOLD):
                mfaalog.diagnostic(f"[御主礼装] 复用编队确认帧：{name} 最高分={match.score:.4f}")
                mfaalog.info(f"[御主礼装] 编队已匹配：{name}")
                return True
            # 首帧未通过不代表需要换装，沿用原有流程从新截图开始复核。
        if _stable_match(formation, icons, "team", name):
            mfaalog.info(f"[御主礼装] 编队已匹配：{name}")
            return True
        if formation.context.tasker.stopping:
            return False
        if not allow_change:
            return _error(formation, f"御主礼装不匹配：需要{name}。请手动更换，或选择自动编队。已停止进入战斗。")
        if not formation._run_pipeline("御主礼装-打开"):
            return _error(formation, f"无法打开御主礼装界面：{name}，已停止进入战斗。")
        if not formation._run_pipeline("御主礼装-确认选择界面"):
            return _error(formation, "未能确认御主礼装选择界面，已停止并保留现场。")
        if not _stable_match(formation, icons, "selected", name):
            found = False
            for page in range(MAX_LIST_PAGES):
                if formation.context.tasker.stopping:
                    return False
                match = _stable_match(formation, icons, "list", name)
                if formation.context.tasker.stopping:
                    return False
                if match is not None:
                    formation.controller.post_click(*match.center).wait()
                    time.sleep(0.6)
                    # 装备与返回后可能先收到上一页缓存帧；给资源加载留下有限余量。
                    if not _stable_match(formation, icons, "selected", name, max_checks=8):
                        return _error(formation, f"御主礼装选择后复核失败：{name}，已停止并保留现场。")
                    found = True
                    break
                if page + 1 < MAX_LIST_PAGES and not formation._run_pipeline("御主礼装-列表左滑查找"):
                    return _error(formation, "御主礼装列表滑动失败，已停止并保留现场。")
            if not found:
                return _error(formation, f"未找到御主礼装：{name}，请确认账号已持有该礼装。已停止进入战斗。")
        if formation.context.tasker.stopping:
            return False
        if not formation._run_pipeline("御主礼装-返回编队"):
            return _error(formation, "御主礼装更换后返回编队失败，已停止并保留现场。")
        if not _stable_match(formation, icons, "team", name, max_checks=8):
            return _error(formation, f"编队御主礼装最终复核失败：{name}，已停止进入战斗。")
        mfaalog.info(f"[御主礼装] 已更换并复核：{name}")
        return True
    except (ValueError, OSError, KeyError, cv2.error) as exc:
        return _error(formation, f"御主礼装校验失败：{exc}，已停止进入战斗。")
