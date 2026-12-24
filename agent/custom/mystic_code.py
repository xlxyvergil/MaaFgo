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
# 编队快检沿用确认帧的完整图标门槛；其余情况进入装备页，不再靠低分小图放行。
CONFIRMED_FRAME_THRESHOLD = 0.95
# 截图导入没有可打开的装备页，保留原有小图补偿；实机快检不走这些回退。
TEAM_FALLBACK_PRIMARY_MIN = 0.88
# 两款实图在偏移、压缩后还需要宽高同时少一像素的候选。
TEAM_EXTRA_AREA_SIZES = {
    "masterequip00062.png": (49, 53),  # 王室品牌女款
    "masterequip00241.png": (36, 53),  # 总耶高中校服男款
}
# 国日服编队小图逐款对照：仅在原匹配失败时尝试能补回漏识别的款式。
# 男款月之背面的记忆 (91) 会误认总耶高中校服，不可全量启用。
TEAM_CENTER_RETRY = frozenset(
    f"masterequip{image_id:05d}.png"
    for image_id in (61, 62, 72, 81, 92, 101, 111, 121, 152, 211, 212, 261, 361)
)
# 切页时 MuMu 可能连续两次返回空缓存，另需两帧确认。沿用列表点击后的八帧上限。
TRANSITION_CHECKS = 8
# 与打开、关闭页面的 post_delay 一致。100 ms 仅让点击生效，成功仍以画面为准。
CLICK_SETTLE_SECONDS = 0.1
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


