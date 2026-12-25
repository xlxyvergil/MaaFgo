"""Headless launcher for a calibrated CN Lostbelt-No.5 raid on a 1280x720 device."""
import argparse
from copy import deepcopy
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
from lb5 import (ALPHA, ELIZABETH, ENKIDU, FRONT_RELIEFS, JEANNE, MASH, QUESTS, SANTA, TYPHON, buffer_id,
                 calibrate_bonus, check_rotation, effective_bond, front_proposal, inventory_tags,
                 low_options, low_proposal, low_slots, own_index, pending_flames, projected_bench,
                 quest_bonus, replacements, return_to_elizabeth, strategies, valid_party)
from raid_score import choose, record
from lb5_equips import apply_bonuses, equip_catalog, optimize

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


def servant_full(image):
    return (template(image, "CitLostbelt/终章-从者数已超.png", (444, 117, 310, 108), 0.9)
            and template(image, "CitLostbelt/终章-仓满变还.png", (260, 430, 170, 96), 0.92)
            and template(image, "友情召唤/仓满关闭.png", (535, 503, 210, 132), 0.92))


def sale_count(image):
    if (label(image, 1011, 0, 269, 75) != "灵基变还"
            or label(image, 21, 96, 157, 35) != "从者"
            or label(image, 1051, 420, 171, 41) != "获得魔力棱镜"):
        return None
    pair = re.fullmatch(r"(\d{1,4})/(\d{1,4})", label(image, 30, 128, 137, 31))
    if pair:
        return tuple(map(int, pair.groups()))
    return None


def ember_icons(image, *, preview=False):
    """Check individual five-star XP icons in the two calibrated grid sizes."""
    from support_action import _imread
    ref = _imread(str(ROOT / "resource/base/image/整理礼物盒/五星狗粮图标.png"))
    size = 50 if preview else 100
    ref = cv2.resize(ref, (size, size))
    for index in range(10):
        if preview:
            x, y = 206 + index % 9 * 100, 111 + index // 9 * 107
        else:
            x, y = 111 + round(index % 5 * 187.5), 224 + index // 5 * 200
        crop = image[y-6:y+size+6, x-6:x+size+6]
        scores = cv2.matchTemplate(crop, ref, cv2.TM_CCOEFF_NORMED)
        if np.max(scores) >= 0.93:
            yield x + size // 2, y + size // 2


def sale_preview(image, count):
    return (label(image, 548, 19, 178, 55) == "灵基变还"
            and label(image, 540, 490, 192, 37).replace("：", ":") == f"魔力棱镜:{count}个"
            and label(image, 730, 490, 235, 36).replace("：", ":") == "稀有魔力棱镜:0个"
            and label(image, 748, 598, 182, 60) == "变还"
            and template(image, "整理礼物盒/销毁按钮.png", (698, 584, 282, 88), 0.9)
            and len(list(ember_icons(image, preview=True))) == count)


def sale_columns(image):
    """Read the white 2×2, 3×3 or 4×4 grid glyph in the sale view."""
    mask = (image[650:702, 5:54].min(axis=2) > 170).astype(np.uint8)
    _, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    blocks = [area for *_, area in stats[1:] if area >= 15]
    for columns, count, minimum, maximum in ((5, 4, 290, 390), (6, 9, 85, 130), (7, 16, 36, 65)):
        if len(blocks) == count and all(minimum <= area <= maximum for area in blocks):
            return columns
    return None


def sale_targets(device, image, capacity):
    for attempt in range(3):
        if sale_count(image) != capacity or label(image, 800, 104, 120, 51) != "0/999":
            raise RuntimeError("变还页或已选数量改变")
        columns = sale_columns(image)
        if columns == 5:
            targets = list(ember_icons(image))
            return targets[:-1]
        if columns not in (6, 7) or attempt == 2:
            break
        check_prebattle_stop()
        click(device, 30, 674, 0.7)
        image = wait_for(device, sale_count)
    raise RuntimeError("未确认五星经验卡变还页的大图布局")


def sell_embers(tasker, device, config):
    if config.get("sell_5star_exp") is not True or not servant_full(screenshot(device)):
        raise RuntimeError("从者仓满，未启用或未能复核五星经验卡变还")
    check_prebattle_stop()
    click(device, 344, 477, 1)
    image = wait_for(device, sale_count, 20)
    used, capacity = sale_count(image)
    if not capacity or used < capacity or label(image, 800, 104, 120, 51) != "0/999":
        raise RuntimeError("请核实从者仓库数量和已有选择")
    # Reset the game's saved filters and enable five-star XP only.
    filters = {"整理礼物盒-筛卖选5星": {"next": ["整理礼物盒-筛卖点5星"]}}
    if not tasker.post_task("整理礼物盒-筛卖准备", filters).wait().succeeded:
        raise RuntimeError("五星经验卡筛选失败")
    image = wait_for(device, sale_count)
    targets = sale_targets(device, image, (used, capacity))
    if not targets:
        raise RuntimeError("保留指定数量后没有可确认的五星经验卡")
    for i, (x, y) in enumerate(targets):
        check_prebattle_stop()
        image = screenshot(device)
        if (sale_count(image) != (used, capacity) or (x, y) not in ember_icons(image)
                or label(image, x-21, y+73, 48, 21) != "经验"
                or label(image, 800, 104, 120, 51) != f"{i}/999"):
            raise RuntimeError("经验卡身份或数量与预期不符")
        click(device, x, y, 0.24)
    count = len(targets)
    image = screenshot(device)
    if (sale_count(image) != (used, capacity) or label(image, 800, 104, 120, 51) != f"{count}/999"
            or label(image, 1173, 457, 89, 47) != str(count)
            or label(image, 1173, 574, 89, 42) != "0"
            or label(image, 1099, 645, 122, 56) != "决定"):
        raise RuntimeError("变还数量或预期魔力棱镜不符")
    check_prebattle_stop()
    click(device, 1153, 671, 0.8)
    if not all(sale_preview(screenshot(device), count) for _ in range(2)) or read(CONFIG) != config:
        raise RuntimeError("变还确认页或配置不符，未提交")
    check_prebattle_stop()
    click(device, 839, 629, 1)
    if not tasker.post_task("整理礼物盒-贩等结果").wait().succeeded:
        raise RuntimeError("已提交变还，未确认结算")
    wait_for(device, lambda im: sale_count(im) == (used - count, capacity))
    print(f"仓满变还五星经验卡 {count} 张，魔力棱镜 +{count}", flush=True)
    click(device, 80, 42, 1)
    image = wait_for(device, lambda im: lb5_map(im) or label(im, 880, 321, 237, 44) == "灵基变还")
    if not lb5_map(image):
        click(device, 80, 42, 1)
    open_alpha(device)


