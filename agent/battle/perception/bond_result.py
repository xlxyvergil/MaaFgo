"""Read a retained bond-results frame through Pipeline recognition nodes.

Coordinates, templates and scores belong to ``羁绊结算识别.json``. This module
neither captures a new frame nor clicks, waits, or infers identity from MAX.
Result columns exclude support servants and use the original formation order.
"""
from __future__ import annotations

from collections.abc import Mapping
import re

import cv2


BOND_PAGE_NODE = "羁绊结算-页面"
BOND_MAX_NODE = "羁绊结算-第{column}栏MAX"
BOND_EMPTY_NODE = "羁绊结算-第{column}栏空位"
BOND_CARD_NODE = "羁绊结算-第{column}栏卡底"
BOND_ANY_MAX_NODE = "羁绊结算-任意MAX"
BOND_UPGRADE_NODE = "羁绊结算-升级展示"
BOND_NINE_NODE = "羁绊结算-升级到9"
SUPPORTED_RESULT_COLUMNS = (5,)


def _hit(context, node, image):
    if image is None:
        raise ValueError("bond_result_image_missing")
    try:
        detail = context.run_recognition(node, image)
    except Exception as exc:
        raise ValueError(f"bond_result_recognition_failed:{node}") from exc
    # Maa returns a detail with hit=False for a real miss. None means the
    # recognition did not start (e.g. missing node/template or empty image).
    if detail is None or not isinstance(getattr(detail, "hit", None), bool):
        raise ValueError(f"bond_result_recognition_unavailable:{node}")
    return detail.hit


def read_bond_page(context, image) -> bool:
    """Whether this same frame shows the bond-results page.

    A genuine recognition miss is False; unavailable recognition raises.
    """
    return _hit(context, BOND_PAGE_NODE, image)


def read_bond_upgrade(context, image) -> bool:
    """Whether the bond-level-up presentation currently covers the results.

    The Pipeline matches the complete extracted explanatory text on the right,
    separately from the normal bond-page text in the upper-left corner.
    This confirms only a presentation, never MAX, the current cap, or a member.
    """
    return _hit(context, BOND_UPGRADE_NODE, image)


def read_bond_nine(context, image) -> bool:
    """Read the new level once on a confirmed upgrade panel, never the old level."""
    result = context.run_recognition(BOND_NINE_NODE, image)
    if not isinstance(getattr(result, "hit", None), bool):
        raise ValueError("未能读取羁绊升级后的等级，无法判断是否升到9级。请保留结算截图并使用客户端“导出日志”反馈。")
    return result.hit and getattr(result.best_result, "text", None) == "9"


def read_upgrade_panel(context, image) -> tuple[str | None, tuple[int, int] | None]:
    """A positive MAX marker or an exact CN level pair. Neither identifies a slot."""
    panel = context.run_recognition(BOND_UPGRADE_NODE, image)
    box = getattr(panel, "box", None)
    if not box or not panel.hit:
        return None, None
    x, y, w, h = box
    # The extra skill-unlock line moves the entire panel up by 28 pixels.
    if not (650 <= x <= 672 and 295 <= y <= 350 and 300 <= w <= 330 and 35 <= h <= 47):
        return None, None
    # The rightmost MAX can be visible through a second upgrade overlay
    # even though the character portrait obscures the page title.
    marker = context.run_recognition(BOND_ANY_MAX_NODE, image)
    if marker and marker.hit and marker.best_result.score >= .94:
        return "max_marker", None

    def level(roi):
        pattern = r"^(?:[0-9]|1[0-5])$"
        detail = context.run_recognition(BOND_NINE_NODE, image, {
            BOND_NINE_NODE: {"recognition": {"param": {
                "roi": roi, "only_rec": True, "expected": [pattern], "threshold": .97}}}
        })
        if detail and detail.hit and detail.best_result.score >= .97:
            text = detail.best_result.text
            if isinstance(text, str) and re.fullmatch(pattern, text):
                return int(text)
        return None

    new = level([x+418, y+50, 90, 64])
    # Keep both digits, excluding the adjacent LV. and the panel artwork.
    old = level([x+247, y+59, 60, 52])
    if old is None or new != old + 1:
        return None, None
    if new < 10 and getattr(marker, "hit", None) is not False:
        # A weak MAX hit can concern another servant. Never treat this
        # panel as evidence for continuing if that check is inconclusive.
        return None, None
    # 9→10 precedes the first flame unlock, 15 is the absolute cap.
    # For 11–14 the currently unlocked limit is not shown by the reward.
    return {10: "level_10", 15: "level_15"}.get(new), (old, new)


