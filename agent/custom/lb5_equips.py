"""Manage the CN raid's owned bond CEs at roster changes, never the middle NP slot."""
from itertools import combinations
import time

from bond_matcher import bond_equip_effects, equip_is_permanent_bond
from lb5 import ALPHA, BONUS_TARGETS, MASH, effective_bond, quest_bonus, support_bonus


def equip_catalog(root, settings, read):
    """Use explicit limit breaks. The scan reports the catalog maximum, not ownership level."""
    cards = settings["cards"]
    if not isinstance(cards, dict) or not 1 <= len(cards) <= 12:
        raise ValueError("请配置 1 至 12 张可管理的羁绊礼装")
    scan = read(root / "config/Inventory/player_equips.json")
    if scan.get("scan_complete") is not True or scan.get("kind") != "equips":
        raise ValueError("请先完成礼装扫描")
    owned = {str(card["id"]) for card in scan["equips"]}
    costs = read(root / "agent/custom/bond_completion_costs.json")["equips"]
    database = read(root / "agent/custom/equip_list.json")["equips"]
    catalog = {}
    for item in database:
        eid = str(item["id"])
        if eid not in cards:
            continue
        if (eid not in owned or eid not in costs or type(cards[eid]) is not bool
                or not equip_is_permanent_bond(item)):
            raise ValueError(f"请核对已持有礼装及满破状态 {eid}")
        equip = bond_equip_effects(item, limit_break=cards[eid])
        bond = equip["bond"]
        if (bond["target"] not in ("all", *BONUS_TARGETS.values())
                or bond["bonus"] <= 0 or not float(bond["bonus"]).is_integer()
                or bond["bonus_type"] == "flat_per_servant" and bond["target"] != "all"):
            raise ValueError(f"此礼装不能用于自动配置 {eid}")
        catalog[eid] = dict(equip, cost=costs[eid], mlb=cards[eid])
    if set(catalog) != set(cards):
        raise ValueError("本地数据库缺少所配置的礼装")
    return catalog


def modifiers(cards, catalog):
    by_target = {value: key for key, value in BONUS_TARGETS.items()}
    by_target.update(all="bonus")
    result = {"bonus": 0}
    flat = 0
    for eid in cards:
        if not eid:
            continue
        bond = catalog[eid]["bond"]
        amount = int(bond["bonus"])
        if bond["bonus_type"] == "flat_per_servant":
            flat += amount
        else:
            key = by_target[bond["target"]]
            result[key] = result.get(key, 0) + amount
    return result, flat


def apply_bonuses(config, inventory, cards, catalog):
    extra, flat = modifiers(cards, catalog)
    rates = support_bonus(extra, config["party"], inventory)
    for member, rate in zip(config["own"], rates):
        member.update(bonus=rate, flat=flat)
    config["rotation"]["low_bonus"] = extra


def assign(current, chosen, catalog):
    """Keep retained cards in place. Fill vacant rewards first, most expensive first."""
    plan = current.copy()
    entering = sorted(chosen - set(current.values()), key=lambda eid: (-catalog[eid]["cost"], eid))
    # A direct replacement never steals a card from a different slot.
    required = [key for key, eid in current.items() if eid and eid not in chosen]
    if len(entering) < len(required):
        return None
    empty = [key for key, eid in current.items() if not eid]
    count = len(entering) - len(required)
    slots = required + sorted(empty, key=lambda key: key[1] != "reward")[:count]
    for key, eid in zip(sorted(slots, key=lambda key: key[1] != "reward"), entering):
        plan[key] = eid
    return plan


def main_cost(plan, catalog):
    return sum(catalog[eid]["cost"] for (_, kind), eid in plan.items() if eid and kind == "main")


def best_layout(config, inventory, row, catalog, current, cost):
    """Enumerate subsets of the allowlist, not all permutations of five or more positions."""
    used, limit = cost
    base = used - main_cost(current, catalog)
    if not 0 <= base <= used <= limit:
        raise ValueError("队伍 COST 与识别的礼装不符")
    old = [eid for eid in current.values() if eid]
    if len(set(old)) != len(old):
        raise ValueError("检测到重复礼装，无法确认每张的满破状态")
    support = quest_bonus(row, config["party"], inventory)
    own = [dict(m) for m in config["own"]]
    trial = {"party": config["party"], "rotation": {}, "own": own}
    best = None
    for count in range(len(old), min(len(catalog), len(current)) + 1):
        for chosen in combinations(catalog, count):
            plan = assign(current, set(chosen), catalog)
            if plan is None or base + main_cost(plan, catalog) > limit:
                continue
            apply_bonuses(trial, inventory, chosen, catalog)
            amount = sum(effective_bond(ALPHA, own, support))
            changes = sum(plan[key] != current[key] for key in current)
            value = (amount, -changes)
            if best is None or value > best[0]:
                best = value, plan
    if best is None:
        raise ValueError("没有符合 COST 上限的羁绊礼装方案")
    return best[1]