def wait_support(tasker, device, allow_gold, config=None):
    def refill_page(image):
        return (label(image, 528, 33, 220, 39) == "行动力回复"
                and template(image, "apple_gold.png", (275, 80, 200, 520)))

    def ready(im):
        return support_page(im) or refill_page(im) or servant_full(im)

    image = wait_for(device, ready, 20)
    cleaned = servant_full(image)
    if cleaned:
        sell_embers(tasker, device, config or {})
        image = wait_for(device, ready, 20)
    if refill_page(image):
        if not allow_gold or not refill_page(screenshot(device)):
            raise RuntimeError("AP 不足，未确认补充")
        check_prebattle_stop()
        if not tasker.post_task("全局-战前吃体力", GOLD).wait().succeeded:
            raise RuntimeError("黄金果实不足或确认失败")
        print("已执行单枚黄金果实回复", flush=True)
        image = wait_for(device, lambda im: support_page(im) or quest_list(im) or servant_full(im), 20)
        if quest_list(image):
            open_alpha(device)
            image = wait_for(device, ready, 20)
    if servant_full(image):
        if cleaned:
            raise RuntimeError("整理后从者仓仍满，请检查剩余容量")
        sell_embers(tasker, device, config or {})
        cleaned = True
    wait_for(device, lambda im: support_page(im)
             and label(im, 170, 35, 97, 45).startswith("等级120"), 18)
    return cleaned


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
        targeted = {"bride": 0, "costume": 0, "alien": 0, "report": 0}
        known_ce = True
        for anchor in s.CE_ANCHOR_GRAND:
            if anchor == s.CE_ANCHOR_GRAND[0] and black_grail:
                continue
            for ce, percent in (("迦勒底午茶时光", 15), ("迦勒底午餐时光", 10),
                                ("名侦探芙尔摩斯", 5), ("无雪之夜过后", 5),
                                ("迦勒底晚餐时光", 5), ("格兰·卡瓦洛", 5)):
                if reader._match_ce(image, s._image_dir("base", "lizhuang"), bx, by,
                                    ce + ".png", anchor, "满破"):
                    bonus += percent
                    break
            else:
                for ce, kind in (("献给幸福的新娘", "bride"), ("至诚的一针", "costume"),
                                 ("异星之神", "alien"), ("检查报告", "report")):
                    if reader._match_ce(image, s._image_dir("base", "lizhuang"), bx, by,
                                        ce + ".png", anchor, "满破"):
                        targeted[kind] += 20
                        break
                else:
                    known_ce = False
        result.append(dict(id=ENKIDU, np=np_level or 0, level=level or 0, skills=skills,
                           grand=True, known_ce=known_ce, **targeted, np_ready=red > 105 and arrow > 58,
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
    inventory = {v["id"]: inventory_tags(v) for v in box["servants"]}
    if not valid_party(config, inventory):
        raise ValueError("请检查 α 编队、技能、五名自有从者的羁绊余量和本地库存")
    check_rotation(config, inventory)
    settings = config.get("rotation", {}).get("equipment")
    if settings is not None:
        equip_catalog(ROOT, settings, read)
    return config, inventory


def scroll_marker(image):
    return image[175:705, 1247:1263].mean(axis=(1, 2))


def scroll_support(device, before):
    for attempt in range(2):
        check_prebattle_stop()
        sent = device.post_swipe(731, 633, 731, 321, 610).wait().succeeded
        time.sleep(0.62)
        if sent:
            return
        # A swipe can take effect after a lost acknowledgement. Retry only
        # when both the scrollbar and list text still match in two frames.
        for delay in (0, 0.6):
            time.sleep(delay)
            image = screenshot(device)
            if not (support_page(image) and label(image, 882, 99, 97, 40) == "列表更新"
                    and template(image, "support/助战编入确认.png", (1060, 170, 145, 534), 0.84)):
                raise RuntimeError("助战翻页后无法确认列表")
            if (not np.array_equal(before[175:705, 1247:1263], image[175:705, 1247:1263])
                    or not np.array_equal(before[175:705, 385:745], image[175:705, 385:745])):
                return
        if not attempt:
            print("助战翻页未移动，重试一次", flush=True)
    raise RuntimeError("助战翻页失败")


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
            trials = []
            # Keep the higher level first when score, speed and NP are tied.
            for row in sorted(rows(image), key=lambda item: item["level"], reverse=True):
                print(f"枪阶 {attempt+1}/{page+1}", row, flush=True)
                for option in options:
                    projected = projected_bench(option, inventory, row)
                    for plan in strategies(row, projected, inventory, misses=attempt):
                        plan["config"] = option
                        if plan["trial"]:
                            trials.append(plan)
                        else:
                            candidates.append(plan)
            selected = choose(candidates, history, time.monotonic() - start,
                              bond_first=config.get("bond_first") is True)
            if not selected and trials:
                for high_level in (True, False):
                    group = [p for p in trials if (p["row"]["level"] >= 118) == high_level]
                    selected = choose(group, history, time.monotonic() - start, bond_first=True)
                    if selected:
                        break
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
                    if read(CONFIG) != config:
                        raise RuntimeError("筛选助战时配置已变动，请重新启动")
                    check_prebattle_stop()
                    print("确认", selected["key"], flush=True)
                    click(device, 630, target["y"] + 104, 0.85)
                    return selected
                print("复核未通过，跳过")
            marker = scroll_marker(image)
            if previous is not None and np.abs(previous - marker).mean() < 2:
                break
            previous = marker
            if page < 5:
                scroll_support(device, image)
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
    # MuMu can stall anywhere along the fade. Measure the cyan corners,
    # violet upper centre and near-neutral middle relative to frame brightness.
    if peak >= 12:
        corners = image[:64:4, (8, 1260)].mean(axis=0) / peak
        blue, green, _ = image[24:88:4, 650:684:4].mean(axis=(0, 1)) / peak
        middle = image[360:440:4, 520:760:4].mean(axis=(0, 1)) / peak
        cyan = corners[:, 1] - corners[:, 2]
        # An uneven flash can wash out one upper corner; require both
        # lower corners to remain strongly cyan in that case.
        edges = np.all(cyan > 0.20)
        if not edges and min(cyan) > 0.12 and max(cyan) > 0.30:
            lower = image[645:715:4, (28, 1240)].mean(axis=0) / peak
            edges = np.all(lower[:, 1] > lower[:, 2] + 0.30)
        # Later in the zoom only the top-left and bottom-right retain cyan.
        # Require the opposite corners to be washed out and both arcs violet.
        if not edges and cyan[0] > 0.40 and corners[1].min() > 0.82:
            left, right = image[645:715:4, (28, 1240)].mean(axis=0) / peak
            arc = image[585:650:4, 720:825:4].mean(axis=(0, 1)) / peak
            edges = (left.min() > 0.80 and right[1] - right[2] > 0.35
                     and arc[0] > arc[2] + 0.12 and arc[2] > arc[1] + 0.04)
        if (edges and blue > green + 0.22
                and min(middle) > 0.76 and np.ptp(middle) < 0.06):
            return "flash"
    if peak < 135 and image[320:400:8, ::8].mean() < 3:
        # The dark vortex has a blue upper centre and two green lower corners.
        blue, green, red = image[75:210:4, 540:740:4].mean(axis=(0, 1))
        corners = image[624::4, (60, 1220)].mean(axis=0)
        if blue > 35 and max(green, red) < 10 and np.all(corners[:, 1] > 8):
            return "vortex"
    if 12 <= peak < 160 and image[320:400:8, 480:800:8].mean() < 3:
        # During the zoom the green rim can move up the sides and the blue
        # ring can cross the middle row. Check both arcs relative to the fade.
        upper = image[45:220:8, 320:960:8].mean(axis=(0, 1)) / peak
        lower = image[490:665:8, 320:960:8].mean(axis=(0, 1)) / peak
        edges = image[420::8, (60, 1220)].mean(axis=0) / peak
        if (min(upper[0], lower[0]) > 0.12 and max(upper[1:].max(), lower[1:].max()) < 0.08
                and np.all(edges[:, 1] > edges[:, 2] + 0.035)
                and image[::8, ::8, 2].max() < peak * 0.35):
            return "vortex"
    # MuMu can freeze on a uniformly dimmed green frame as well as bright green.
    # Below the bright range require the whole frame to be within 2 of the peak.
    green_floor = min(180, max(8, int(peak) - 2))
    if cv2.countNonZero(cv2.inRange(image, (0, green_floor, 0), (5, 255, 5))) == 1280 * 720:
        return "green"
    # The title can be overexposed or partially drawn. The blue starfield
    # fills the screen, without the warm colours of the HUD or dialog buttons.
    blue, green, red = image[::12, ::12].astype(np.int16).transpose(2, 0, 1)
    blue_sky = (blue > red + 18) & (blue > green)
    warm = (red > blue + 12) | (green > blue + 12)
    if warm.mean() < 0.01 and blue.std() > 15:
        if blue_sky.mean() > 0.70:
            return "sky"
        # The silhouetted title can hide more than a third of the sky.
        edges = image[30:200:4, (40, 1240)].mean(axis=0)
        centre = image[285:435:6, 425:810:6]
        if (blue_sky.mean() > 0.45 and np.all(edges[:, 0] > 85)
                and edges[:, 1:].max() < 12 and centre.mean() < 5):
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
            # If the first two taps did not clear a frozen transition, space
            # out two more attempts. A scene change resets the frame count.
            taps = transition_taps[transition]
            required = 3 if taps < 2 else 12
            if transition_frames >= required and taps < 4:
                click(device, 1240, 20, 0.5)
                transition_taps[transition] += 1
                if taps >= 2:
                    print("进场转场持续停留，补点", transition, taps + 1, flush=True)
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
            elif bond_ce_detail(image) and not context.tasker.stopping:
                # The native top-right click cannot close a level-10 CE.
                click(context.tasker.controller, 40, 42, 0.65)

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
    np_level = label(image, 396 + offset, 405, 30, 32)
    if np_level != str(row["np"]):
        return False
    # The class-coloured 级 suffix can merge with the rightmost digit.
    return any(label(image, x + offset, 520, width, 37).rstrip("级") == str(row["level"])
               for x, width in ((240, 79), (241, 55)))


def open_bond(context, slot, *, confirm):
    # ADB Shell treats the default LongPress as a tap on some MuMu builds.
    from bond_rotation_inspect import _observe
    device = context.tasker.controller
    check_prebattle_stop()
    x = 134 + (slot - 1) * 203
    if not device.post_swipe(x, 290, x + 1, 290, 1500).wait().succeeded:
        raise RuntimeError("长按检查羁绊失败")
    time.sleep(0.65)
    level, limit = _observe(context, device, slot, confirm=confirm)
    print(f"第 {slot} 位羁绊 {level}/{limit}", flush=True)
    return level, limit


def reserve_capped(context, slot, *, confirm=False, at_ten=False):
    from bond_rotation_inspect import _close
    level, limit = open_bond(context, slot, confirm=confirm)
    _close(context, slot, confirm=confirm)
    return level == limit or (at_ten and level >= 10)


def edit_reserve(editor, context, team, old, new, slot, ranked, inventory, allow_capped):
    skipped = []
    for sid in ranked or [new["party"][slot - 1]]:
        if ranked:
            new.update(low_proposal(old, slot, sid, skipped, inventory))
        editor._set_targets(team(new))
        check_prebattle_stop()
        if not editor._replace_local_servants(indices=[slot - 1]):
            raise RuntimeError("未确认候选从者")
        editor._layout()
        used, limit = editor._cost()
        if slot == new["rotation"]["slot"] and sid == JEANNE:
            if used <= limit and not reserve_capped(context, slot):
                return
            print(f"尺贞满绊或 COST 超限 ({used}/{limit})，恢复仇阶伊丽莎白", flush=True)
            new.update(return_to_elizabeth(new))
            return edit_reserve(editor, context, team, old, new, slot, (), inventory, True)
        if used > limit:
            raise RuntimeError(f"换人后 COST 超限 {used}/{limit}")
        if not reserve_capped(context, slot, at_ten=bool(ranked)) or allow_capped:
            return
        if slot == 3 and new["rotation"].get("front_first"):
            if sid == MASH and MASH in new["rotation"].get("flame_ids", []):
                # Confirm the edit first. The unlock runs only on the verified party screen.
                new["own"][1]["to_cap"] = 0
                return
            remaining = new["rotation"]["front_order"]
            if not remaining:
                new["own"][1]["to_cap"] = 0
                print("前排替补均已满绊，保留末位充能辅助", flush=True)
                return
            # The first candidate is capped. Persist the shortened queue
            # before trying the second so recovery targets the right servant.
            if read(CONFIG) != old:
                raise RuntimeError("检查前排替补期间配置已变动")
            check_prebattle_stop()
            old["rotation"]["front_order"] = remaining[:]
            save_json(CONFIG, old)
            new.update(front_proposal(old))
            return edit_reserve(editor, context, team, old, new, slot, (), inventory, False)
        if not ranked:
            raise RuntimeError("替补已满绊")
        skipped.append(sid)
        print(f"第 {slot} 位候选 {sid} 已达到 10 绊，跳过", flush=True)
    # All candidates were checked. Keep the final observed capped occupant
    # and count zero rather than selecting it again on every subsequent run.
    new["own"][slot - 2]["to_cap"] = 0
    print("低星候选已耗尽", flush=True)


def remember_low_edit(old, new, slot):
    if read(CONFIG) != old:
        raise RuntimeError("检查低星替补期间配置已变动")
    # The original's cap and the new occupant have both been read in the
    # editor. A manual substitution alone is not evidence of a completed edit.
    used = len(old["rotation"].get("used", []))
    record = dict(party=old["party"][:], slot=slot, target=new["party"][slot - 1],
                  skipped=new["rotation"]["used"][used + 1:])
    pending = deepcopy(old)
    pending["rotation"]["low_edit"] = record
    save_json(CONFIG, pending)
    old.update(pending)


def raid_editor(context, config):
    from bond_rotation_action import _RotationEdit
    editor = _RotationEdit()
    editor.context = context
    editor.controller = context.tasker.controller
    editor.region = "CN"
    editor.grand_class = ""
    editor.use_support_substitution = editor.auto_equip = False
    editor.direct_formation_mode = editor.list_view_prepared = False
    editor._init_paths()
    editor._set_targets(raid_team(config))
    return editor


def raid_team(config):
    members = [{"svtId": int(ENKIDU), "supportType": "friend"} if sid == "support"
               else {"svtId": int(sid)} for sid in config["party"]]
    return {"team": {"onFieldSvts": members[:3], "backupSvts": members[3:]}}


def commit_editor(editor):
    check_prebattle_stop()
    if not editor._confirmed_now(editor._in_formation_edit) or not editor._run_pipeline(
            "自动编队-编队决定"):
        raise RuntimeError("未确认编辑页")
    editor._confirm_formation_change_if_present()
    if editor._wait_for_formation_page() != "confirm":
        raise RuntimeError("未回到队伍页")
    editor._layout()


def change_buffer(tasker, resource, old, new, *, ranked=(), inventory=None):
    """Use the existing formation editor for just the calibrated reserve slot."""
    from maa.custom_action import CustomAction

    slot = new["rotation"].get("last_slot", new["rotation"]["slot"])
    restoring = (slot == new["rotation"]["slot"] and buffer_id(new) == ELIZABETH
                 and JEANNE in new["rotation"].get("used", ())
                 and new["own"][slot - 2].get("to_cap") == 0)
    allow_capped = restoring or new["rotation"].get("pending_bench_flame", {}).get("slot") == slot

    class Replace(CustomAction):
        error = None

        def run(self, context, argv):
            editor = None
            try:
                editor = raid_editor(context, old)
                if editor._init_scale() is None or editor._wait_for_formation_page() != "confirm":
                    raise RuntimeError("未确认队伍页")
                editor._layout()
                if old["party"] != new["party"]:
                    at_ten = bool(ranked) and "low_star" in inventory[old["party"][slot - 1]]
                    if restoring and buffer_id(old) != JEANNE:
                        raise RuntimeError("仅允许从尺贞回退到仇阶伊丽莎白")
                    if not restoring and not reserve_capped(context, slot, confirm=True, at_ten=at_ten):
                        if ranked and old["own"][slot - 2].get("check_level"):
                            new.update(deepcopy(old))
                            new["own"][slot - 2].pop("check_level")
                            return CustomAction.RunResult(success=True)
                        raise RuntimeError("游戏中仍有羁绊余量，请校准 to_cap")
                    check_prebattle_stop()
                    if editor._open_initial_configuration() != "edit":
                        raise RuntimeError("无法进入编队编辑")
                    editor._layout()
                    edit_reserve(editor, context, raid_team, old, new, slot, ranked, inventory, allow_capped)
                    check_prebattle_stop()
                    if ranked:
                        remember_low_edit(old, new, slot)
                        check_prebattle_stop()
                    commit_editor(editor)
                elif reserve_capped(context, slot, confirm=True, at_ten=bool(ranked)) and not allow_capped:
                    if slot == new["rotation"]["slot"] and buffer_id(new) == JEANNE:
                        new["own"][slot - 2]["to_cap"] = 0
                    elif slot == 3 and new["rotation"].get("front_first"):
                        new["own"][1]["to_cap"] = 0
                    elif not ranked:
                        raise RuntimeError("恢复换人时发现替补已满绊")
                    else:
                        new["own"][slot - 2]["to_cap"] = 0
            except Exception as error:
                self.error = error
                return CustomAction.RunResult(success=False)
            finally:
                if editor is not None:
                    editor._release_run_images()
            return CustomAction.RunResult(success=True)

    run_party_action(tasker, resource, Replace(), "lb5_replace")


def run_party_action(tasker, resource, action, name):
    if not resource.register_custom_action(name, action):
        raise RuntimeError(f"无法注册 {name}")
    entry = "原生自动战斗入口"
    try:
        job = tasker.post_task(entry, {entry: {
            "action": {"type": "Custom", "param": {"custom_action": name}},
            "next": [], "on_error": [],
        }}).wait()
    finally:
        resource.unregister_custom_action(name)
    if isinstance(action.error, InterruptedError):
        raise action.error
    if action.error:
        raise RuntimeError(f"{name} 失败：{action.error}") from action.error
    if not job.succeeded:
        raise RuntimeError(f"{name} 未完成")


def unlock_bonds(context, config):
    from bond_rotation_inspect import _close, _observe
    from bond_flame import use_flame_from_detail

    def check_request():
        check_prebattle_stop()
        if read(CONFIG) != config:
            raise RuntimeError("核对梦火目标时配置已变动")

    device = context.tasker.controller
    for slot in pending_flames(config):
        check_prebattle_stop()
        sid = config["party"][slot - 1]
        once = config["rotation"].get("pending_bench_flame")
        if once and (once["id"] != sid or once["slot"] != slot):
            raise RuntimeError("单次梦火目标与实际队员不符")
        verify_party(wait_for(device, party_page), config)
        level, limit = open_bond(context, slot, confirm=True)
        full = level == limit
        check_request()
        if once and not (level == once["level"] and limit in (level, level + 1)):
            _close(context, slot, confirm=True)
            raise RuntimeError("后排单次梦火等级不符，请核对实际羁绊上限")
        if full and 10 <= level < 15:
            box = _observe(context, device, slot, confirm=True, opening=True)
            raised = use_flame_from_detail(context, device, slot, box, before_submit=check_request)
            if raised:
                verify_party(wait_for(device, party_page), config)
                after = open_bond(context, slot, confirm=True)
                _close(context, slot, confirm=True)
                if after != (level, level + 1):
                    raise RuntimeError("已提交梦火，上限提升后羁绊读数不符")
                print(f"已确认第 {slot} 位 {sid} 使用一枚梦火，上限 {level} → {level+1}", flush=True)
                full = False
        else:
            _close(context, slot, confirm=True)
        if read(CONFIG) != config:
            raise RuntimeError("处理梦火时配置已变动")
        if once:
            if full:
                raise RuntimeError("后排替补的羁绊上限未开放，保留待处理目标，出击前请核对梦火与 QP")
            config["rotation"].pop("pending_bench_flame")
        member = config["own"][own_index(config, sid)]
        member.pop("check_level", None)
        if full:
            member["to_cap"] = 0
            # Disabled or level 15. Avoid reopening the same dialog next run.
            allowed = config["rotation"].get("flame_ids", [])
            config["rotation"]["flame_ids"] = [v for v in allowed if v != sid]
            print(f"第 {slot} 位未能开放上限，按满绊处理", flush=True)
        else:
            # Also covers recovery after a successful submit and interrupted save.
            member.pop("to_cap", None)
            member["can_gain"] = True
        save_json(CONFIG, config)


def handle_flames(tasker, resource, config):
    from maa.custom_action import CustomAction

    class Unlock(CustomAction):
        error = None

        def run(self, context, argv):
            try:
                unlock_bonds(context, config)
            except Exception as error:
                self.error = error
            return CustomAction.RunResult(success=self.error is None)

    run_party_action(tasker, resource, Unlock(), "lb5_flame")


def verify_relief(image, config):
    if config["party"][2] in FRONT_RELIEFS:
        level = label(image, 443, 520, 79, 37).rstrip("级")
        if not level.isdecimal() or int(level) < 80:
            return False
        # Three single-digit skills sit close to the NP icon on Waver's card.
        crops = ((467, 113), (467, 102), (467, 91), (467, 80), (464, 80))
        if not any(re.fullmatch(r"(?:10|[1-9])/(?:10|[1-9])/(?:10|[1-9])",
                                label(image, x, 405, width, 32)) for x, width in crops):
            return False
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


def rotate_low(tasker, resource, selection, history, inventory, config):
    if (not low_slots(config, inventory) and not config["rotation"].get("front_first")
            and not equip_pending(config)):
        return
    device = tasker.controller
    row = selection["row"]
    while slots := low_slots(config, inventory):
        slot = slots[0]
        ranked = low_options(config, inventory, slot, row)
        if not ranked:
            break
        previous = config["party"][slot - 1]
        image = wait_for(device, party_page)
        actual = formation(image)
        sid = actual[slot - 1][0] if actual and len(actual) == 6 else None
        pending = config["rotation"].get("low_edit", {})
        if sid in ranked:
            # Recovery after committing an edit but before saving locally.
            if (pending.get("party") != config["party"] or pending.get("slot") != slot
                    or pending.get("target") != sid):
                raise RuntimeError("低星羁绊位与已核对的换人记录不符")
            updated = low_proposal(config, slot, sid, pending["skipped"], inventory)
            verify_party(image, updated)
            change_buffer(tasker, resource, updated, updated, ranked=ranked)
        else:
            verify_party(image, config)
            updated = low_proposal(config, slot, ranked[0], [], inventory)
            change_buffer(tasker, resource, config, updated, ranked=ranked, inventory=inventory)
        updated["rotation"].pop("low_edit", None)
        verify_party(wait_for(device, party_page), updated)
        check_rotation(updated, inventory)
        check_prebattle_stop()
        if read(CONFIG) != config:
            raise RuntimeError("核对低星替补时配置已变动")
        save_json(CONFIG, updated)
        config.update(updated)
        print("已核对羁绊位", slot, previous, "→", config["party"][slot - 1], flush=True)
    # A skipped candidate must not receive another member's history or gains.
    trial = selection.get("trial", False)
    # Re-scoring after a handoff must respect the refreshes already completed.
    misses = selection.get("misses", 5 if trial else 0)
    current = choose(list(strategies(row, config, inventory, misses=misses)), history,
                     bond_first=trial or config.get("bond_first") is True)
    if not current:
        raise RuntimeError("换人后的实际阵容没有符合历史战绩要求的打法")
    selection.update(current)


def equip_pending(config):
    settings = config.get("rotation", {}).get("equipment")
    return settings is not None and settings.get("applied") != config["party"]


def equip_party(tasker, resource, selection, inventory, config):
    """Re-read the game after a restart, including edits committed before a local save."""
    from maa.custom_action import CustomAction
    from lb5_equips import read_mains

    settings = config["rotation"]["equipment"]
    catalog = equip_catalog(ROOT, settings, read)
    servant_costs = read(ROOT / "agent/custom/bond_completion_costs.json")["servants"]

    def check():
        check_prebattle_stop()
        if read(CONFIG) != config:
            raise RuntimeError("调整羁绊礼装时配置已变动")

    class Equip(CustomAction):
        error = None
        plan = None

        def run(self, context, argv):
            editor = None
            try:
                check()
                editor = raid_editor(context, config)
                if editor._init_scale() is None or editor._wait_for_formation_page() != "confirm":
                    raise RuntimeError("调整礼装前未确认队伍页")
                editor._layout()
                if editor._open_initial_configuration() != "edit":
                    raise RuntimeError("无法进入礼装编辑页")
                editor._layout()
                plan = optimize(editor, config, inventory, selection["row"], catalog, servant_costs, check)
                check()
                commit_editor(editor)
                mains = {k: eid for k, eid in plan.items() if k[1] == "main"}
                read_mains(editor, [k[0] for k in mains], expected=mains)
                self.plan = plan
            except Exception as error:
                self.error = error
                return CustomAction.RunResult(success=False)
            finally:
                if editor is not None:
                    editor._release_run_images()
            return CustomAction.RunResult(success=True)

    edit = Equip()
    run_party_action(tasker, resource, edit, "lb5_equipment")
    verify_party(wait_for(tasker.controller, party_page), config)
    updated = deepcopy(config)
    apply_bonuses(updated, inventory, edit.plan.values(), catalog)
    updated["rotation"]["equipment"]["applied"] = updated["party"][:]
    check_rotation(updated, inventory)
    bonus = quest_bonus(selection["row"], updated["party"], inventory)
    gains = effective_bond(ALPHA, updated["own"], bonus)
    check()
    save_json(CONFIG, updated)
    config.update(updated)
    selection["bond"] = gains
    print("已核对羁绊礼装，预计", gains, "合计", sum(gains), flush=True)


def confirm_team(device, config, row, *, change=None, flame=None, low=None):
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
            rotation = config["rotation"]
            capped_front = (rotation.get("last_slot") == 3 and rotation.get("front_order")
                            and config["own"][1].get("to_cap") == 0 and 3 not in pending_flames(config))
            capped_jeanne = (buffer_id(config) == JEANNE and rotation.get("last_slot") == rotation["slot"]
                             and config["own"][rotation["slot"] - 2].get("to_cap") == 0)
            if capped_front or capped_jeanne:
                check_prebattle_stop()
                if read(CONFIG) != old:
                    raise RuntimeError("恢复替补时配置已变动")
                # Checkpoint the actual occupant before the second edit.
                old = deepcopy(config)
                save_json(CONFIG, old)
                config.update(return_to_elizabeth(old) if capped_jeanne else front_proposal(old))
                change_buffer(tasker, resource, old, config)
        else:
            verify_party(image, old)
            change_buffer(tasker, resource, old, config)
    if low and not (change or flame):
        rotate_low(*low, config)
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

    def check_active_np():
        deadline = time.monotonic() + 24
        for _ in range(100):
            if time.monotonic() >= deadline:
                break
            if active_np(screenshot(device)) and active_np(screenshot(device)):
                return
            time.sleep(0.22)
        raise RuntimeError("队伍页助战等级和宝具未能连续确认")

    check_active_np()
    check_prebattle_stop()
    if change:
        if read(CONFIG) != old:
            raise RuntimeError("换人期间配置已变动")
        save_json(CONFIG, config)
        index = config["rotation"].get("last_slot", config["rotation"]["slot"]) - 1
        print("已核对换人", old["party"][index], "→", config["party"][index], flush=True)
        if pending_flames(config):
            flame = tasker, resource
    if flame:
        handle_flames(*flame, config)
        verify_party(wait_for(device, party_page), config)
        wait_for(device, active_np, 10)
    if low and (change or flame):
        rotate_low(*low, config)
        wait_for(device, active_np, 10)
    if low and equip_pending(config):
        tasker, resource, selection, _, inventory = low
        equip_party(tasker, resource, selection, inventory, config)
        check_active_np()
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
        # OCR can merge the final two 1s of "4,111" into "4,11".
        # Retry a tighter crop before dropping the thousands separator.
        for y, height in ((481, 47), (484, 41)):
            value = label(image, 86 + 222 * i, y, 219, height).replace("，", ",")
            parts = re.findall(r"\d[\d,]*", value)
            if len(parts) != 2 or any(not re.fullmatch(r"\d+|\d{1,3},\d{3}", s) for s in parts):
                continue
            base, bonus = (int(s.replace(",", "")) for s in parts)
            if base == QUESTS[ALPHA][1]:
                gains.append(base + bonus)
                break
        else:
            return None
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


def bond_ce_detail(image):
    return (template(image, "友情召唤/详情关闭按钮.png", (0, 0, 95, 90), 0.9)
            and label(image, 1077, 57, 177, 42) == "概念礼装"
            and label(image, 505, 461, 120, 37) == "持有技能")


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
    if (label(image, 550, 600, 180, 39) == "概念礼装"
            and label(image, 446, 649, 384, 70) == "请点击游戏界面"):
        return "bond_ce"
    if bond_ce_detail(image):
        return "bond_ce_detail"
    if (label(image, 520, 22, 255, 70) == "战斗结果"
            and label(image, 540, 78, 620, 146) == "等级提升"):
        return "upgrade"
    return None


def settlement(device, config, bond_frame=None, estimate=None):
    previous_reading = None
    # The native executor may have advanced during the fade-in. Never
    # click from a cached screenshot or debit the same result twice.
    gains = None
    capped = False
    estimated = False
    recheck = False
    full = set()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        cached = bond_frame is not None
        image = bond_frame if cached else screenshot(device)
        bond_frame = None
        page = result_page(image)
        if not page:
            time.sleep(0.22)
            continue
        if page in ("upgrade", "bond_ce", "bond_ce_detail"):
            recheck = True
        if page == "bond" and bond_max(image):
            if "rotation" not in config:
                raise RuntimeError("检测到羁绊已满，请调整编队")
            detected = max_slots(image)
            if not detected:
                raise RuntimeError("无法定位已满绊的槽位")
            full.update(detected)
        if gains is None:
            if page == "bond":
                gains = bond_gains(image, full) if full else bond_gains(image)
                if not gains:
                    time.sleep(0.22)
                    continue
                # The reward counter may still be animating in the first frame.
                # Confirm unexpected values before updating persistent balances.
                if estimate and gains != estimate and gains != previous_reading:
                    previous_reading = gains
                    gains = None
                    time.sleep(0.22)
                    continue
            elif estimate:
                # An upgrade overlay may obscure one MAX while another MAX
                # was readable. Preserve the slot and exclude unknown overflow.
                gains = [0 if i in full else value for i, value in enumerate(estimate)]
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
            rotation = config.get("rotation", {})
            if (recheck or estimated) and (rotation.get("low_star") or MASH in rotation.get("flame_ids", [])):
                mark_low_check(config)
            click(device, 1085, 640, 0.7)
            break
        if page == "bond_ce_detail":
            click(device, 40, 42, 0.65)
        elif page in ("upgrade", "bond_ce"):
            click(device, 1203, 72, 0.6)
        else:
            click(device, 1050, 100, 0.55)
    else:
        raise RuntimeError("等待结算或掉落页超时")

    return gains, capped, estimated


def repeat_dialog(im):
    return (label(im, 428, 86, 420, 55).startswith("是否连续进行同一关卡")
            and label(im, 296, 549, 284, 70) == "关闭")


def can_repeat(im):
    # Low AP goes back through the verified gold-only refill path.
    ap = label(im, 663, 327, 151, 43)
    return (repeat_dialog(im) and re.fullmatch(r"[0-9]{1,3}/[0-9]{1,3}", ap) is not None
            and int(ap.split("/")[0]) >= 40
            and label(im, 733, 290, 85, 44) == "40"
            and label(im, 704, 551, 268, 67) == "连续出击"
            and label(im, 540, 460, 44, 42) == "关"
            and label(im, 790, 460, 44, 42) == "关")


def finish_result(device, allow_repeat):
    image = wait_for(device, lambda im: friend_dialog(im) or repeat_dialog(im) or lb5_map(im), 25)
    if friend_dialog(image):
        click(device, 314, 610)
        image = wait_for(device, lambda im: repeat_dialog(im) or lb5_map(im), 25)
    if repeat_dialog(image):
        if allow_repeat and can_repeat(image) and can_repeat(screenshot(device)) and not STOP.exists():
            click(device, 837, 580, 0.85)
            image = wait_for(device, lambda im: support_page(im) or lb5_map(im) or servant_full(im), 25)
            if support_page(image):
                print("连续出击，重新筛选助战", flush=True)
                return True
            if servant_full(image):
                return True
        else:
            click(device, 447, 579)
            wait_for(device, lb5_map, 35)
    return False


def save_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def mark_low_check(config):
    # An upgrade overlay can hide MAX. Only an actual detail reading may
    # retire a member whose remaining bond was unknown.
    if read(CONFIG) != config:
        raise RuntimeError("检查羁绊升级时配置已变动")
    rotation = config["rotation"]
    if (MASH in rotation.get("flame_ids", []) and config["party"][2] == MASH
            and "to_cap" not in config["own"][1]):
        config["own"][1]["check_level"] = True
    for key, sid in rotation.get("low_star", {}).items():
        member = config["own"][int(key) - 2]
        if config["party"][int(key) - 1] == sid and "to_cap" not in member:
            member["check_level"] = True
    save_json(CONFIG, config)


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
    repeating = False
    while not args.runs or index < args.runs:
        if STOP.exists():
            print("已按要求停止")
            return
        print(time.strftime("%H:%M:%S"), f"开始第 {index+1}/{args.runs or '连续'} 场", flush=True)
        begin = time.monotonic()
        if read(CONFIG) != config:
            raise RuntimeError("出击前本地配置已变动，请重新启动")
        if not repeating:
            open_alpha(device)
        if wait_support(tasker, device, args.gold, config) is True:
            repeating = False
        selection = search(tasker, device, (config, inventory), history, args.refreshes)
        next_party = selection["config"]
        change = (tasker, resource, config) if next_party is not config else None
        if not repeating:
            flame = (tasker, resource) if pending_flames(next_party) else None
            low = None
            rotation = next_party.get("rotation", {})
            if rotation.get("low_star") or rotation.get("front_first") or rotation.get("equipment"):
                low = tasker, resource, selection, history, inventory
            confirm_team(device, next_party, selection["row"], change=change, flame=flame, low=low)
            if flame:
                bonus = quest_bonus(selection["row"], next_party["party"], inventory)
                selection["bond"] = effective_bond(ALPHA, next_party["own"], bonus)
        config = next_party
        skip_intro(device)
        result, bond_frame = run_battle(tasker, resource, selection, config)
        won = result.ok and result.reason == "victory"
        print(time.strftime("%H:%M:%S"), result, flush=True)
        if buffer_id(config) == JEANNE and (not won or result.turns != 1):
            if read(CONFIG) != config:
                raise RuntimeError("记录尺贞战果时配置已变动")
            config["rotation"]["jeanne_failed"] = True
            save_json(CONFIG, config)
            print("尺贞未达 1T，下次出击前恢复仇阶伊丽莎白", flush=True)
        rejected = selection.get("trial") and (not won or result.turns != 1)
        if rejected:
            # Persist before reward dialogs, which can interrupt settlement.
            record(history, selection["key"], time.monotonic() - begin, won, max(1, result.turns))
            save_json(stats, history)
            print("淘汰未能 1T 的试用助战", selection["key"], flush=True)
        if won:
            before = [member.get("to_cap") for member in config["own"]]
            gains, capped, estimated = settlement(device, config, bond_frame, selection["bond"])
            if not estimated and not capped and gains != selection["bond"]:
                if read(CONFIG) != config:
                    raise RuntimeError("核对羁绊礼装时配置已变动")
                delta = calibrate_bonus(config, inventory, selection["row"], gains)
                if delta:
                    save_json(CONFIG, config)
                    print(f"按五人实收校准全队羁绊礼装 {delta:+d} 个百分点", flush=True)
                else:
                    print("礼装收益与预期有差异，预计", selection["bond"], "实收", gains, flush=True)
            rotation = config.get("rotation", {})
            mash_level = selection.get("mash_trial_level")
            if mash_level and result.turns == 1 and rotation.get("mash_1t_level") != mash_level:
                if read(CONFIG) != config:
                    raise RuntimeError("记录玛修助战档位时配置已变动")
                rotation["mash_1t_level"] = mash_level
                save_json(CONFIG, config)
            if rotation.get("front_first") and result.turns <= (2 if selection.get("accept_2t") else 1):
                if read(CONFIG) != config:
                    raise RuntimeError("前排替补首场结算时配置已变动")
                rotation.pop("front_first")
                save_json(CONFIG, config)
            remainder = max_remainder(before, config["own"], gains, selection["bond"])
            if remainder:
                print(f"本场 MAX 按已知余量核算 {remainder} 点", flush=True)
                inferred_total += remainder
            if estimated:
                estimated_total += sum(gains)
                estimates += 1
            elif result.turns == 1:
                measured_1t += sum(gains)
            more = not args.runs or index + 1 < args.runs
            allow_repeat = (config.get("repeat") is True and more and result.turns == 1
                            and not (capped and "rotation" not in config)
                            and not pending_flames(config) and not replacements(config, inventory)
                            and not low_slots(config, inventory)
                            and not equip_pending(config)
                            and read(CONFIG) == config)
            repeating = finish_result(device, allow_repeat)
        elapsed = time.monotonic() - begin
        if not rejected:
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
