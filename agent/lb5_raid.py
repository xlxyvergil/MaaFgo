"""Headless launcher for a calibrated CN Lostbelt-No.5 raid on a 1280x720 device."""
import argparse
import json
import os
import re
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.controller import AdbController
from maa.define import MaaAdbInputMethodEnum, MaaAdbScreencapMethodEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import Toolkit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from inventory_lock import inventory_lock
from lb5 import (ALPHA, ENKIDU, QUESTS, SANTA, TYPHON, buffer_id, check_rotation,
                 replacements, strategies, valid_party)
from raid_score import choose, record

CONFIG = ROOT / "config/lb5.json"
STOP = ROOT / "config/lb5.stop"

GOLD = {
    "全局-苹果接续-列表": {"recognition": {"type": "OCR", "param": {
        "roi": [528, 33, 220, 39], "expected": "^行动力回复$"}}},
    "全局-战前吃体力": {"next": ["全局-苹果接续-执行"]},
    "全局-苹果接续-执行": {"attach": {"preferred": "custom", "slot1": "gold",
                         "slot2": "none", "slot3": "none", "slot4": "none", "maximize": False}}
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def connect(adb, address):
    os.chdir(ROOT)
    cv2.setNumThreads(2)
    Library.open(ROOT / "maafw")
    Toolkit.init_option(str(ROOT / "debug"))
    Tasker.set_save_draw(False)
    Tasker.set_debug_mode(False)
    Tasker.set_reco_image_cache_limit(8)
    resource = Resource()
    resource.use_cpu()
    tasker = Tasker()
    AgentServer.register_custom_action = staticmethod(resource.register_custom_action)
    AgentServer.register_custom_recognition = staticmethod(resource.register_custom_recognition)
    AgentServer.add_tasker_sink = staticmethod(tasker.add_sink)
    AgentServer.add_context_sink = staticmethod(tasker.add_context_sink)
    import apple_refill_action
    import auto_battle_action
    import formation_action
    import support_action

    device = AdbController(adb, address, MaaAdbScreencapMethodEnum.Encode,
                           MaaAdbInputMethodEnum.AdbShell)
    if not device.post_connection().wait().succeeded:
        raise RuntimeError("ADB 连接失败")
    for pack in ("base", "cn"):
        if not resource.post_bundle(str(ROOT / "resource" / pack)).wait().succeeded:
            raise RuntimeError(f"未能载入资源 {pack}")
    if not tasker.bind(resource, device):
        raise RuntimeError("MaaFramework 绑定失败")
    return tasker, device, resource


def screenshot(device):
    if not device.post_screencap().wait().succeeded:
        raise RuntimeError("截图失败")
    image = device.cached_image
    if image.shape != (720, 1280, 3):
        raise RuntimeError("仅适配 1280×720")
    return image


def formation(image):
    from formation_action import FormationCalibration, FormationIdentityReader
    node = read(ROOT / "resource/base/pipeline/自动编队.json")["编队身份-采集"]
    calibration = FormationCalibration.parse(node["attach"]["calibration"])
    roots = [str(ROOT / "resource" / pack / "image") for pack in ("cn", "base")]
    reader = FormationIdentityReader(roots, calibration, defer_identity=True)
    return [(member.servant_id, member.is_support) for member in reader.read_frame(image)]


def template(image, name, rect, threshold=0.83, green_mask=False):
    from support_action import _imread
    x, y, w, h = rect
    for pack in ("cn", "base"):
        path = ROOT / "resource" / pack / "image" / name
        if path.is_file():
            ref = _imread(str(path))
            mask = None
            if green_mask:
                mask = cv2.bitwise_not(cv2.inRange(ref, (0, 255, 0), (0, 255, 0)))
            scores = cv2.matchTemplate(image[y:y+h, x:x+w], ref, cv2.TM_CCOEFF_NORMED,
                                       mask=mask)
            if np.any(np.isfinite(scores) & (scores > threshold)):
                return True
    return False


def label(image, x, y, w, h):
    from support_action import SupportAction
    gray = cv2.cvtColor(image[y:y+h, x:x+w], cv2.COLOR_BGR2GRAY)
    return (SupportAction._ocr_run(gray, 3) or "").replace(" ", "")


def lb5_map(image):
    return label(image, 245, 470, 216, 35) == "Lostbelt-No.5"


def quest_list(image):
    # Only the alpha row at the bottom of LB5. A matching title on its own
    # is ambiguous because the first five quests have the same name.
    return (image[551:563, 1251:1262].mean() > 196
            and image[103:115, 1251:1262].mean() < 100
            and lb5_map(image)
            and label(image, 772, 176, 205, 39) == "麦哲伦·星路追忆战α"
            and label(image, 1101, 188, 90, 29).startswith("等级120")
            and label(image, 782, 251, 76, 37) == "AP40"
            and label(image, 930, 226, 129, 36) == "击破次数")


def check_prebattle_stop():
    if STOP.exists():
        raise InterruptedError("收到停止请求，已在出击前停止")


def open_alpha(device):
    image = wait_for(device, lb5_map, 25)
    for _ in range(3):
        if quest_list(image):
            break
        if not device.post_swipe(898, 584, 898, 126, 370).wait().succeeded:
            raise RuntimeError("滑动关卡列表失败")
        time.sleep(1)
        image = wait_for(device, lb5_map, 4)
    image = wait_for(device, quest_list, 6)
    if not quest_list(screenshot(device)):
        raise RuntimeError("α 关卡二次确认失败")
    count = label(image, 954, 251, 95, 45)
    print("Lostbelt-No.5 追忆战α 120★★★ 击破次数", count, flush=True)
    check_prebattle_stop()
    click(device, 882, 215, 0.85)


def wait_support(tasker, device, allow_gold):
    def refill_page(image):
        return (label(image, 528, 33, 220, 39) == "行动力回复"
                and template(image, "apple_gold.png", (275, 80, 200, 520)))

    image = wait_for(device, lambda im: support_page(im) or refill_page(im), 20)
    if refill_page(image):
        if not allow_gold or not refill_page(screenshot(device)):
            raise RuntimeError("AP 不足，未确认补充")
        check_prebattle_stop()
        if not tasker.post_task("全局-战前吃体力", GOLD).wait().succeeded:
            raise RuntimeError("黄金果实不足或确认失败")
        print("已执行单枚黄金果实回复", flush=True)
        image = wait_for(device, lambda im: support_page(im) or quest_list(im), 20)
        if quest_list(image):
            open_alpha(device)
    wait_for(device, lambda im: support_page(im)
             and label(im, 170, 35, 97, 45).startswith("等级120"), 18)


def support_page(image):
    return template(image, "助战选择界面标记.png", (915, 0, 365, 90))


def pixels(crop, low, high):
    return cv2.countNonZero(cv2.inRange(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV), low, high))