def prepare_templates(editor, catalog):
    for eid in catalog:
        for kind, directories, templates in (
                ("team", editor.equip_team_dirs, editor.equip_team_templates),
                ("list", editor.equip_list_dirs, editor.equip_list_templates)):
            template = editor._load_equip_template(int(eid), directories, kind)
            if template is None:
                raise RuntimeError(f"缺少礼装模板 {eid}/{kind}")
            templates[int(eid)] = template


def match_card(editor, image, roi):
    from formation_action import EQUIP_TEAM_THRESHOLD
    matches = []
    for eid, (_, template) in editor.equip_team_templates.items():
        hit = editor._match_template(image, template, roi)
        if hit and hit[0] >= EQUIP_TEAM_THRESHOLD:
            matches.append(str(eid))
    if len(matches) > 1:
        raise RuntimeError("礼装模板匹配不唯一")
    return matches[0] if matches else None


def read_mains(editor, slots, *, expected=None):
    from formation_action import EQUIP_TEAM_MATCH_ROIS
    # On the confirm screen the three CE types cycle. Only the normal phase
    # can be compared to the fixed slots shown in the formation editor.
    previous = None
    for _ in range(32 if expected is not None else 4):
        image = editor._shot()
        if image is None:
            previous = None
            time.sleep(0.25)
            continue
        result = {}
        for slot in slots:
            eid = match_card(editor, image, EQUIP_TEAM_MATCH_ROIS[slot])
            if eid or editor._is_empty_equip_slot(image, slot):
                result[slot, "main"] = eid
        if len(result) == len(slots) and result == previous and (expected is None or result == expected):
            return result
        previous = result
        time.sleep(0.25)
    if expected is not None:
        raise RuntimeError("队伍确认页礼装与编辑结果不一致")
    missing = [s + 1 for s in slots if (s, "main") not in (previous or {})]
    raise RuntimeError(f"普通礼装与管理清单不符，请检查第 {missing} 位")


def read_popup(editor, main):
    """The CN popup shows main / bond effect / reward. Never touch its middle card."""
    previous = None
    for _ in range(4):
        image = editor._shot()
        if image is not None and editor._equip_entry_state(image) == "grand":
            left = match_card(editor, image, (264, 235, 240, 145))
            right = match_card(editor, image, (764, 235, 240, 145))
            if left == main and right and previous == (left, right):
                return right
            previous = left, right
        time.sleep(0.25)
    raise RuntimeError("冠位通常礼装或报酬礼装未能连续确认")


def open_slot(editor, slot, state, check_stop):
    check_stop()
    if not editor._confirmed_now(editor._in_formation_edit):
        raise RuntimeError("未确认礼装编辑页")
    editor.controller.post_click(*editor._equip_slot_center(slot)).wait()
    if editor._wait_for_equip_entry_state(8) != state:
        raise RuntimeError(f"第 {slot + 1} 位的冠位设置与实机不符")


def read_layout(editor, config, check_stop):
    grand = config["rotation"]["equipment"]["grand"]
    slots = [i for i, sid in enumerate(config["party"]) if sid != "support"]
    current = read_mains(editor, slots)
    for i in slots:
        if config["party"][i] not in grand:
            continue
        open_slot(editor, i, "grand", check_stop)
        current[i, "reward"] = read_popup(editor, current[i, "main"])
        if not editor._close_grand_equip_popup("自动编队-关闭冠位礼装弹窗"):
            raise RuntimeError("冠位礼装检查后未回到编辑页")
    return current


def scroll_equips(editor, check_stop):
    """Retry a lost swipe once, only if the same selection list is still visible."""
    from bond_completion_action import LIST_ROI

    def list_sample():
        image = editor._shot()
        if image is None or editor._equip_entry_state(image) != "select":
            raise RuntimeError("未确认礼装选择页，停止翻页")
        x, y, w, h = LIST_ROI
        return image[y:y + h:8, x:x + w:8].tobytes()

    before = list_sample()
    action = "羁绊补齐-礼装列表下滑查找"
    check_stop()
    if editor._run_pipeline(action):
        return
    # ADB may lose the acknowledgement after the list has already moved.
    time.sleep(0.6)
    after = list_sample()
    time.sleep(0.35)
    if after != list_sample():
        raise RuntimeError("礼装列表仍在变化，停止翻页")
    if before == after:
        check_stop()
        if not editor._run_pipeline(action):
            raise RuntimeError("礼装列表翻页重试失败")