def read_upgrade_cap(context, image) -> str | None:
    return read_upgrade_panel(context, image)[0]


_NEXT_CENTERS = (195, 417, 640, 862, 1085)
_NEXT_PATTERN = r"^NEXT\s*([1-9][0-9]{0,2}(?:,[0-9]{3}){0,2})$"
_NEXT_SCORE = .97


def possible_next_row(image) -> bool:
    """Cheap frame retention filter only. Colour never authorizes continuing."""
    return getattr(image, "shape", ()) == (720, 1280, 3) and all(
        cv2.countNonZero(cv2.inRange(image[524:562, x-109:x+109], (0, 115, 160), (90, 255, 255))) >= 700
        for x in _NEXT_CENTERS)


def _next_detail(context, image, roi):
    return context.run_recognition(BOND_NINE_NODE, image, {
        BOND_NINE_NODE: {"recognition": {"param": {
            "roi": roi, "only_rec": True, "expected": [_NEXT_PATTERN], "threshold": _NEXT_SCORE}}}
    })


def _next_digits(result):
    text = getattr(result, "text", None)
    match = re.fullmatch(_NEXT_PATTERN, text) if isinstance(text, str) else None
    return match.group(1) if match else None


def read_full_next_row(context, image) -> bool:
    """Require a positive NEXT balance on every column of one pre-overlay frame."""
    if not possible_next_row(image) or read_max_on_bond_page(context, image):
        return False
    rechecked = False
    for x in _NEXT_CENTERS:
        detail = _next_detail(context, image, [x-109, 524, 218, 38])
        if detail is None:
            return False
        if detail.hit:
            if not (detail.best_result.score >= _NEXT_SCORE and _next_digits(detail.best_result)):
                return False
            continue
        # A single near miss can request two narrower crops, never authorize
        # continuation. All three digit strings must agree on this same frame.
        raw = getattr(detail, "all_results", None)
        if (rechecked or detail.hit is not False or not raw or len(raw) != 1
                or not .96 <= raw[0].score < _NEXT_SCORE):
            return False
        digits = _next_digits(raw[0])
        if not digits:
            return False
        rechecked = True
        for roi in ([x-105, 524, 210, 38], [x-107, 523, 214, 40]):
            check = _next_detail(context, image, roi)
            if not (check and check.hit and check.best_result.score >= _NEXT_SCORE
                    and _next_digits(check.best_result) == digits):
                return False
    return True


def read_any_bond_max(context, image) -> bool:
    """Whether any MAX is visible in the bond row, without mapping a member.

    The whole-row node spans the screen width so all mode does not need to
    assume five columns or a particular support position. It cannot attribute
    the match to a formation slot; callers must not present one as confirmed.
    """
    if not read_bond_page(context, image):
        raise ValueError("bond_result_page_not_visible")
    return read_max_on_bond_page(context, image)


def read_max_on_bond_page(context, image) -> bool:
    """只供已在同一帧确认羁绊页的调用方检查整行，不推断号位。"""
    return _hit(context, BOND_ANY_MAX_NODE, image)


def read_bond_max(context, image, columns=5, *, selected=None) -> tuple[int, ...]:
    """Return MAX columns among those requested, 1-based, in a known layout.

    The temporary BBC calibration covers the five-own-servant layout only.
    Missing/short/no-support layouts must not be mistaken for a negative.
    """
    if type(columns) is not int or columns not in SUPPORTED_RESULT_COLUMNS:
        raise ValueError(f"bond_result_layout_not_calibrated:{columns}")
    if not read_bond_page(context, image):
        raise ValueError("bond_result_page_not_visible")
    return tuple(column for column in range(1, columns + 1)
                 if (selected is None or column in selected)
                 and _hit(context, BOND_MAX_NODE.format(column=column), image))