def rows(image):
    """Locate rows directly from the CN button, without a detector session."""
    import support_action as s
    if not support_page(image):
        return []
    reader = s.SupportAction()
    reader._grand_header = s._imread(s._image_dir("base", "support") + "/冠位概念礼装.png")
    ref = s._imread(s._image_dir("cn", "support") + "/助战编入确认.png")
    scores = cv2.matchTemplate(image[:, 1060:1210], ref, cv2.TM_CCOEFF_NORMED)
    faces = reader._get_servant_map()[ENKIDU]["images"]
    result = []
    while True:
        _, score, _, (x, y) = cv2.minMaxLoc(scores)
        if score < 0.84:
            break
        scores[max(0, y-30):y+31] = 0
        bx, by = x + 1060 - s.REF_BASE[0], y - s.REF_BASE[1]
        # The row can settle a few pixels under the header. Require the
        # level crop and the bottom of the skill icons to remain visible.
        if by + s.LEVEL_ROI[1] < 174 or by + 180 > 710 or abs(bx - 39) > 5:
            continue
        if not reader._is_grand_row(image, bx, by):
            continue
        if not reader._match_servant(image, s._image_dir("base", "servant_face"),
                                     bx, by, faces, "grand"):
            continue
        if reader._match_view(image, bx, by, s._image_dir("cn", "skill")) != "active":
            continue

        def crop(*rect):
            return s._roi(image, bx, by, *rect)

        np_level = reader._read_np_level(image, s._image_dir("cn", "nplevel"), bx, by)
        level = reader._ocr_level_text(crop(*s.LEVEL_ROI))
        skills = [int(reader._ocr_skill_text(crop(*r)) or 0) for r in s.SKILL_ACTIVE]
        red = pixels(crop(409, 126, 21, 28), (0, 155, 95), (10, 255, 255))
        arrow = pixels(crop(732, 130, 27, 24), (11, 150, 186), (37, 255, 255))
        third = pixels(crop(913, 161, 17, 19), (11, 150, 186), (37, 255, 255))
        black_grail = reader._match_ce(image, s._image_dir("base", "lizhuang"), bx, by,
                                      "黑之圣杯.png", s.CE_ANCHOR_GRAND[0], "满破")
        score_text = label(image, bx + 965, by + 151, 82, 32)
        class_score, _, grand_score = score_text.partition("/")

        def number(value):
            value = value.removeprefix("+")
            return int(value) if value.isdecimal() and len(value) <= 2 else 0

        bonus = 0
        targeted = {"bride": 0, "costume": 0}
        for anchor in s.CE_ANCHOR_GRAND:
            for ce, percent in (("迦勒底午茶时光", 15), ("迦勒底午餐时光", 10),
                                ("名侦探芙尔摩斯", 5), ("无雪之夜过后", 5)):
                if reader._match_ce(image, s._image_dir("base", "lizhuang"), bx, by,
                                    ce + ".png", anchor, "满破"):
                    bonus += percent
                    break
            else:
                for ce, kind in (("献给幸福的新娘", "bride"), ("至诚的一针", "costume")):
                    if reader._match_ce(image, s._image_dir("base", "lizhuang"), bx, by,
                                        ce + ".png", anchor, "满破"):
                        targeted[kind] += 20
                        break
        result.append(dict(id=ENKIDU, np=np_level or 0, level=level or 0, skills=skills,
                           grand=True, **targeted, np_ready=red > 105 and arrow > 58,
                           upgraded_charge=third > 15, bonus=bonus, y=by,
                           grail=black_grail, class_score=number(class_score),
                           grand_score=number(grand_score),
                           battery=reader._match_bond(image, bx, by, "50np"),
                           friend=pixels(crop(1080, 130, 54, 47),
                                         (32, 50, 60), (85, 255, 255)) > 400))
    return result