def _area_match(region, area, mask, path, x, y):
    _, score, _, point = cv2.minMaxLoc(_icon_scores(region, area, mask))
    center = (x + point[0] + area.shape[1] // 2, y + point[1] + area.shape[0] // 2)
    return IconMatch(float(score), center, path, area_resampled=True)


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
        "quick": (TEAM_ROI, (0.370, 0.375, 0.380)),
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
    center_candidates = []
    for path, source in icons:
        filename = Path(path).name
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
        if scene == "team":
            # 国服女款极地服实图为 39×52，最小常规尺寸为 40×52。
            # 只补宽度少一像素的面积采样，按 720p 基准取整后再适配截图分辨率。
            narrow = (round(source.shape[1] * scales[0]) - 1, round(source.shape[0] * scales[0]))
            for extra in (narrow, TEAM_EXTRA_AREA_SIZES.get(filename)):
                if extra:
                    sizes.setdefault((max(1, round(extra[0] * sx)), max(1, round(extra[1] * sy))), True)
        candidates = [(size, source, source_mask, area_only) for size, area_only in sizes.items()]
        if scene == "list" and filename == "masterequip00211.png":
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
            if (scene in ("quick", "team", "list") and target_size[0] < sprite.shape[1]
                    and target_size[1] < sprite.shape[0]):
                area = cv2.resize(sprite[:, :, :3], target_size, interpolation=cv2.INTER_AREA)
                area_mask = mask
                if scene == "team" and filename in ("masterequip00112.png", "masterequip00241.png"):
                    # 女款极地服和男款总耶高中校服的深色衣缘紧贴白色按钮。按缩放后像素中心
                    # 取掩码，避免重复缩放的截图混入按钮底色，不扩大内区回退范围。
                    area_mask = cv2.resize(sprite_mask, target_size, interpolation=cv2.INTER_NEAREST_EXACT)
                elif scene == "team" and filename in TEAM_CENTER_RETRY:
                    center_candidates.append((area, sprite_mask, path))
                candidate = _area_match(region, area, area_mask, path, x, y)
                if best_area is None or candidate.score > best_area.score:
                    best_area = candidate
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
    if result is not None and result.score >= THRESHOLD:
        return result
    # 保留原匹配成功时的分数和复核路径；仅改变同一 5×5 掩码的采样位置。
    for area, sprite_mask, path in center_candidates:
        mask = cv2.resize(sprite_mask, area.shape[1::-1], interpolation=cv2.INTER_NEAREST_EXACT)
        if np.count_nonzero(mask) < 20:
            continue
        candidate = _area_match(region, area, mask, path, x, y)
        if result is None or candidate.score > result.score:
            result = candidate
    return result


def _match(image, icons, scene, name):
    result = match_icon(image, icons, scene)
    if result is not None:
        detail = f" 内区复核前分数={result.primary_score:.4f}" if result.primary_score is not None else ""
        if result.area_resampled:
            detail += " 缩放=面积插值"
        mfaalog.info(f"[御主礼装] {name} scene={scene} 最高分={result.score:.4f} 阈值={CONFIRMED_FRAME_THRESHOLD if scene == 'quick' else THRESHOLD:.2f} 模板={result.template} 坐标={result.center}{detail}")
    return result


def _stable_match(formation, icons, scene, name, *, max_checks=3):
    last = None
    for attempt in range(max_checks):
        if attempt:
            time.sleep(0.25)
        if formation.context.tasker.stopping:
            return None
        current = _match(formation._shot(), icons, scene, name)
        if current is not None and current.score >= THRESHOLD:
            if last is not None and max(abs(current.center[i] - last.center[i]) for i in (0, 1)) <= 6:
                return current
            last = current
        else:
            last = None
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


def _fast_match(formation, icons, name, frame=None):
    image = frame if frame is not None else formation._shot()
    if image is None:
        return False
    match = _match(image, icons, "quick", name)
    return (match is not None and match.primary_score is None
            and match.score >= CONFIRMED_FRAME_THRESHOLD)


def _equipped_id(formation, item, icons):
    """仅在打开后读装备状态。预览时大图可变，必须在同帧看到装备中标记。"""
    previous = None
    # 先查目标，未命中才辨别其他礼装。第二帧优先复查上次命中的礼装。
    catalog = _catalog()
    for attempt in range(TRANSITION_CHECKS):
        if attempt:
            time.sleep(0.25)
        if formation.context.tasker.stopping:
            return None
        image = formation._shot()
        if image is None:
            previous = None
            continue
        marker = formation.context.run_recognition("御主礼装-检测装备中", image)
        if not marker or not marker.hit:
            previous = None
            continue
        current = None
        for code_id in dict.fromkeys((item["id"], previous or item["id"], *catalog)):
            if formation.context.tasker.stopping:
                return None
            candidates = icons if code_id == item["id"] else _icons(formation, catalog[code_id])
            result = match_icon(image, candidates, "selected")
            if result is not None and result.score >= THRESHOLD:
                current = code_id
                mfaalog.info(f"[御主礼装] 装备中 ID={current} 大图得分={result.score:.4f}")
                break
        if current is not None and previous == current:
            return current
        previous = current
    return None


def _open_equipment(formation, name):
    if not formation._run_pipeline("御主礼装-打开"):
        return _error(formation, f"无法打开御主礼装界面：{name}，已停止进入战斗。")
    if not formation._run_pipeline("御主礼装-确认选择界面"):
        return _error(formation, "未能确认御主礼装选择界面，已停止并保留现场。")
    return True


def _return_to_team(formation):
    if formation.context.tasker.stopping:
        return False
    if not formation._run_pipeline("御主礼装-返回编队"):
        return _error(formation, "未能确认已返回编队页，已停止进入战斗。")
    return True


def _select_code(formation, icons, name):
    for page in range(MAX_LIST_PAGES):
        match = _stable_match(formation, icons, "list", name)
        if formation.context.tasker.stopping:
            return False
        if match is not None:
            formation.controller.post_click(*match.center).wait()
            time.sleep(CLICK_SETTLE_SECONDS)
            # 点击后“装备中”暂时消失，只确认选中大图。保留旧版八帧预算以覆盖资源加载。
            if not _stable_match(formation, icons, "selected", name, max_checks=TRANSITION_CHECKS):
                return _error(formation, f"御主礼装选择后复核失败：{name}，已停止并保留现场。")
            return True
        if page + 1 < MAX_LIST_PAGES and not formation._run_pipeline("御主礼装-列表左滑查找"):
            return _error(formation, "御主礼装列表滑动失败，已停止并保留现场。")
    return _error(formation, f"未找到御主礼装：{name}，请确认账号已持有该礼装。已停止进入战斗。")


def ensure_mystic_code(formation, mystic_code_id, *, allow_change, confirmed_frame=None):
    """小图仅用于快速通过。手动模式可打开、关闭装备页，绝不选择或滑动。"""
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
        fast = _fast_match(formation, icons, name, confirmed_frame)
        if formation.context.tasker.stopping:
            return False
        if fast:
            return True
        if not _open_equipment(formation, name):
            return False
        equipped = _equipped_id(formation, item, icons)
        if formation.context.tasker.stopping:
            return False
        if equipped is None:
            if not _return_to_team(formation):
                return False
            return _error(formation, f"无法确认当前御主礼装的大图和装备中标识，已停止换装。需要{name}。")
        if equipped == mystic_code_id:
            return _return_to_team(formation)
        if not allow_change:
            if not _return_to_team(formation):
                return False
            return _error(formation, f"御主礼装不匹配：需要{name}。请手动更换，或选择自动编队。已停止进入战斗。")
        if not _select_code(formation, icons, name) or not _return_to_team(formation):
            return False
        # 换装后仅复开一次，避免小图不可靠时循环换装。
        if not _fast_match(formation, icons, name):
            if formation.context.tasker.stopping or not _open_equipment(formation, name):
                return False
            actual = _equipped_id(formation, item, icons)
            if not _return_to_team(formation):
                return False
            if actual != mystic_code_id:
                return _error(formation, f"御主礼装最终复核失败：需要{name}，装备中 ID={actual}。已停止进入战斗。")
        return not formation.context.tasker.stopping
    except (ValueError, OSError, KeyError, cv2.error) as exc:
        return _error(formation, f"御主礼装校验失败：{exc}，已停止进入战斗。")
