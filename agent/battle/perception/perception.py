"""感知：一帧截图 -> BattleState。

集成层，可依赖 MFW（通过传入的 context），但不直接 import maa 类型——
只用 context.run_recognition(node_name, img) 和其返回的 RecognitionDetail。

各识别结果字段（已按 MaaFw 5.12.2 核对）：
  reco.hit: bool
  reco.best_result.count   ColorMatch / FeatureMatch
  reco.best_result.score   TemplateMatch / OCR
  reco.best_result.text    OCR
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import re
from typing import List, Optional, Sequence, Tuple

import mfaalog

from ..core.enums import CardColor, Scene
from ..core.models import (OLGA_TARGETS, REGULAR_ENEMY_SLOTS, BattleState, CommandCard,
                           Confidence, EnemyState, FaceCardFallback, NpCard, ServantState, SkillState)
from ..core.policy import SkillPolicy
from ..data.servant_identity import canonical_servant_id, servant_has_attack_np
from . import config
from .card_owner import CommandCardOwnerRecognizer
from .composed_card import ComposedCardRecognizer
from .frontline import FrontlineIdentity, FrontlineServantRecognizer


def build(
    context,
    img,
    screenshot_id: str = "",
    *,
    frontline_servant_ids: Sequence[str | int | None] | None = None,
    support_slot: int | None = None,
    owner_recognizer: CommandCardOwnerRecognizer | None = None,
    candidate_servant_ids: Sequence[str | int | None] | None = None,
    servant_recognizer: FrontlineServantRecognizer | None = None,
    composed_recognizer: ComposedCardRecognizer | None = None,
    enemy_slots: Sequence[int] | None = None,
    read_skill_cooldowns: bool = True,
    use_verified_frontline: bool = False,
) -> BattleState:
    scene, sconf = _detect_scene(context, img)

    # 只有选卡界面才需要解析卡牌；主界面/动画等无卡可读
    cards: Tuple[CommandCard, ...] = ()
    np_cards: Tuple[NpCard, ...] = ()
    servants: Tuple[ServantState, ...] = ()
    master_skills: Tuple[SkillState, ...] = ()
    unknown: List[str] = []
    if scene is Scene.COMMAND_SELECTION:
        composed_faces = {}
        np_owners = {}
        # The composer supplies the actual portrait, colour label and NP title
        # together. Keep the injected legacy recognizer usable for callers that
        # explicitly request the portrait-only path.
        if owner_recognizer is None:
            recognizer = composed_recognizer or ComposedCardRecognizer.for_context(context)
            roster = frontline_servant_ids if frontline_servant_ids is not None else (None, None, None)
            if callable(getattr(recognizer, "detect_all", None)):
                options = {}
                if any(candidate_servant_ids or ()) and not all(roster):
                    options["candidate_servant_ids"] = candidate_servant_ids
                if support_slot is not None:
                    options["support_slot"] = support_slot
                faces, nps = recognizer.detect_all(img, roster, **options)
            else:
                faces, nps = recognizer.detect(img, roster), recognizer.detect_np(img, roster)
            composed_faces = {item.ui_slot: item for item in faces}
            np_owners = {item.ui_slot: item for item in nps}
        card_states = []
        for i in range(1, 6):
            blocked = _reco(context, config.FACE_BLOCKED_NODE.format(ui_slot=i), img)
            is_blocked = bool(blocked and blocked.hit)
            composed = composed_faces.get(i)
            fallback = None
            if composed and composed.visual_present and composed.color is not None:
                card = CommandCard(
                    i, composed.color, composed.owner_slot, composed.confidence,
                    owner_confidence=composed.confidence,
                    owner_servant_id=composed.servant_id,
                    owner_margin=composed.margin,
                    owner_template=composed.matched_template,
                    owner_reason=composed.reason,
                )
            elif composed is None:
                card = _detect_card(context, img, i)
            else:
                # 识别器没有可比较的模板时也会返回默认 0 分。保留真实的零分候选。
                template = composed.matched_template
                fallback = FaceCardFallback(
                    composed.best_score if template else None,
                    composed.margin if template else None,
                    template, composed.reason,
                )
                card = _detect_fallback_color(context, img, i, fallback)
            card_states.append(replace(
                card, can_attack=not is_blocked, fallback_match=fallback,
                blocked_reason="sealed_or_cannot_act" if is_blocked else "",
            ))
        cards = tuple(card_states)
        if frontline_servant_ids is not None and owner_recognizer is not None:
            recognizer = owner_recognizer
            owners = {item.ui_slot: item for item in recognizer.detect(img, frontline_servant_ids)}
            np_owners = {item.ui_slot: item for item in recognizer.detect_np(img, frontline_servant_ids)}
            cards = tuple(
                replace(
                    card,
                    owner_slot=owners[card.ui_slot].owner_slot,
                    owner_confidence=owners[card.ui_slot].confidence,
                    owner_servant_id=owners[card.ui_slot].servant_id,
                    owner_margin=owners[card.ui_slot].margin,
                    owner_template=owners[card.ui_slot].matched_template,
                    owner_reason=owners[card.ui_slot].reason,
                )
                for card in cards
            )
        cards = _read_crit_percents(context, img, cards)
        np_cards = tuple(c for c in (_detect_np(context, img, s, np_owners.get(s))
                                    for s in config.FRONTLINE_SLOTS) if c)
        servants = _command_servants(frontline_servant_ids or (), cards, np_cards)
        for slot, detected in np_owners.items():
            if getattr(detected, "reason", "") == "np_glare_uncertain":
                unknown.append(f"np[{slot}].presence:glare")
                mfaalog.diagnostic(f"[NPGlare] slot={slot} score={detected.score:.4f} "
                             f"white_fraction={detected.glare_fraction:.4f} "
                             f"template={detected.matched_template}; 仅请求重拍，不确认为可用宝具")
        for c in cards:
            if not c.confidence.passes(config.MIN_CARD_CONFIDENCE):
                unknown.append(f"card[{c.ui_slot}]")
            if c.owner_slot is None:
                unknown.append(f"card[{c.ui_slot}].owner_slot")
    elif scene is Scene.MAIN_BATTLE:
        if use_verified_frontline:
            servants = tuple(
                servant_state_from_identity(
                    context, img, FrontlineIdentity(slot, sid, Confidence(1.0, "formation:position")),
                    read_skill_cooldowns=read_skill_cooldowns,
                )
                for slot, raw_id in enumerate(frontline_servant_ids or (), 1)
                if (sid := canonical_servant_id(raw_id)) is not None
            )
        else:
            servants = _detect_servants(
                context, img, (candidate_servant_ids if candidate_servant_ids is not None
                               else frontline_servant_ids or ()),
                recognizer=servant_recognizer,
                read_skill_cooldowns=read_skill_cooldowns,
            )
        for servant in servants:
            for index, skill in enumerate(servant.skills, start=1):
                if skill.available is None:
                    unknown.append(
                        f"servant[{servant.slot}].skill[{index}].available"
                    )
        master_skills = (_detect_master_skills(context, img) if read_skill_cooldowns
                         else _planned_skills())
        for index, skill in enumerate(master_skills, start=1):
            if skill.available is None:
                unknown.append(f"master_skill[{index}].available")
    elif scene is Scene.ORDER_CHANGE:
        # 换人界面：检测从者技能状态无意义，只识别场景即可
        pass

    # 空槽位列表表示跳过敌方识别；结算、换人和动画也无需识别敌人。
    enemies = (_detect_enemies(context, img, slots=enemy_slots)
               if (enemy_slots is None or enemy_slots)
               and scene in (Scene.MAIN_BATTLE, Scene.COMMAND_SELECTION) else ())

    return BattleState(
        scene=scene,
        scene_confidence=Confidence(sconf, "scene"),
        cards=cards,
        np_cards=np_cards,
        enemies=enemies,
        servants=servants,
        master_skills=master_skills,
        screenshot_id=screenshot_id,
        unknown_fields=tuple(unknown),
    )


def read_enemy_target(context, img, state: BattleState, slot: int) -> BattleState:
    """在当前战斗主界面截图上补读指定敌人的存活和选中状态。"""
    return replace(state, enemies=_detect_enemies(context, img, slots=(slot,)))


def observe_enemy_target(context, img, slot: int, min_scene_confidence: float) -> BattleState:
    """选敌轮询只接受可信的主界面。换人菜单下可能仍能看到攻击钮。"""
    unknown = BattleState(Scene.UNKNOWN, Confidence(0.0), (), (), ())
    if img is None:
        return unknown
    main = _reco(context, config.SCENE_NODES["main_battle"], img)
    if not (main and main.hit):
        return unknown
    score = getattr(getattr(main, "best_result", None), "score", None)
    confidence = Confidence(float(score or 0.0), "scene")
    if not confidence.passes(min_scene_confidence):
        return unknown
    for node in (config.SCENE_NODES["command_selection"], config.ORDER_CHANGE_CLOSE_NODE):
        overlay = _reco(context, node, img)
        if overlay and overlay.hit:
            return unknown
    return BattleState(Scene.MAIN_BATTLE, confidence, (), (), _detect_enemies(context, img, slots=(slot,)))


def _command_servants(frontline_ids, cards, np_cards):
    """Expose current identities for fill decisions without reading skill CD.

    The runtime roster already follows confirmed swaps and retirements. Current
    card evidence may complete a missing identity, but never silently replace a
    conflicting roster entry. Duplicate IDs keep their separate front slots.
    """
    out = []
    unknown_skills = (SkillState(None, Confidence(0.0, "command:identity_only")),) * 3
    for slot in config.FRONTLINE_SLOTS:
        expected = canonical_servant_id(frontline_ids[slot - 1]) if slot <= len(frontline_ids) else None
        observations = [(card.owner_servant_id, card.owner_confidence) for card in cards if card.owner_slot == slot]
        observations.extend((card.owner_servant_id, card.owner_confidence) for card in np_cards if card.servant_slot == slot)
        seen = {sid for raw, _ in observations if (sid := canonical_servant_id(raw)) is not None}
        if len(seen) > 1 or expected and seen and seen != {expected}:
            continue
        confirmed = {sid for raw, confidence in observations
                     if confidence.passes(config.MIN_CARD_CONFIDENCE)
                     and (sid := canonical_servant_id(raw)) is not None}
        sid = expected or next(iter(confirmed), None)
        if sid is not None:
            out.append(ServantState(slot, unknown_skills, Confidence(1.0, "command:current_identity"),
                                    sid, has_attack_np=servant_has_attack_np(sid)))
    return tuple(out)


def _reco(context, node: str, img):
    """跑一个识别节点，返回 RecognitionDetail 或 None。"""
    return context.run_recognition(node, img)


def occupied_frontline_slots(context, image) -> tuple[int, ...]:
    """按生命条左端判断在场位置，避开下方会发光的宝具槽。"""
    node = "战斗_前排血条框"
    occupied = []
    for slot in config.FRONTLINE_SLOTS:
        # 17×19 绿幕模板沿用原来的横向 13 像素、纵向 10 像素搜索余量。
        roi = [135 + 318 * (slot - 1), 632, 30, 29]
        result = context.run_recognition(node, image, {node: {"recognition": {"param": {"roi": roi}}}})
        if result and result.hit:
            occupied.append(slot)
    return tuple(occupied)


def has_visible_np_row(context, image, slots=config.FRONTLINE_SLOTS) -> bool:
    """Use the border as a cheap prerequisite for checking card contents."""
    return all((result := _reco(context, config.NP_FRAME_NODE.format(servant_slot=slot), image))
               and result.hit for slot in slots)


def _confirmed_command_cards(state: BattleState, min_confidence=config.MIN_CARD_CONFIDENCE) -> bool:
    if any(not card.available or not card.owner_servant_id or card.confidence.source != "composed_card"
           or not card.confidence.passes(config.MIN_NP_CONFIDENCE) for card in state.np_cards):
        return False
    if any(not card.can_attack or card.color is CardColor.UNKNOWN or card.owner_slot is None
           or not card.confidence.passes(min_confidence) for card in state.cards):
        return False
    return True


def command_hand_signature(state: BattleState, colors, expected_np, profile):
    """只有本帧的完整卡面证据可用于提前结束等待，差分不授予可用性。"""
    if state.scene is not Scene.COMMAND_SELECTION or len(state.cards) != 5:
        return None
    if tuple(card.color for card in state.cards) != colors:
        return None
    if {card.servant_slot for card in state.np_cards} != expected_np:
        return None
    # 合成识别已检查分数及领先幅度。再独立核对文字和连续帧，不修改决策使用的原始置信度。
    if not state.scene_confidence.passes(profile.min_scene_confidence):
        return None
    if any(c.confidence.source != "composed_card" or c.owner_reason != "identified" for c in state.cards):
        return None
    if not _confirmed_command_cards(state, profile.min_card_confidence):
        return None
    counts = Counter((card.owner_slot, card.color) for card in state.cards)
    if any(counts[card.owner_slot, card.color] > 1 and card.crit_percent is None for card in state.cards):
        return None
    return (tuple((c.owner_slot, c.color, c.crit_percent) for c in state.cards),
            tuple((c.servant_slot, c.owner_servant_id, c.color) for c in state.np_cards))


def is_complete_command_hand(state: BattleState) -> bool:
    """Confirm a fully displayed hand without inferring that an NP slot is empty."""
    if state.scene is not Scene.COMMAND_SELECTION or len(state.cards) != 5 or len(state.np_cards) != 3:
        return False
    if not _confirmed_command_cards(state):
        return False
    counts = Counter((card.owner_slot, card.color) for card in state.cards)
    # 未显示星形徽标可产生 0%，也可能仍未开始显示。会用暴击率比较的面卡有
    # 正向的银白百分比证据才提前放行；其余情况等待展开结束后按原规则处理。
    return all(counts[card.owner_slot, card.color] == 1 or (card.crit_percent or 0) > 0
               for card in state.cards)


def supports_local_victory(context) -> bool:
    """仅普通全屏「下一步」可用局部模板。羁绊守卫等覆盖必须保留原识别条件。"""
    getter = getattr(context, "get_node_data", None)
    if not callable(getter):
        return False
    params = []
    for name in (config.SCENE_NODES["victory"], config.LOCAL_VICTORY_NODE):
        node = getter(name)
        if not isinstance(node, dict) or not node.get("enabled", True) or node.get("inverse"):
            return False
        recognition = node.get("recognition") or {}
        if not isinstance(recognition, dict) or recognition.get("type") != "TemplateMatch":
            return False
        param = recognition.get("param")
        if not isinstance(param, dict) or not param.get("template"):
            return False
        params.append(param.copy())
    full, local = params
    # 除搜索范围外，模板、阈值和匹配方式必须一致。
    return (full.pop("roi", [0, 0, 0, 0]) == [0, 0, 0, 0]
            and local.pop("roi", None) is not None and full == local)


def detect_scene(context, img, *, check_order_change: bool = True, local_victory: bool = False,
                 only: tuple[Scene, ...] | None = None) -> Scene:
    """操作后的定向等待按传入顺序查指定节点。未指定范围时保留完整场景判断。"""
    if only is not None:
        for scene in only:
            result = _reco(context, config.SCENE_NODES[scene.value], img)
            if result and result.hit:
                return scene
        return Scene.UNKNOWN
    scene, _ = _detect_scene(context, img, check_order_change=check_order_change, local_victory=local_victory)
    return scene


def _detect_scene(context, img, *, check_order_change: bool = True,
                  local_victory: bool = False) -> Tuple[Scene, float]:
    # 命中哪个场景节点就是哪个；都不命中 -> UNKNOWN
    for scene_key, node in config.SCENE_NODES.items():
        # 仅用于明确不等待换人的轮询；完整感知/首次接管保留换人识别。
        if scene_key == "order_change" and not check_order_change:
            continue
        if scene_key == "victory" and local_victory:
            node = config.LOCAL_VICTORY_NODE
        r = _reco(context, node, img)
        if r and r.hit:
            score = getattr(getattr(r, "best_result", None), "score", 1.0) or 1.0
            return Scene(scene_key), float(score)
    # 完成最后一战后可能直接给出整屏“任务完成／获得报酬”，没有“下一步”按钮。
    # 不识别会让战斗循环在未知画面空转到超时；按胜利交回调度，由各任务结算节点推进。
    r = _reco(context, "战斗_任务完成", img)
    if r and r.hit:
        return Scene.VICTORY, 1.0
    return Scene.UNKNOWN, 0.0


# OCR 文本 -> CardColor 映射
_CARD_TEXT_MAP = {
    "力击": CardColor.BUSTER,
    "技击": CardColor.ARTS,
    "迅击": CardColor.QUICK,
    "buster": CardColor.BUSTER,
    "arts": CardColor.ARTS,
    "quick": CardColor.QUICK,
}

def _detect_fallback_color(context, img, ui_slot: int, match: FaceCardFallback) -> CommandCard:
    detail = (f"[FaceCardFallback] slot={ui_slot} score={match.score} margin={match.margin} "
              f"template={match.template or '-'} reason={match.reason}")
    try:
        card = _detect_card(context, img, ui_slot)
    except Exception as exc:
        mfaalog.diagnostic(f"{detail} ocr_error={type(exc).__name__}")
        raise
    mfaalog.diagnostic(f"{detail} ocr_color={card.color.value} ocr_confidence={card.confidence.value}")
    return card


def _detect_card(context, img, ui_slot: int) -> CommandCard:
    # 国服卡牌文字为中文，日服为英文；只接受完整卡色词，不猜测 OCR 噪声。
    node = config.CARD_NODE.format(ui_slot=ui_slot)
    r = _reco(context, node, img)
    if not r or not r.hit or not r.best_result:
        return CommandCard(ui_slot, CardColor.UNKNOWN, None, Confidence(0.0, "ocr"))
    text = getattr(r.best_result, "text", "") or ""
    score = getattr(r.best_result, "score", 1.0) or 1.0
    color = _CARD_TEXT_MAP.get(text.strip().casefold())
    if color is None:
        return CommandCard(ui_slot, CardColor.UNKNOWN, None, Confidence(0.0, "ocr"))
    return CommandCard(ui_slot, color, owner_slot=None, confidence=Confidence(float(score), "ocr"))


def _read_crit_percents(context, img, cards: Tuple[CommandCard, ...]) -> Tuple[CommandCard, ...]:
    # 暴击率仅用于同一前排从者的同色面卡，省去其余卡牌的 OCR。
    eligible = [card for card in cards if card.can_attack
                and card.owner_slot is not None and card.color is not CardColor.UNKNOWN]
    counts = Counter((card.owner_slot, card.owner_servant_id, card.color) for card in eligible)
    percents = {
        card.ui_slot: _detect_crit_percent(context, img, card.ui_slot) for card in eligible
        if counts[card.owner_slot, card.owner_servant_id, card.color] > 1
    }
    return tuple(replace(card, crit_percent=percents[card.ui_slot])
                 if card.ui_slot in percents else card for card in cards)


def _detect_crit_percent(context, img, ui_slot: int) -> int | None:
    if hasattr(img, "to_numpy"):
        img = img.to_numpy()
    shape = getattr(img, "shape", ())
    if len(shape) != 3 or shape[2] not in (3, 4) or ui_slot not in range(1, 6):
        return None
    if not shape[0] or shape[0] * 16 != shape[1] * 9:
        return None
    if shape[2] == 4:
        img = img[:, :, :3].copy()
    if shape[:2] != (720, 1280):
        import cv2
        img = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_AREA)
    star = config.FACE_CRIT_STAR_NODE
    slot_x = config.FACE_CRIT_STAR_X[ui_slot - 1]
    badge = context.run_recognition(star, img, {
        star: {"recognition": {"param": {"roi": [slot_x - 30, 329, 61, 102]}}},
    })
    if badge is None:
        return None
    if not badge.hit:
        # Zero hides the star. A blank transition or a near-match isn't evidence of zero.
        area = img[395:535, (ui_slot-1)*256+50:(ui_slot-1)*256+205]
        badge_area = img[329:431, slot_x - 30:slot_x + 31]
        if area.std() < 15 or badge_area.std() < 10 or any(
                h.score >= .50 for h in (getattr(badge, "all_results", None) or ())):
            return None
        return 0
    if not badge.best_result or not .60 <= badge.best_result.score <= 1:
        return None
    x, y, w, h = badge.box
    x += w // 2 + 16
    y += h // 2 - 28
    width, height = 106, 47
    if x < 10 or y < 0 or x + 108 > img.shape[1] or y + height > img.shape[0]:
        return None
    strip = img[y:y + height, x:x + width]
    low = strip.min(axis=2)
    # 金色滚动数字即使恰好经过整十，也不能作为最终暴击率。
    if ((low > 155) & (strip.max(axis=2) - low < 34)).sum() < 200:
        return None

    node = config.FACE_CRIT_PERCENT_NODE
    observed = None
    values = []
    strong_reads = 0
    for dx, dy, w, h in ((0, 0, width, height), (-10, 0, 116, 42), (-7, 1, 115, 41)):
        result = context.run_recognition(node, img, {
            node: {"recognition": {"param": {"roi": [x+dx, y+dy, w, h]}}},
        })
        if not result or not result.hit or not result.best_result:
            continue
        text = result.best_result.text
        match = re.fullmatch(r"([1-9]0|100)%", text)
        if not match:
            continue
        value = int(match[1])
        if observed is not None and value != observed:
            return None
        observed = value
        if dx == 0 and badge.best_result.score >= .80:
            return value
        score = getattr(result.best_result, "score", 0)
        if score >= .93:
            values.append(value)
        # A weaker star needs corroboration. Two high-confidence crops already
        # agree, so the third, almost identical crop would add no new evidence.
        if score >= .99:
            strong_reads += 1
            if strong_reads == 2:
                return value
    if len(values) >= 2:
        return values[0]
    # A small star glint can split "10%" into "1.0%". Never strip punctuation
    # to guess the number. Re-read two contrast renderings of this exact crop.
    if low.std() < 30:
        return None
    import cv2
    import numpy as np
    for floor in (90, 110):
        plane = np.clip((low.astype(np.int16) - floor) * 2, 0, 255).astype(np.uint8)
        # At 720p a bright portrait edge can protrude into the gap below the
        # last two digits. Suppress just that gap on the retry, never the text.
        plane[36:, 38:46] = 0
        crop = cv2.cvtColor(cv2.resize(plane, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC),
                            cv2.COLOR_GRAY2BGR)
        retry = context.run_recognition(node, crop, {
            node: {"recognition": {"param": {"roi": [0, 0, width*2, height*2]}}},
        })
        if not retry or not retry.hit or not retry.best_result or retry.best_result.score < .95:
            return None
        match = re.fullmatch(r"([1-9]0|100)%", retry.best_result.text)
        if not match or (observed is not None and int(match[1]) != observed):
            return None
        observed = int(match[1])
        values.append(observed)
    return values[0]


def _detect_np(context, img, servant_slot: int, owner=None) -> Optional[NpCard]:
    if (getattr(owner, "authoritative", False) is True
            or (getattr(owner, "visual_present", False) is True
                and owner.confidence.source == "composed_card")):
        # A complete candidate set can prove absence. Background OCR or a
        # border fragment must not override a negative composed-card match.
        if not owner.visual_present:
            return None
        blocked = _reco(context, config.NP_BLOCKED_NODE.format(servant_slot=servant_slot), img)
        is_blocked = bool(blocked and blocked.hit)
        return NpCard(
            servant_slot, owner.confidence, available=not is_blocked,
            blocked_reason="sealed_or_cannot_act" if is_blocked else "",
            owner_servant_id=owner.servant_id,
            owner_confidence=owner.confidence,
            owner_template=owner.matched_template,
            color=getattr(owner, "color", None),
        )
    owner_matches = bool(owner and getattr(owner, "visual_present", True)
                         and owner.owner_slot == servant_slot
                         and owner.best_score >= config.MIN_NP_CONFIDENCE)
    blocked = _reco(context, config.NP_BLOCKED_NODE.format(servant_slot=servant_slot), img)
    is_blocked = bool(blocked and blocked.hit)
    if not (owner_matches or is_blocked):
        # CN palace scenery was read as CE with a coincidental frame-edge hit.
        # Arbitrary text/borders cannot prove an NP exists without card identity.
        return None

    # Availability comes only from the visible card and its restriction overlay.
    score = max(
        owner.best_score if owner_matches else 0.0,
        1.0 if is_blocked else 0.0,
    )
    return NpCard(
        servant_slot,
        Confidence(score, "np_card_visual"),
        available=not is_blocked,
        blocked_reason="sealed_or_cannot_act" if is_blocked else "",
        owner_servant_id=owner.servant_id if owner and owner.owner_slot == servant_slot else None,
        owner_confidence=owner.confidence if owner and owner.owner_slot == servant_slot else Confidence(0.0),
        owner_template=owner.matched_template if owner and owner.owner_slot == servant_slot else "",
    )


def _detect_enemies(context, img, *, slots: Sequence[int] | None = None) -> Tuple[EnemyState, ...]:
    out: List[EnemyState] = []
    # 常规点名不检查特殊阵型。确认职阶后只读指定部位，不把已消失的角映射到其他血条。
    if slots is None or any(slot in OLGA_TARGETS for slot in slots):
        crest = _reco(context, "战斗_奥尔加玛丽职阶", img)
        if crest and crest.hit:
            for slot, name in OLGA_TARGETS.items():
                if slots is not None and slot not in slots:
                    continue
                gauge = _reco(context, f"战斗_{name}", img)
                if gauge and gauge.hit:
                    target = _reco(context, f"战斗_{name}_选中", img)
                    out.append(EnemyState(slot, True, bool(target and target.hit),
                                          Confidence(gauge.best_result.score, "hud")))
            return tuple(out)
        if slots is not None and all(slot in OLGA_TARGETS for slot in slots):
            return ()

    # 同帧查完两排再筛目标，即使目标所在排已空，也不能退回单排坐标。
    double_row_scores = {}
    for node in config.DOUBLE_ROW_ENEMY_GAUGE_NODES:
        gauges = _reco(context, node, img)
        if not gauges or not gauges.hit:
            continue
        for match in gauges.filtered_results:
            mx, my, _, _ = match.box
            for slot, (x, y) in zip(REGULAR_ENEMY_SLOTS, config.DOUBLE_ROW_ENEMY_GAUGE_POINTS):
                if abs(mx - x) <= 5 and abs(my - y) <= 5:
                    double_row_scores[slot] = max(double_row_scores.get(slot, 0.0), match.score)
    if double_row_scores:
        for slot in REGULAR_ENEMY_SLOTS:
            if slot not in double_row_scores or (slots is not None and slot not in slots):
                continue
            target = _reco(context, config.DOUBLE_ROW_ENEMY_TARGET_NODE.format(slot=slot), img)
            out.append(EnemyState(slot, True, bool(target and target.hit),
                                  Confidence(double_row_scores[slot], "hud"), double_row=True))
        return tuple(out)

    for slot in config.SINGLE_ROW_ENEMY_SLOTS:
        if slots is not None and slot not in slots:
            continue
        alive_r = _reco(context, config.ENEMY_NODE.format(slot=slot), img)
        alive = bool(alive_r and alive_r.hit)
        if not alive:
            continue
        target_r = _reco(context, config.ENEMY_TARGET_NODE.format(slot=slot), img)
        targeted = bool(target_r and target_r.hit)
        score = getattr(getattr(alive_r, "best_result", None), "score", 1.0) or 1.0
        out.append(EnemyState(slot, True, targeted, Confidence(float(score), "ocr")))
    return tuple(out)


def _count(reco) -> int:
    if not (reco and reco.hit):
        return 0
    best = getattr(reco, "best_result", None)
    return int(getattr(best, "count", 0) or 0)


def _detect_servants(context, img, candidate_servant_ids=(), *, recognizer=None,
                     read_skill_cooldowns: bool = True) -> Tuple[ServantState, ...]:
    """有编队候选时先确认头像；无候选时仅按前排位置检测技能 CD。

    无候选路径暂不判断空位，身份保持未知，不作为攻略身份校验的证据。
    有候选时仍仅搜索已确认编队（含候补），头像未匹配则跳过该位置。
    技能按钮命中 CD 数字模板则不可用，否则可用。明确执行计划时可跳过 CD，
    沿用计划技能可用状态；头像识别和空位过滤仍然执行。
    """
    out: List[ServantState] = []
    if not any(candidate_servant_ids):
        return tuple(
            ServantState(slot, (_detect_servant_skills(context, img, slot) if read_skill_cooldowns
                                else _planned_skills()),
                         Confidence(0.0, "identity:unknown"))
            for slot in config.FRONTLINE_SLOTS
        )
    recognizer = recognizer or FrontlineServantRecognizer.from_context(context)
    for identity in recognizer.detect(img, candidate_servant_ids):
        if identity.servant_id is None or getattr(identity, "visible_top", 35) != 35:
            mfaalog.diagnostic(f"[HUDIdentity] slot={identity.slot} id={identity.servant_id or 'unknown'} "
                         f"score={identity.confidence.value:.4f} margin={identity.margin:.4f} "
                         f"crop_top={getattr(identity, 'visible_top', 35)} template={identity.matched_template}")
        if identity.servant_id is None:
            continue
        out.append(servant_state_from_identity(
            context, img, identity, read_skill_cooldowns=read_skill_cooldowns,
        ))
    return tuple(out)


def servant_state_from_identity(context, img, identity: FrontlineIdentity, *,
                                read_skill_cooldowns: bool,
                                skills: Tuple[SkillState, SkillState, SkillState] | None = None) -> ServantState:
    if skills is None:
        skills = (_detect_servant_skills(context, img, identity.slot)
                  if read_skill_cooldowns else _planned_skills())
    return ServantState(identity.slot, skills, identity.confidence, identity.servant_id,
                        has_attack_np=servant_has_attack_np(identity.servant_id))


def _planned_skills() -> Tuple[SkillState, SkillState, SkillState]:
    """计划明确指定何时释放技能；此状态来自计划，不代表识别到了无冷却。"""
    return (SkillState(True, Confidence(1.0, "plan:skip_cd")),) * 3


_UNREAD_SKILL = SkillState(None, Confidence(0.0, "policy:unread"))


def read_skill_cooldowns(context, img, state: BattleState, *,
                         auto_policy: SkillPolicy | None = None) -> BattleState:
    """按最终前排顺序补读同帧 CD。阶段策略不传自动施法策略，仍读取所有技能。"""
    if state.scene is not Scene.MAIN_BATTLE:
        return state
    servants = []
    selected = 0
    for servant in state.servants:
        skills = _detect_servant_skills(context, img, servant.slot, auto_policy=auto_policy, selected=selected)
        servants.append(replace(servant, skills=skills))
        selected += sum(skill.available is True for skill in skills)
    # RuleDecider 在无固定回合时只生成从者技能。未读的技能保持原序号和未知状态。
    master_skills = _detect_master_skills(context, img) if auto_policy is None else (_UNREAD_SKILL,) * 3
    unknown = [name for name in state.unknown_fields
               if not (name.startswith(("servant[", "master_skill[")) and name.endswith(".available"))]
    for servant in servants:
        unknown.extend(f"servant[{servant.slot}].skill[{index}].available"
                       for index, skill in enumerate(servant.skills, 1) if skill.available is None)
    unknown.extend(f"master_skill[{index}].available"
                   for index, skill in enumerate(master_skills, 1) if skill.available is None)
    return replace(state, servants=tuple(servants), master_skills=master_skills,
                   unknown_fields=tuple(unknown))


def _detect_servant_skills(context, img, slot: int, *, auto_policy: SkillPolicy | None = None,
                           selected: int = 0) -> Tuple[SkillState, SkillState, SkillState]:
    skills: List[SkillState] = []
    for idx in range(1, 4):
        if auto_policy is not None and not auto_policy.allows_auto_skill(slot, idx, selected):
            skills.append(_UNREAD_SKILL)
            continue
        cd_node = config.SERVANT_SKILL_CD_NODE.format(servant_slot=slot, skill_index=idx)
        cd_result = _reco(context, cd_node, img)
        if cd_result and cd_result.hit:
            score = getattr(getattr(cd_result, "best_result", None), "score", 1.0) or 1.0
            skills.append(SkillState(False, Confidence(float(score), "template:cd")))
        else:
            skills.append(SkillState(True, Confidence(1.0, "template:no_cd")))
            selected += 1
    return tuple(skills)


def _detect_master_skills(context, img) -> Tuple[SkillState, ...]:
    """检测御主技能 1..3 的可用性。

    识别逻辑与从者技能一致：TemplateMatch 命中 CD 数字模板 → 不可用；
    否则可用。御主技能菜单默认收起，CD 数字在展开前不可见；感知层
    仅在 MAIN_BATTLE 场景下检测，此时菜单可能收起，CD 节点 ROI 区域
    无数字 → 不命中 → 判定为可用。这是保守行为：若技能实际在冷却但
    菜单收起，会误判为可用，由执行层/安全门兜底。
    """
    out: List[SkillState] = []
    for idx in range(1, 4):
        cd_node = config.MASTER_SKILL_CD_NODE.format(skill_index=idx)
        cd_result = _reco(context, cd_node, img)
        if cd_result and cd_result.hit:
            # 命中 CD 数字模板 → 技能在冷却，不可用。
            score = getattr(getattr(cd_result, "best_result", None), "score", 1.0) or 1.0
            out.append(SkillState(False, Confidence(float(score), "template:cd")))
            continue
        # 未命中任何 CD 数字 → 技能可用。
        out.append(SkillState(True, Confidence(1.0, "template:no_cd")))
    return tuple(out)