def click(device, x, y, delay=0.45):
    if not device.post_click(x, y).wait().succeeded:
        raise RuntimeError("点击失败")
    time.sleep(delay)


def wait_for(device, check, seconds=12):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        image = screenshot(device)
        if check(image):
            return image
        time.sleep(0.22)
    raise RuntimeError(f"等待 {check.__name__} 超时")


def load_party():
    config = read(CONFIG)
    box = read(ROOT / "config/Inventory/player_servants.json")
    inventory = {v["id"]: set(v.get("bond", {}).get("tags", [])) for v in box["servants"]}
    if not valid_party(config, inventory):
        raise ValueError("请检查 α 编队、技能、五名自有从者的羁绊余量和本地库存")
    check_rotation(config, inventory)
    return config, inventory


def search(tasker, device, party, history, refreshes):
    config, inventory = party
    options = replacements(config, inventory) or [config]
    start = time.monotonic()
    wait_for(device, support_page)
    click(device, 297, 130, 0.65)
    for attempt in range(refreshes + 1):
        if STOP.exists():
            raise InterruptedError("已在助战页停止")
        if attempt:
            if not tasker.post_task("助战刷新").wait().succeeded:
                raise RuntimeError("助战刷新失败")
            time.sleep(0.45)
        previous = None
        for page in range(6):
            image = wait_for(device, support_page)
            candidates = []
            for row in rows(image):
                print(f"枪阶 {attempt+1}/{page+1}", row, flush=True)
                for option in options:
                    for plan in strategies(row, option, inventory):
                        plan["config"] = option
                        candidates.append(plan)
            selected = choose(candidates, history, time.monotonic() - start,
                              bond_first=config.get("bond_first") is True)
            if selected:
                target = selected["row"]
                confirmed = rows(screenshot(device))
                if target not in confirmed:
                    # A list can coast a few pixels before coming to rest.
                    time.sleep(0.25)
                    fresh = rows(screenshot(device))
                    for row in confirmed:
                        if row in fresh and abs(row["y"] - target["y"]) < 25 and (
                                {**row, "y": target["y"]} == target):
                            target = row
                            break
                    confirmed = fresh
                if target in confirmed:
                    check_prebattle_stop()
                    print("确认", selected["key"], flush=True)
                    click(device, 630, target["y"] + 104, 0.85)
                    return selected
                print("复核未通过，跳过")
            marker = image[175:705, 1247:1263].mean(axis=(1, 2))
            if previous is not None and np.abs(previous - marker).mean() < 2:
                break
            previous = marker
            if page < 5:
                if not device.post_swipe(731, 633, 731, 321, 610).wait().succeeded:
                    raise RuntimeError("助战翻页失败")
                time.sleep(0.62)
    raise RuntimeError("刷新上限内未找到能按计划开宝具的高宝冠位恩奇都")