def visible_result_row(context, image, selected=None):
    """An uncovered card footer is required before accepting a post-banner negative."""
    columns = selected if selected is not None else range(1, 6)
    occupied = False
    for column in columns:
        card = _hit(context, BOND_CARD_NODE.format(column=column), image)
        empty = _hit(context, BOND_EMPTY_NODE.format(column=column), image)
        if card == empty or (selected is not None and not card):
            return False
        occupied |= card
    return occupied


def short_result_columns(context, image, count: int) -> tuple[int, ...] | None:
    """Confirm occupied columns in a five-column frame with empty placeholders.

    An empty card has a grey emblem. An occupied one has a bright nameplate
    below the placeholder's lower edge. A miss alone cannot establish either.
    """
    if type(count) is not int or not 1 <= count < 5:
        return None
    occupied = []
    try:
        if not read_bond_page(context, image):
            return None
        for column in range(1, 6):
            empty = _hit(context, BOND_EMPTY_NODE.format(column=column), image)
            card = _hit(context, BOND_CARD_NODE.format(column=column), image)
            if empty == card:
                return None
            if card:
                occupied.append(column)
    except ValueError:
        return None
    return tuple(occupied) if len(occupied) == count else None


def _field(slot, name, default=None):
    return slot.get(name, default) if isinstance(slot, Mapping) else getattr(slot, name, default)


def result_formation_order(slots) -> tuple[int, ...]:
    """Map result-column order to original formation slots without names.

    ``unknown`` is an unidentified occupied slot, not an empty slot. Support
    flags must still be definite, and frame disagreement cannot prove occupancy.
    This pure mapping does not certify that a short layout has calibrated ROIs;
    pass its length to ``read_bond_max`` before reading such a layout.
    """
    try:
        slots = tuple(slots)
    except TypeError as exc:
        raise ValueError("bond_result_formation_missing") from exc
    if (len(slots) != 6
            or any(type(_field(slot, "slot")) is not int for slot in slots)
            or tuple(_field(slot, "slot") for slot in slots) != (1, 2, 3, 4, 5, 6)):
        raise ValueError("bond_result_formation_incomplete")
    own_slots = []
    supports = 0
    for slot in slots:
        number, status = _field(slot, "slot"), _field(slot, "status")
        support = _field(slot, "is_support")
        if status not in {"empty", "identified", "unknown"}:
            raise ValueError(f"bond_result_occupancy_unknown:{number}")
        if type(support) is not bool:
            raise ValueError(f"bond_result_support_unknown:{number}")
        if _field(slot, "reason") == "formation_frame_disagreement":
            raise ValueError(f"bond_result_occupancy_unknown:{number}")
        if status == "empty":
            if support:
                raise ValueError(f"bond_result_empty_support:{number}")
            continue
        if support:
            supports += 1
        else:
            own_slots.append(number)
    if supports > 1:
        raise ValueError("bond_result_multiple_supports")
    if not own_slots:
        raise ValueError("bond_result_no_own_servants")
    if len(own_slots) > max(SUPPORTED_RESULT_COLUMNS):
        raise ValueError("bond_result_layout_not_calibrated:6")
    return tuple(own_slots)


def result_slot_for_formation(slots, target_slot) -> int:
    """Resolve an original formation slot to its non-support result column.

    A selected empty/support slot is an error, never another servant's column.
    """
    if type(target_slot) is not int or not 1 <= target_slot <= 6:
        raise ValueError("bond_result_target_slot_invalid")
    order = result_formation_order(slots)
    try:
        return order.index(target_slot) + 1
    except ValueError as exc:
        raise ValueError(f"bond_result_target_not_own_servant:{target_slot}") from exc