def pick_card(editor, item, check_stop):
    from bond_completion_action import LIST_MATCH_THRESHOLD, MAX_EQUIP_SWIPES
    if not editor._run_pipeline("自动编队-确认礼装选择界面"):
        raise RuntimeError("未进入礼装选择页")
    if not editor._filter_equip_list(item, item["mlb"]):
        raise RuntimeError("礼装筛选失败")
    if not editor._run_pipeline("羁绊补齐-礼装列表复位顶部"):
        raise RuntimeError("未定位到礼装列表顶部")
    for attempt in range(MAX_EQUIP_SWIPES + 1):
        check_stop()
        hit = editor._stable_equip_match(item)
        if hit and hit[0] >= LIST_MATCH_THRESHOLD:
            editor.controller.post_click(*hit[1]).wait()
            time.sleep(0.4)
            confirm = editor._wait_for_template_match(editor.equip_confirm_marker, 0.80, 5)
            if not confirm or confirm[0] < 0.80:
                raise RuntimeError("未识别到礼装决定按钮")
            check_stop()
            editor.controller.post_click(*confirm[1]).wait()
            time.sleep(0.8)
            return
        if attempt < MAX_EQUIP_SWIPES:
            scroll_equips(editor, check_stop)
    raise RuntimeError(f"未找到指定羁绊礼装 {item['name']}")


def replace_card(editor, current, key, item, check_stop):
    slot, kind = key
    grand = (slot, "reward") in current
    open_slot(editor, slot, "grand" if grand else "select", check_stop)
    if grand:
        if read_popup(editor, current[slot, "main"]) != current[slot, "reward"]:
            raise RuntimeError("冠位礼装已变动")
        check_stop()
        editor.controller.post_click(889 if kind == "reward" else 389, 310).wait()
        # The previous popup can remain visible during the transition.
        if not editor._wait_for(lambda: editor._equip_entry_state() == "select", 8):
            raise RuntimeError("未从冠位弹窗进入礼装选择页")
    pick_card(editor, item, check_stop)
    if grand:
        main = current[slot, "main"] if kind == "reward" else str(item["id"])
        reward = str(item["id"]) if kind == "reward" else current[slot, "reward"]
        if not editor._wait_for(lambda: editor._equip_entry_state() == "grand", 6):
            raise RuntimeError("选卡后未回到冠位弹窗")
        if read_popup(editor, main) != reward:
            raise RuntimeError("冠位礼装与预期不符")
        check_stop()
        editor.controller.post_click(838, 565).wait()
        time.sleep(0.7)
    if not editor._wait_for(editor._in_formation_edit, 6):
        raise RuntimeError("礼装选择后未回到编辑页")
    if kind == "main" and not editor._equip_matches_slot_stable(slot, int(item["id"]))[0]:
        raise RuntimeError("通常礼装与预期不符")


def optimize(editor, config, inventory, row, catalog, servant_costs, check_stop):
    prepare_templates(editor, catalog)
    editor.equip_list_view_prepared = False
    current = read_layout(editor, config, check_stop)
    used, limit = editor._cost()
    print("识别羁绊礼装", current, f"COST {used}/{limit}", flush=True)
    # This raid locks Mash to Paladin. The shared Shielder catalog entry costs 0.
    base = sum(16 if sid == MASH else servant_costs[sid]
               for sid in config["party"] if sid != "support")
    if base + main_cost(current, catalog) != used:
        raise RuntimeError("从者与通常礼装 COST 之和与实机不符，请检查未识别的礼装")
    plan = best_layout(config, inventory, row, catalog, current, (used, limit))

    def delta(key):
        if key[1] == "reward":
            return 0
        prior = catalog[current[key]]["cost"] if current[key] else 0
        return catalog[plan[key]]["cost"] - prior

    changes = [key for key in plan if current[key] != plan[key]]
    for key in sorted(changes, key=delta):
        used += delta(key)
        item = catalog[plan[key]]
        print(f"第 {key[0]+1} 位 {key[1]} 换入 {item['name']}", flush=True)
        replace_card(editor, current, key, item, check_stop)
        current[key] = plan[key]
        if editor._cost() != (used, limit) or used > limit:
            raise RuntimeError("更换礼装后的 COST 不符合预期")
    if changes and read_layout(editor, config, check_stop) != plan:
        raise RuntimeError("重新检查普通礼装和报酬礼装失败")
    editor._layout()
    return plan