def party_page(image):
    return template(image, "battle/开始任务.png", (1020, 600, 260, 120))


def verify_party(image, config):
    expected = [(ENKIDU if v == "support" else v, v == "support") for v in config["party"]]
    actual = formation(image)
    if actual != expected:
        raise RuntimeError(f"队伍与配置不一致 {actual}")


def opening_transition(image):
    """Identify known MuMu transition frames before the No.5 title."""
    peak = image.max()
    if peak <= 3:
        return "black"
    if peak < 135 and image[320:400:8, ::8].mean() < 3:
        # The dark vortex has a blue upper centre and two green lower corners.
        blue, green, red = image[75:210:4, 540:740:4].mean(axis=(0, 1))
        corners = image[624::4, (60, 1220)].mean(axis=0)
        if blue > 35 and max(green, red) < 10 and np.all(corners[:, 1] > 8):
            return "vortex"
    if cv2.countNonZero(cv2.inRange(image, (0, 180, 0), (5, 255, 5))) == 1280 * 720:
        return "green"
    # The flash is bright across the middle, cyan in both upper corners
    # and violet above the centre. A white screen alone is ambiguous.
    if (image[320:400:8, 240:1040:8].mean() > 202
            and image[::16, ::16, 0].mean() > 195):
        corners = image[:64:4, (32, 1248)].mean(axis=0)
        blue, green, _ = image[24:88, 596:684].mean(axis=(0, 1))
        if (np.all(corners[:, 1] > corners[:, 2] + 55) and blue > green + 45):
            return "flash"
    # The title can be overexposed or partially drawn. The blue starfield
    # fills the screen, without the warm colours of the HUD or dialog buttons.
    blue, green, red = image[::12, ::12].astype(np.int16).transpose(2, 0, 1)
    blue_sky = (blue > red + 18) & (blue > green)
    warm = (red > blue + 12) | (green > blue + 12)
    if blue_sky.mean() > 0.70 and warm.mean() < 0.01 and blue.std() > 15:
        return "sky"
    return None


def skip_intro(device):
    """Only tap the opening of No.5 before the battle executor takes over."""
    deadline = time.monotonic() + 100
    title_taps = 0
    entry_taps = 0
    dim_frames = 0
    transition_frames = 0
    previous = None
    transition_taps = {"black": 0, "green": 0, "flash": 0, "vortex": 0, "sky": 0}
    while time.monotonic() < deadline:
        image = screenshot(device)
        transition = opening_transition(image)
        if transition:
            dim_frames = 0
            transition_frames = transition_frames + 1 if transition == previous else 1
            previous = transition
            if transition_frames >= 3 and transition_taps[transition] < 2:
                click(device, 1240, 20, 0.5)
                transition_taps[transition] += 1
                transition_frames = 0
            time.sleep(0.35)
            continue
        transition_frames = 0
        if label(image, 50, 11, 184, 37) == "麦哲伦·星路":
            hp = label(image, 550, 26, 163, 48).replace(",", "")
            if hp == str(QUESTS[ALPHA][0]) and "1回合" in label(image, 775, 71, 202, 47):
                click(device, 1240, 20, 0.25)
                entry_taps += 1
                if entry_taps == 3:
                    break
                continue
        elif title_taps < 3:
            title = label(image, 152, 248, 985, 110).lower()
            # In the blue fade the OCR engine also reads the 5 as E.
            has_title = title.endswith(("no.5", "no.e"))
            subtitle = label(image, 165, 364, 948, 108).lower() if has_title else ""
            # During the fade-in MuMu can hold a dark blue partial title.
            # Require both fragments twice before advancing that frame.
            partial = subtitle.startswith("mage")
            dim_frames = dim_frames + 1 if partial else 0
            if dim_frames >= 2 or (title.startswith("cos") and subtitle.endswith("road")):
                click(device, 1240, 20, 0.3)
                title_taps += 1
                continue
        if entry_taps:
            break
        time.sleep(0.32)
    print(f"进场动画点击 标题 {title_taps}，转场 {sum(transition_taps.values())}，"
          f"首回合 {entry_taps}", flush=True)


def run_battle(tasker, resource, selected, config):
    from maa.custom_action import CustomAction
    from battle.core.decider import RuleDecider
    from battle.core.plan_parser import _parse_strategy_profile, _parse_battle_policy
    from battle.core.models import (BattlePlan, TurnPlan, MasterSkillAction,
                                    OrderChangeAction, ServantSkillAction)
    from battle.runtime.runtime import AutoBattleRuntime

    class RaidBattle(CustomAction):
        result = None
        bond_frame = None

        def capture_bond(self, context, image):
            # Native animation acceleration can advance a short bond page
            # before control returns. Keep just its latest readable frame.
            if bond_page(image) and (bond_max(image) or bond_gains(image)):
                self.bond_frame = image.copy()

        def run(self, context, argv):
            sequence = []
            for move in selected["moves"]:
                if move[0] == "swap":
                    sequence.extend((MasterSkillAction(3), OrderChangeAction(*move[1:])))
                elif move[0] == "master":
                    sequence.append(MasterSkillAction(*move[1:]))
                else:
                    sequence.append(ServantSkillAction(*move))
            opening = TurnPlan(skill_sequence=tuple(sequence), np_order=selected["nps"])
            param = {"max_turns": 18}
            policy = _parse_battle_policy(param)
            decider = RuleDecider(policy, plan=BattlePlan(turns=(opening,)))
            roster = tuple(ENKIDU if v == "support" else v for v in config["party"])
            runtime = AutoBattleRuntime(context, context.tasker.controller, decider,
                                        _parse_strategy_profile(param), policy,
                                        roster_servant_ids=roster)
            runtime.bond_result_observer = self.capture_bond
            self.result = runtime.run()
            return CustomAction.RunResult(success=self.result.ok)

    action = RaidBattle()
    if not resource.register_custom_action("lb5_battle", action):
        raise RuntimeError("无法注册战斗动作")
    entry = "原生自动战斗入口"
    # Hand off at the first result marker, as in native rotation. Waiting
    # for the loot button alone can let acceleration skip bond data.
    override = {
        entry: {"action": {"type": "Custom", "param": {"custom_action": "lb5_battle"}},
                "on_error": []},
        "战斗_胜利": {"recognition": {"type": "Or", "param": {
            "any_of": ["战斗_战后RESULT", "羁绊结算-页面", "羁绊结算-升级展示", "战斗_战利品弹窗"]
        }}},
    }
    try:
        job = tasker.post_task(entry, override).wait()
    finally:
        resource.unregister_custom_action("lb5_battle")
    if not action.result or not job.succeeded and action.result.ok:
        raise RuntimeError(f"战斗中断 {action.result}")
    return action.result, action.bond_frame


def verify_borrowed(image, config, row):
    offset = (config["party"].index("support") - 1) * 203
    level = label(image, 240 + offset, 520, 79, 37).rstrip("级")
    np_level = label(image, 396 + offset, 405, 30, 32)
    return level == str(row["level"]) and np_level == str(row["np"])


def reserve_capped(context, slot, *, confirm=False):
    from bond_rotation_inspect import _close, _observe
    device = context.tasker.controller
    check_prebattle_stop()
    x = 134 + (slot - 1) * 203
    if not device.post_swipe(x, 290, x + 1, 290, 1500).wait().succeeded:
        raise RuntimeError("长按检查羁绊失败")
    time.sleep(0.65)
    level, limit = _observe(context, device, slot, confirm=confirm)
    _close(context, slot, confirm=confirm)
    print(f"第 {slot} 位羁绊 {level}/{limit}", flush=True)
    return level == limit


def change_buffer(tasker, resource, old, new):
    """Use the existing formation editor for just the calibrated reserve slot."""
    from bond_rotation_action import _RotationEdit
    from maa.custom_action import CustomAction

    slot = new["rotation"]["slot"]

    def team(config):
        members = [{"svtId": int(ENKIDU), "supportType": "friend"} if sid == "support"
                   else {"svtId": int(sid)} for sid in config["party"]]
        return {"team": {"onFieldSvts": members[:3], "backupSvts": members[3:]}}

    class Replace(CustomAction):
        error = None

        def run(self, context, argv):
            editor = _RotationEdit()
            editor.context = context
            editor.controller = context.tasker.controller
            editor.region = "CN"
            editor.grand_class = ""
            editor.use_support_substitution = editor.auto_equip = False
            editor.direct_formation_mode = editor.list_view_prepared = False
            try:
                editor._init_paths()
                editor._set_targets(team(old))
                if editor._init_scale() is None or editor._wait_for_formation_page() != "confirm":
                    raise RuntimeError("未确认队伍页")
                editor._layout()
                if old["party"] != new["party"]:
                    if not reserve_capped(context, slot, confirm=True):
                        raise RuntimeError("游戏中仍有羁绊余量，请校准 to_cap")
                    check_prebattle_stop()
                    if editor._open_initial_configuration() != "edit":
                        raise RuntimeError("无法进入编队编辑")
                    editor._layout()
                    editor._set_targets(team(new))
                    check_prebattle_stop()
                    if not editor._replace_local_servants(indices=[slot - 1]):
                        raise RuntimeError("未确认候选从者")
                    editor._layout()
                    used, limit = editor._cost()
                    if used > limit:
                        raise RuntimeError(f"换人后 COST 超限 {used}/{limit}")
                    if reserve_capped(context, slot):
                        raise RuntimeError("替补已满绊")
                    check_prebattle_stop()
                    if not editor._confirmed_now(editor._in_formation_edit) or not editor._run_pipeline(
                            "自动编队-编队决定"):
                        raise RuntimeError("换人后未确认编辑页")
                    editor._confirm_formation_change_if_present()
                    if editor._wait_for_formation_page() != "confirm":
                        raise RuntimeError("换人后未回到队伍页")
                    editor._layout()
                elif reserve_capped(context, slot, confirm=True):
                    raise RuntimeError("恢复换人时发现替补已满绊")
            except Exception as error:
                self.error = error
                return CustomAction.RunResult(success=False)
            finally:
                editor._release_run_images()
            return CustomAction.RunResult(success=True)

    action = Replace()
    if not resource.register_custom_action("lb5_replace", action):
        raise RuntimeError("无法注册羁绊换人")
    entry = "原生自动战斗入口"
    try:
        job = tasker.post_task(entry, {entry: {
            "action": {"type": "Custom", "param": {"custom_action": "lb5_replace"}},
            "next": [], "on_error": [],
        }}).wait()
    finally:
        resource.unregister_custom_action("lb5_replace")
    if isinstance(action.error, InterruptedError):
        raise action.error
    if action.error:
        raise RuntimeError(f"羁绊换人失败：{action.error}") from action.error
    if not job.succeeded:
        raise RuntimeError("羁绊换人未完成")


def verify_relief(image, config):
    sid = buffer_id(config)
    if sid == TYPHON:
        return True
    slot = config["rotation"]["slot"]
    x = 240 + (slot - 2) * 203
    level = label(image, x, 520, 79, 37).rstrip("级")
    minimum = 80 if sid == SANTA else 90
    expected = "/".join(map(str, config["skills"][sid]))
    width = 80 + 11 * (len(expected) - 5)
    skills = label(image, x + 24, 405, width, 32)
    return level.isdecimal() and int(level) >= minimum and skills == expected


def confirm_team(device, config, row, *, change=None):
    image = wait_for(device, party_page, 18)
    check_prebattle_stop()
    if ("6骑冠位" in label(image, 330, 353, 620, 53)
            and label(image, 545, 569, 179, 58) == "关闭"):
        click(device, 640, 602)
        image = wait_for(device, party_page)
    # The start button appears before the card portraits have settled.
    time.sleep(1.1)
    if change:
        tasker, resource, old = change
        image = wait_for(device, party_page)
        if formation(image) == [(ENKIDU if v == "support" else v, v == "support")
                                for v in config["party"]]:
            # A previous process may have committed the in-game edit already.
            change_buffer(tasker, resource, config, config)
        else:
            verify_party(image, old)
            change_buffer(tasker, resource, old, config)
    for attempt in range(3):
        image = wait_for(device, party_page)
        try:
            verify_party(image, config)
            break
        except RuntimeError:
            if attempt == 2:
                raise
            time.sleep(0.5)
    # The party screen alternates active skills + NP with append skills.
    def active_np(im):
        return party_page(im) and verify_borrowed(im, config, row) and verify_relief(im, config)

    for _ in range(3):
        wait_for(device, active_np, 10)
        if active_np(screenshot(device)):
            break
    else:
        raise RuntimeError("队伍页助战等级和宝具未能连续确认")
    check_prebattle_stop()
    if change:
        if read(CONFIG) != old:
            raise RuntimeError("换人期间配置已变动")
        save_json(CONFIG, config)
        print("已核对换人", buffer_id(old), "→", buffer_id(config), flush=True)
    check_prebattle_stop()
    click(device, 1155, 671, 1)


def bond_page(image):
    return (template(image, "battle/bond/img_txt_servantbonds01.png",
                     (63, 151, 342, 70), 0.8, green_mask=True)
            or label(image, 70, 158, 246, 57) == "与从者的牵绊")


def bond_gains(image, full=()):
    gains = []
    for i in range(5):
        if i in full:
            gains.append(0)
            continue
        value = label(image, 86 + 222 * i, 481, 219, 47).replace(",", "")
        nums = re.findall(r"\d+", value)
        if len(nums) != 2 or int(nums[0]) != QUESTS[ALPHA][1]:
            return None
        gains.append(sum(map(int, nums)))
    return gains


def loot_page(image):
    return template(image, "battle/下一步.png", (920, 580, 340, 120))


def friend_dialog(image):
    return template(image, "battle/关闭好友申请.png", (125, 521, 399, 187))


def bond_max(image):
    return template(image, "battle/bond/羁绊MAX.png", (0, 487, 1280, 37), 0.8)


def max_slots(image):
    return {i for i in range(5) if template(
        image, "battle/bond/羁绊MAX.png", (86 + 222 * i, 487, 219, 37), 0.8)}


def result_page(image):
    if bond_page(image):
        return "bond"
    if template(image, "battle/bond/img_txt_servantbonds02.png",
                (630, 295, 620, 100), 0.8, green_mask=True):
        return "upgrade"
    if label(image, 637, 178, 210, 47) == "获得经验值":
        return "exp"
    if loot_page(image):
        return "loot"
    if (label(image, 520, 22, 255, 70) == "战斗结果"
            and label(image, 540, 78, 620, 146) == "等级提升"):
        return "upgrade"
    return None


def settlement(device, config, bond_frame=None, estimate=None):
    # The native executor may have advanced during the fade-in. Never
    # click from a cached screenshot or debit the same result twice.
    gains = None
    capped = False
    estimated = False
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        cached = bond_frame is not None
        image = bond_frame if cached else screenshot(device)
        bond_frame = None
        page = result_page(image)
        if not page:
            time.sleep(0.22)
            continue
        full = set()
        if page == "bond" and bond_max(image):
            if "rotation" not in config:
                raise RuntimeError("检测到羁绊已满，请调整编队")
            full = max_slots(image)
            if not full:
                raise RuntimeError("无法定位已满绊的槽位")
        if gains is None:
            if page == "bond":
                gains = bond_gains(image, full) if full else bond_gains(image)
                if not gains:
                    time.sleep(0.22)
                    continue
            elif estimate:
                gains = estimate
                estimated = True
            else:
                raise RuntimeError("未读取到五人羁绊")
            gains = [min(value, member.get("to_cap", value))
                     for value, member in zip(gains, config["own"])]
            if full:
                capped = consume_bond(config, gains, full)
            else:
                capped = consume_bond(config, gains)
            print("五人羁绊估算" if estimated else "五人羁绊实测", gains, "合计", sum(gains), flush=True)
        if cached:
            continue
        if page == "loot":
            click(device, 1085, 640, 0.7)
            break
        if page == "upgrade":
            click(device, 1203, 72, 0.6)
        else:
            click(device, 1050, 100, 0.55)
    else:
        raise RuntimeError("等待结算或掉落页超时")

    def repeat(im):
        return (label(im, 428, 86, 420, 55).startswith("是否连续进行同一关卡")
                and label(im, 296, 549, 284, 70) == "关闭")

    image = wait_for(device, lambda im: friend_dialog(im) or repeat(im) or lb5_map(im), 25)
    if friend_dialog(image):
        click(device, 314, 610)
        image = wait_for(device, lambda im: repeat(im) or lb5_map(im), 25)
    if repeat(image):
        click(device, 447, 579)
    wait_for(device, lb5_map, 35)
    return gains, capped, estimated


def save_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def consume_bond(config, gains, full=()):
    """Only deduct known ceilings. NEXT alone is not a ceiling."""
    if read(CONFIG) != config:
        raise RuntimeError("本地配置已变动，请重新启动")
    capped = False
    for index, (member, earned) in enumerate(zip(config["own"], gains)):
        if index in full:
            member["to_cap"] = 0
        if member.get("to_cap") is not None:
            member["to_cap"] = max(0, member["to_cap"] - earned)
            capped |= member["to_cap"] == 0
    if any("to_cap" in member for member in config["own"]):
        save_json(CONFIG, config)
    return capped


def max_remainder(before, own, gains, expected):
    """MAX hides the last gain. Count only a previously known, reachable gap."""
    extra = 0
    for gap, member, gained, possible in zip(before, own, gains, expected):
        if gap and gap <= possible and member.get("to_cap") == 0 and gained == 0:
            extra += gap
    return extra


def farm(args, party):
    config, inventory = party
    stats = ROOT / "config/lb5_history.json"
    history = read(stats) if stats.exists() else {}
    tasker, device, resource = connect(args.adb, args.address)
    started = time.monotonic()
    total = 0
    measured_1t = 0
    inferred_total = 0
    estimated_total = 0
    estimates = 0
    index = 0
    while not args.runs or index < args.runs:
        if STOP.exists():
            print("已按要求停止")
            return
        print(time.strftime("%H:%M:%S"), f"开始第 {index+1}/{args.runs or '连续'} 场", flush=True)
        begin = time.monotonic()
        open_alpha(device)
        wait_support(tasker, device, args.gold)
        selection = search(tasker, device, (config, inventory), history, args.refreshes)
        next_party = selection["config"]
        change = (tasker, resource, config) if next_party is not config else None
        confirm_team(device, next_party, selection["row"], change=change)
        config = next_party
        skip_intro(device)
        result, bond_frame = run_battle(tasker, resource, selection, config)
        won = result.ok and result.reason == "victory"
        print(time.strftime("%H:%M:%S"), result, flush=True)
        if won:
            before = [member.get("to_cap") for member in config["own"]]
            gains, capped, estimated = settlement(device, config, bond_frame, selection["bond"])
            remainder = max_remainder(before, config["own"], gains, selection["bond"])
            if remainder:
                print(f"本场 MAX 按已知余量核算 {remainder} 点", flush=True)
                inferred_total += remainder
            if estimated:
                estimated_total += sum(gains)
                estimates += 1
            elif result.turns == 1:
                measured_1t += sum(gains)
        elapsed = time.monotonic() - begin
        record(history, selection["key"], elapsed, won, result.turns)
        save_json(stats, history)
        tasker.clear_cache()
        if not won:
            raise RuntimeError("战斗未获胜")
        total += sum(gains) + remainder
        hours = (time.monotonic() - started) / 3600
        print(f"α 已击杀 {index+1}，本场 {elapsed:.1f} 秒，累计羁绊 {total}，"
              f"其中估算 {estimates} 场 {estimated_total} 点，MAX 余量核算 {inferred_total} 点，"
              f"折算 {(index+1)/hours:.2f} 击杀/时，"
              f"实测 1T 羁绊 {measured_1t}，{measured_1t/hours:.0f} 羁绊/时", flush=True)
        index += 1
        if capped and "rotation" not in config:
            print("已达到配置的羁绊上限，请更换队员", flush=True)
            return


def main():
    parser = argparse.ArgumentParser(description="国服 Lostbelt-No.5 追忆战 α。从关卡列表启动。")
    parser.add_argument("--adb", help="adb 可执行文件路径")
    parser.add_argument("--address", help="指定模拟器序列号")
    parser.add_argument("--gold", action=argparse.BooleanOptionalAction, help="AP 不足时只用一枚黄金果实")
    parser.add_argument("--runs", type=int, help="本次场次上限，0 为连续，默认 1 场")
    parser.add_argument("--refreshes", type=int, default=60, help="每场助战刷新次数上限")
    parser.add_argument("--stop", action="store_true", help="本场打完后停止")
    parser.add_argument("--check", action="store_true", help="仅检查配置与本地库存")
    args = parser.parse_args()
    if args.stop:
        STOP.touch()
        print("已请求停止。战斗中会先完成结算。")
        return
    with inventory_lock(ROOT / "config/lb5_raid"):
        party = load_party()
        config = party[0]
        args.adb = args.adb or config.get("adb")
        args.address = args.address or config.get("address")
        if not args.adb or not args.address:
            parser.error("请配置 adb 路径和模拟器序列号")
        if args.gold is None:
            args.gold = config.get("gold") is True
        if args.runs is None:
            args.runs = config.get("runs", 1)
        if type(args.runs) is not int or args.runs < 0 or args.refreshes < 0:
            parser.error("场次和刷新次数必须非负")
        print("国服 No.5 追忆战 α", args.address, f"最多 {args.runs} 场" if args.runs else "连续",
              "缺 AP 补黄金果实" if args.gold else "缺 AP 停止", flush=True)
        if not args.check:
            STOP.unlink(missing_ok=True)
            farm(args, party)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, KeyError, ValueError, TypeError) as error:
        sys.exit(f"已停止：{error}")
