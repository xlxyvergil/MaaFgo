"""Replay the real lottery pipeline against simulated CN and JP screen states."""
from functools import cache
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import maa
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import LoggingLevelEnum, MaaControllerFeatureEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent/custom"))
import lottery_action as runtime

PREFIX = "无限池-"
LOTTERY_IMAGES = ROOT / "assets/resource/base/image/无限池"
NOTICE_LEAVES = {"清单更新提示标题", "清单更新提示关闭文字", "百抽说明文字", "百抽说明关闭叉号"}
RECOVERY_ENTRY = PREFIX + "超时处理换箱提示"
POOL_STATES = {"pool1", "empty", "pool2", "pool_hundred", "pool_remainder", "no_tickets"}
LIST_UPDATE_STATES = {"list_update", "list_update_repeat"}
RESULT_HEADERS = {
    "empty_dialogue": "第52次的生成兑换中（剩余0个）",
    "partial_dialogue": "第9次的生成兑换中（剩余120个）",
    "stuck_dialogue": "第9次的生成兑换中（剩余120个）",
    "empty_dimmed": "第52次的生成兑换中（剩余0个）",
    "result1": "第10次的生成兑换中（剩余230个）",
    "result2": "第11次的生成兑换中（剩余145个）",
    "list_update": "第10次的生成兑换中（剩余230个）",
    "list_update_repeat": "第150次的生成兑换中（剩余0个）",
}
OCR_TEXT_OBSERVATIONS = {
    "当前抽取结果": RESULT_HEADERS,
    "抽取中提示": {state: "清单列表的更新" for state in LIST_UPDATE_STATES},
    "清单更新提示标题": {state: "清单列表的更新" for state in LIST_UPDATE_STATES},
    "清单更新提示关闭文字": {state: "点击界面关闭" for state in LIST_UPDATE_STATES},
    "百抽说明文字": {"draw100_help": "100个生成的功能已解锁"},
    "关闭圣杯获得": {"jp_grail": "画面をタッチしてください"},
    "连续兑换提示": {state: "长按进行连续兑换" for state in ("pool_hundred", "draw100_help")},
    "生成按钮文字": {"pool_remainder": "生成"},
}
LEAF_OBSERVATIONS = {
    "活动报酬入口": ({"main"}, (1138, 17, 62, 40)),
    "活动报酬前景亮字": ({"main"}, (1138, 17, 62, 40)),
    "活动报酬选择": ({"selector"}, (451, 50, 300, 31)),
    "选择最终物资补给作战": ({"selector"}, (466, 223, 351, 68)),
    "抽奖详情": (POOL_STATES, (326, 641, 128, 37)),
    "剩余数量标签": (POOL_STATES, (565, 133, 126, 35)),
    "奖池关闭按钮": (POOL_STATES, (35, 21, 61, 32)),
    "礼物盒已满": ({"full"}, (754, 538, 209, 38)),
    "当前抽取结果": (RESULT_HEADERS, (752, 26, 344, 46)),
    "抽取中提示": (LIST_UPDATE_STATES, (538, 174, 206, 35)),
    "清单更新提示标题": (LIST_UPDATE_STATES, (538, 174, 206, 35)),
    "清单更新提示关闭文字": (LIST_UPDATE_STATES, (554, 511, 172, 35)),
    "百抽说明文字": ({"draw100_help"}, (419, 615, 359, 34)),
    "百抽说明关闭叉号": ({"draw100_help"}, (1224, 11, 31, 31)),
    "关闭圣杯获得": ({"jp_grail"}, (410, 627, 467, 39)),
    "抽取结果返回文字": (set(RESULT_HEADERS), (33, 21, 61, 32)),
    "抽取结果返回按钮灰色": ({"empty_dialogue", "partial_dialogue", "stuck_dialogue"}, (18, 8, 153, 64)),
    "底部对话": (set(), (60, 570, 1140, 115)),
    "抽取结果返回按钮可用": ({"result1", "result2"}, (33, 21, 61, 32)),
    "奖品剩余为零": ({"empty"}, (763, 142, 12, 22)),
    "重置奖池按钮": ({"empty"}, (1066, 165, 89, 35)),
    "重置奖池确认文案": ({"reset_confirm"}, (527, 192, 220, 31)),
    "确认重置": ({"reset_confirm"}, (818, 531, 71, 35)),
    "关闭重置完成提示": ({"reset_complete"}, (539, 203, 203, 34)),
    "关闭提示按钮": ({"reset_complete"}, (594, 538, 92, 36)),
    "重置后恢复抽奖": ({"pool2"}, (762, 143, 31, 25)),
    # The tutorial shows a bright illustration of the same button.
    "批量按钮亮字": ({"pool2", "pool_hundred", "pool_remainder", "draw100_help"}, (374, 426, 137, 49)),
    "百抽数量": ({"pool2", "pool_hundred", "draw100_help"}, (379, 427, 130, 52)),
    "连续兑换提示": ({"pool_hundred", "draw100_help"}, (345, 399, 145, 24)),
    "生成按钮文字": ({"pool_remainder"}, (397, 480, 66, 24)),
    "剩余批量数量": ({"pool_remainder"}, (393, 433, 74, 30)),
    "单抽按钮亮字": ({"pool1", "pool_remainder"}, (98, 428, 91, 46)),
    "单抽数量": ({"pool1", "pool_remainder"}, (105, 432, 84, 38)),
}
TICKET_COUNTS = {"pool1": 202, "empty": 200, "pool2": 200, "pool_hundred": 200, "no_tickets": 0,
                 "jp_ten": 20, "jp_selected": 20, "jp_hundred": 200}
# The click must fall inside the box for the control, not a sibling And predicate.
TRANSITIONS = {
    "main": ("活动报酬入口", "selector"),
    "selector": ("选择最终物资补给作战", "pool1"),
    "pool1": ("单抽数量", "result1"),
    "result1": ("抽取结果返回文字", "empty"),
    "empty": ("重置奖池按钮", "reset_confirm"),
    "reset_confirm": ("确认重置", "reset_complete"),
    "reset_complete": ("关闭提示按钮", "pool2"),
    "pool2": ("百抽数量", "result2"),
    "result2": ("抽取结果返回文字", "no_tickets"),
}
OVERLAY_TRANSITIONS = {
    "empty_dialogue": ("底部对话", "list_update_repeat"),
    "partial_dialogue": ("底部对话", "result2"),
    "stuck_dialogue": ("底部对话", "stuck_dialogue"),
    "list_update": ("清单更新提示关闭文字", "draw100_help"),
    "list_update_repeat": ("清单更新提示关闭文字", "result2"),
    "draw100_help": ("百抽说明关闭叉号", "result1"),
}
REMAINDER_TRANSITION = ("剩余批量数量", "result2")
JP_TRANSITIONS = {
    "jp_shop": ("袜子兑换页签", "jp_ten"),
    "jp_selected": ("袜子兑换页签", "jp_ten"),
    "jp_ten": ("十抽数量", "jp_result"),
    "jp_update": ("清单更新提示关闭文字", "jp_result"),
    "jp_update10": ("清单更新提示关闭文字", "jp_help"),
    "jp_help": ("百抽说明关闭叉号", "jp_result10"),
    "jp_result10": ("抽取结果返回文字", "jp_hundred"),
    "jp_hundred": ("百抽数量", "jp_result"),
    "jp_jackpot": ("关闭大奖预告", "jp_grail"),
    "jp_grail": ("关闭圣杯获得", "jp_result"),
    "jp_result": ("抽取结果返回文字", "no_tickets"),
}
JP_BUTTONS = {
    "活动报酬入口": (1105, 8, 159, 66), "袜子兑换页签": (647, 122, 193, 34),
    "十抽数量": (375, 402, 118, 54), "抽取结果返回文字": (77, 16, 63, 51),
    "清单更新提示关闭文字": (470, 505, 340, 44),
    "关闭大奖预告": (508, 531, 265, 64), "关闭圣杯获得": (408, 625, 473, 45),
    "百抽说明关闭叉号": (1215, 0, 65, 67), "百抽数量": (362, 405, 143, 50),
}


@cache
def jp_frame(state):
    """Use real JP templates at observed positions, including the adjacent exchange tab."""
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    def stamp(name, x, y, layer="jp"):
        path = LOTTERY_IMAGES / f"{name}_{layer}.png"
        image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        height, width = image.shape[:2]
        frame[y:y+height, x:x+width] = image

    if state == "main":
        stamp("reward", 1123, 22)
    if state in {"jp_shop", "jp_selected", "jp_ten", "jp_hundred", "no_tickets", "jp_wrong_tab", "jp_dimmed"}:
        if state != "jp_dimmed":
            frame[8:72, 18:171] = 245
        stamp("close_pool", 70, 28)
        if state == "jp_wrong_tab":
            stamp("socks_tab", 1005, 125)
        else:
            stamp("socks_tab" if state == "jp_shop" else "socks_tab_selected", 647, 125)
    if state in {"jp_selected", "jp_ten", "jp_hundred", "no_tickets"}:
        stamp("draw_detail", 437, 674)
        stamp("remaining", 594, 232)
        if state == "jp_hundred":
            stamp("draw_hold", 341, 376)
            stamp("draw100", 365, 422)
            stamp("get_present", 324, 454)
        elif state != "no_tickets":
            stamp("draw_ten", 378, 405)
            stamp("get_present", 324, 454)
    if state in {"jp_result", "jp_result10", "jp_full"}:
        frame[8:72, 18:171] = 245
        stamp("result_return", 77, 16)
    if state == "jp_full":
        stamp("giftbox_move", 837, 546)
    if state in {"jp_jackpot", "jp_other_notice"}:
        stamp("result_title", 763, 5)
        stamp("close_notice", 580, 541)
        if state == "jp_jackpot":
            stamp("jackpot_hint", 471, 289)
    if state == "jp_grail":
        stamp("grail_get", 428, 490)
    if state in {"jp_update", "jp_update10", "jp_title_only", "jp_tap_only"}:
        stamp("result_title", 763, 5)
        if state != "jp_tap_only":
            stamp("lineup_update", 618, 169)
        if state != "jp_title_only":
            stamp("tap_close", 550, 508)
    if state == "jp_help":
        stamp("draw100_help", 204, 608)
        stamp("draw100_help_close", 1228, 16, "cn")
        stamp("draw100", 448, 347)
    if state == "jp_result10":
        stamp("result_title", 756, 5)
        stamp("draw100", 333, 369)
    if state == "jp_result":
        stamp("result_title", 747, 5)
        stamp("draw_ten", 346, 351)
    return frame


class LotteryScreen(CustomController):
    def __init__(self, opening, full_after_draw, *, stuck_first_draw=False, result2_returns_required=1,
                 result1_disabled_checks=0, remainder_quantity=97, remainder_suffix="个",
                 exhausted_balance=0, exhausted_balance_source=None, result_balance_noise=None,
                 jp_reward=None, pool_delay=0):
        super().__init__()
        self.state = opening
        self.jp_reward = jp_reward
        self.pool_delay = pool_delay
        self.full_after_draw = full_after_draw
        self.stuck_first_draw = stuck_first_draw
        self.result2_returns_required = result2_returns_required
        self.result2_returns = 0
        self.result1_disabled_checks = result1_disabled_checks
        self.ticket_counts = {
            **TICKET_COUNTS,
            "pool_remainder": remainder_quantity * 2 + 1,
            "no_tickets": exhausted_balance,
        }
        if result_balance_noise is not None:
            self.ticket_counts["result1"] = result_balance_noise
        self.exhausted_balance_source = exhausted_balance_source
        self.insufficient_hits = []
        self.ocr_text = {
            **OCR_TEXT_OBSERVATIONS,
            "剩余批量数量": {"pool_remainder": f"{remainder_quantity}{remainder_suffix}"},
        }
        self.actions = []
        self.notice_checks = []
        self.task_steps = []
        self.unexpected = []
        self.use_touch = opening in {"pool_hundred", "jp_update10"}
        self.pressed = None
        self.hundred_hold_hits = 0

    def connect(self): return True
    def request_uuid(self): return "lottery-screen-simulation"
    def get_features(self):
        return MaaControllerFeatureEnum.UseMouseDownAndUpInsteadOfClick if self.use_touch else 0

    def screencap(self):
        if self.jp_reward:
            if self.state == "jp_ten" and self.pool_delay:
                self.pool_delay -= 1
                return jp_frame("black")
            return jp_frame(self.state)
        return np.zeros((720, 1280, 3), dtype=np.uint8)

    def touch_down(self, contact, x, y, pressure):
        self.pressed = (contact, x, y)
        return True

    def touch_up(self, contact):
        if self.pressed is None or self.pressed[0] != contact:
            self.unexpected.append((self.state, "touch up", contact))
            return False
        _, x, y = self.pressed
        self.pressed = None
        if self.state != "pool_hundred":
            return self.click(x, y)
        left, top, width, height = LEAF_OBSERVATIONS["百抽数量"][1]
        if not (left <= x < left + width and top <= y < top + height):
            self.unexpected.append((self.state, "touch down", x, y))
            return False
        self.actions.append("长按百抽")
        self.state = "list_update_repeat"
        return True

    def click(self, x, y):
        transition = OVERLAY_TRANSITIONS.get(self.state) or TRANSITIONS.get(self.state)
        if self.jp_reward:
            transition = ("活动报酬入口", self.jp_reward) if self.state == "main" else JP_TRANSITIONS.get(self.state)
        if self.state == "pool_remainder":
            transition = REMAINDER_TRANSITION
        if transition is not None:
            control, destination = transition
            left, top, width, height = JP_BUTTONS[control] if self.jp_reward else LEAF_OBSERVATIONS[control][1]
            if left <= x < left + width and top <= y < top + height:
                if self.state == "result1" and self.result1_disabled_checks:
                    self.unexpected.append((self.state, "disabled return", x, y))
                    return False
                self.actions.append(control)
                if control == "袜子兑换页签" and self.pool_delay is None:
                    return True  # The shop stays visible, even after a successful tap.
                if self.stuck_first_draw and self.state == "pool1":
                    return True
                if self.state == "result2":
                    self.result2_returns += 1
                    if self.result2_returns < self.result2_returns_required:
                        return True
                if self.full_after_draw and self.state in {"pool1", "jp_ten"}:
                    self.state = "jp_full" if self.jp_reward else "full"
                else:
                    self.state = destination
                return True
        self.unexpected.append((self.state, x, y))
        return False


def instrument_recognition(recognition, node, jp=False):
    """Keep production And/Or tests and substitute only image/OCR evidence."""
    kind = recognition["type"]
    if jp and kind in ("TemplateMatch", "ColorMatch"):
        return recognition
    if kind in ("And", "Or"):
        children = recognition["param"]["all_of" if kind == "And" else "any_of"]
        for child in children:
            if isinstance(child, dict):
                child["recognition"] = instrument_recognition(child["recognition"], node, jp)
        return recognition
    param = recognition.get("param", {})
    return {"type": "Custom", "param": {
        "custom_recognition": "lottery_simulated_leaf",
        "custom_recognition_param": {
            "node": node.removeprefix(PREFIX),
            "expected": param.get("expected", []),
            "roi": param.get("roi"),
            "only_rec": param.get("only_rec", False),
        },
    }}


class LotteryReplayContext:
    def __init__(self, context, screen):
        self.context = context
        self.screen = screen

    def __getattr__(self, name):
        return getattr(self.context, name)

    def run_recognition(self, node, image):
        if node != PREFIX + "抽奖券读数":
            return self.context.run_recognition(node, image)
        if self.screen.exhausted_balance_source is not None and self.screen.state == "no_tickets":
            return None
        count = self.screen.ticket_counts.get(self.screen.state)
        return NS(hit=True, best_result=NS(text=str(count))) if count is not None else None

    def run_task(self, entry, *args, **kwargs):
        opening = self.screen.state
        detail = self.context.run_task(entry, *args, **kwargs)
        if entry == PREFIX + "连续抽取" and opening in {"pool_hundred", "jp_hundred"}:
            self.screen.hundred_hold_hits = self.context.get_hit_count(PREFIX + "长按百抽")
        self.screen.task_steps.append((entry, opening, bool(detail and detail.status.succeeded)))
        return detail


class LotteryPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        cls.addClassCleanup(jp_frame.cache_clear)
        cls.options = json.loads((ROOT / "assets/options/整理礼物盒.json").read_text("utf-8"))["option"]

    def replay(self, opening, *, full_after_draw=False, stuck_first_draw=False, result2_returns_required=1,
               result1_disabled_checks=0, missing_list_update_evidence=None, remainder_quantity=97,
               remainder_suffix="个", exhausted_balance=0, exhausted_balance_source=None, result_balance_noise=None,
               jp_reward=None, pool_delay=0, event="Auto"):
        screen = LotteryScreen(opening, full_after_draw, stuck_first_draw=stuck_first_draw,
                               result2_returns_required=result2_returns_required,
                               result1_disabled_checks=result1_disabled_checks,
                               remainder_quantity=remainder_quantity, remainder_suffix=remainder_suffix,
                               exhausted_balance=exhausted_balance, exhausted_balance_source=exhausted_balance_source,
                               result_balance_noise=result_balance_noise, jp_reward=jp_reward, pool_delay=pool_delay)
        jp = bool(jp_reward)
        events = self.options["整理礼物盒-无限池活动名"]
        choice = next(case for case in events["cases"] if case["name"] == event)
        outcomes = []

        class SimulatedLeaf(CustomRecognition):
            def analyze(self, context, argv):
                config = json.loads(argv.custom_recognition_param)
                name = config["node"]
                if name in NOTICE_LEAVES:
                    screen.notice_checks.append(name)
                if name == missing_list_update_evidence:
                    return None
                if (name == "抽取结果返回按钮可用" and screen.state == "result1"
                        and screen.result1_disabled_checks):
                    screen.result1_disabled_checks -= 1
                    return None
                if name == "抽奖券不足" and config["roi"]:
                    x, y, width, height = config["roi"]
                    source = "upper" if y < 100 else "lower"
                    if (screen.state == "no_tickets" and screen.exhausted_balance_source is not None
                            and source != screen.exhausted_balance_source):
                        return None
                    # The top-right cake balance is zero even when socks are available.
                    count = 0 if jp and source == "upper" else screen.ticket_counts.get(screen.state)
                    # In the real batched OCR, isolated digits may yield no detection box.
                    if count in (0, 1) and not config["only_rec"]:
                        return None
                    if count is None or not any(re.search(pattern, str(count)) for pattern in config["expected"]):
                        return None
                    screen.insufficient_hits.append((screen.state, source))
                    return x, y, width, height
                if name in screen.ocr_text:
                    text = screen.ocr_text[name].get(screen.state, "")
                    if not any(re.search(pattern, text) for pattern in config["expected"]):
                        return None
                scenes, box = LEAF_OBSERVATIONS.get(name, ((), None))
                return box if screen.state in scenes else None

        class RunLottery(CustomAction):
            def run(self, context, argv):
                outcomes.append(runtime.run_lottery(LotteryReplayContext(context, screen), screen))
                return CustomAction.RunResult(success=outcomes[-1] is not runtime.LotteryResult.FAILED)

        def layer(server):
            production = ROOT / f"assets/resource/{server}/pipeline/无限池.json"
            nodes = json.loads(production.read_text(encoding="utf-8"))
            for name, node in nodes.items():
                node.update(pre_delay=0, post_delay=0, timeout=300, rate_limit=1)
                if node.get("action", {}).get("type") == "LongPress":
                    node["action"]["param"]["duration"] = 1
                if "recognition" in node:
                    node["recognition"] = instrument_recognition(node["recognition"], name, jp)
            return nodes

        nodes = layer("base")
        nodes["整理礼物盒-已在礼物盒"] = {}
        nodes["主界面判断-main-ui"] = {}
        nodes["无弹窗"] = {}
        nodes["回放无限池"] = {"action": {"type": "Custom", "param": {"custom_action": "run_lottery_test"}}}

        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder)
            pipeline = package / "pipeline"
            pipeline.mkdir()
            if jp:
                shutil.copytree(LOTTERY_IMAGES, package / "image/无限池")
            (pipeline / "lottery.json").write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")
            resource = Resource()
            resource.register_custom_recognition("lottery_simulated_leaf", SimulatedLeaf())
            resource.register_custom_action("run_lottery_test", RunLottery())
            self.assertTrue(resource.post_bundle(package).wait().succeeded)
            if jp:
                overlay = package / "jp.json"
                overlay.write_text(json.dumps(layer("jp"), ensure_ascii=False), encoding="utf-8")
                self.assertTrue(resource.post_pipeline(overlay).wait().succeeded)
            self.assertTrue(screen.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, screen))
            now = 0.0

            def advance_timer(seconds):
                nonlocal now
                now += seconds

            with patch.object(runtime, "monotonic", lambda: now), patch.object(runtime, "sleep", advance_timer):
                result = tasker.post_task("回放无限池", choice.get("pipeline_override", {})).wait()
            tasker.post_stop().wait()

        self.assertEqual(screen.unexpected, [])
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(result.succeeded, outcomes[0] is not runtime.LotteryResult.FAILED)
        return outcomes[0], screen

    def test_enters_through_event_selector_draws_resets_and_stops_when_tickets_run_out(self):
        result, screen = self.replay("main")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.state, "no_tickets")
        self.assertEqual(screen.actions, [control for control, _ in TRANSITIONS.values()])
        self.assertEqual(screen.notice_checks, [])
        self.assertNotIn(RECOVERY_ENTRY, [entry for entry, _, _ in screen.task_steps])

    def test_event_choice_is_scoped_to_lottery_and_changes_reward_routing(self):
        switch = {case["name"]: case for case in self.options["整理礼物盒-无限池"]["cases"]}
        key = "整理礼物盒-无限池活动名"
        self.assertIn(key, switch["Yes"]["option"])
        self.assertNotIn(key, switch["No"].get("option", []))
        self.assertEqual((self.options[key]["type"], self.options[key]["default_case"]), ("select", "Auto"))
        for opening, jp_reward, event in (("selector", None, "Christmas2026"), ("jp_shop", "jp_shop", "FinalSupply")):
            with self.subTest(event=event):
                result, screen = self.replay(opening, jp_reward=jp_reward, event=event)
                self.assertIs(result, runtime.LotteryResult.FAILED)
                self.assertEqual(screen.actions, [])

    def test_jp_draw_balance_and_exhaustion_use_the_lower_sock_counter(self):
        path = ROOT / "assets/resource/jp/pipeline/无限池.json"
        nodes = json.loads(path.read_text("utf-8"))
        balance = nodes[PREFIX + "抽奖券读数"]["recognition"]["param"]["roi"]
        conditions = nodes[PREFIX + "抽奖券不足"]["recognition"]["param"]["all_of"]
        self.assertEqual(conditions[0], PREFIX + "结算后奖池已恢复")
        self.assertEqual(conditions[1]["recognition"]["param"]["roi"], balance)
        x, y, width, height = balance
        self.assertTrue(250 <= x <= 318 and 392 <= x + width < 440)
        self.assertTrue(530 <= y <= 553 and 571 <= y + height < 590)

    def test_jp_reward_entry_taps_either_socks_tab_once_and_waits_for_pool(self):
        for opening, page, event, delay in (
            ("main", "jp_shop", "Auto", 0),
            ("main", "jp_selected", "Christmas2026", 0),
            ("jp_shop", "jp_shop", "Christmas2026", 4),
        ):
            with self.subTest(opening=opening, page=page, event=event):
                result, screen = self.replay(opening, jp_reward=page, event=event, pool_delay=delay,
                                             exhausted_balance_source="lower")
                self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
                self.assertEqual(screen.state, "no_tickets")
                self.assertEqual(screen.insufficient_hits, [("no_tickets", "lower")])
                entry = ["活动报酬入口"] if opening == "main" else []
                self.assertEqual(screen.actions, entry + ["袜子兑换页签", "十抽数量", "抽取结果返回文字"])

    def test_jp_unavailable_or_stuck_reward_page_never_repeats_a_tap(self):
        for page in ("jp_shop", "jp_wrong_tab", "jp_dimmed"):
            with self.subTest(page=page):
                result, screen = self.replay("main", jp_reward=page, pool_delay=None)
                self.assertIs(result, runtime.LotteryResult.FAILED)
                self.assertEqual(screen.state, page)
                self.assertEqual(screen.actions, ["活动报酬入口"] + (["袜子兑换页签"] if page == "jp_shop" else []))

    def test_jp_result_can_be_resumed_without_tapping_the_draw_button_again(self):
        result, screen = self.replay("jp_result", jp_reward="jp_shop")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.actions, ["抽取结果返回文字"])

    def test_jp_lineup_update_requires_title_and_close_prompt(self):
        result, screen = self.replay("jp_update", jp_reward="jp_shop")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.actions, ["清单更新提示关闭文字", "抽取结果返回文字"])
        for page in ("jp_title_only", "jp_tap_only"):
            with self.subTest(page=page):
                result, screen = self.replay(page, jp_reward="jp_shop")
                self.assertIs(result, runtime.LotteryResult.FAILED)
                self.assertEqual(screen.actions, [])

    def test_jp_jackpot_waits_for_the_grail_and_tap_prompt(self):
        result, screen = self.replay("jp_jackpot", jp_reward="jp_shop")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.actions, ["关闭大奖预告", "关闭圣杯获得", "抽取结果返回文字"])
        result, screen = self.replay("jp_other_notice", jp_reward="jp_shop")
        self.assertIs(result, runtime.LotteryResult.FAILED)
        self.assertEqual(screen.actions, [])
        result, screen = self.replay("jp_grail", jp_reward="jp_shop", missing_list_update_evidence="关闭圣杯获得")
        self.assertIs(result, runtime.LotteryResult.FAILED)
        self.assertEqual(screen.actions, [])

    def test_jp_tenth_box_closes_help_then_draws_only_on_the_new_pool(self):
        result, screen = self.replay("jp_update10", jp_reward="jp_shop")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.actions, [
            "清单更新提示关闭文字", "百抽说明关闭叉号", "抽取结果返回文字", "百抽数量", "抽取结果返回文字",
        ])
        self.assertEqual(screen.hundred_hold_hits, 1)

    def test_jp_capacity_warning_takes_priority_over_the_bright_return_button(self):
        result, screen = self.replay("jp_shop", jp_reward="jp_shop", full_after_draw=True)
        self.assertIs(result, runtime.LotteryResult.BOX_FULL)
        self.assertEqual(screen.state, "jp_full")
        self.assertEqual(screen.actions, ["袜子兑换页签", "十抽数量"])

    def test_already_at_lottery_and_stops_on_full_gift_box_without_dismissing_it(self):
        result, screen = self.replay("pool1", full_after_draw=True)
        self.assertIs(result, runtime.LotteryResult.BOX_FULL)
        self.assertEqual(screen.state, "full")
        self.assertEqual(screen.actions, ["单抽数量"])

    def test_successful_click_without_screen_or_ticket_progress_does_not_click_again(self):
        result, screen = self.replay("pool1", stuck_first_draw=True)
        self.assertIs(result, runtime.LotteryResult.FAILED)
        self.assertEqual(screen.state, "pool1")
        self.assertEqual(screen.actions, ["单抽数量"])

    def test_result_page_that_needs_three_returns_recovers_and_finishes(self):
        result, screen = self.replay("main", result2_returns_required=3)
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.state, "no_tickets")
        self.assertEqual(screen.result2_returns, 3)
        self.assertEqual(screen.notice_checks, [])
        self.assertEqual(screen.actions, [control for control, _ in TRANSITIONS.values()]
                         + ["抽取结果返回文字", "抽取结果返回文字"])

    def test_waits_during_transition_when_return_is_neither_grey_nor_bright(self):
        result, screen = self.replay("main", result1_disabled_checks=3)
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.result1_disabled_checks, 0)
        self.assertEqual(screen.actions, [control for control, _ in TRANSITIONS.values()])

    def test_resumes_directly_from_an_existing_draw_result(self):
        result, screen = self.replay("result1", result1_disabled_checks=3)
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.state, "no_tickets")
        self.assertEqual(screen.actions, [control for control, _ in tuple(TRANSITIONS.values())[3:]])

    def test_resumes_after_closing_list_update_and_tutorial_without_clicking_the_example(self):
        result, screen = self.replay("list_update")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.state, "no_tickets")
        self.assertEqual(set(screen.notice_checks), NOTICE_LEAVES)
        self.assertIn((PREFIX + "连续抽取", "list_update", True), screen.task_steps)
        self.assertNotIn(RECOVERY_ENTRY, [entry for entry, _, _ in screen.task_steps])
        self.assertEqual(screen.actions, ["清单更新提示关闭文字", "百抽说明关闭叉号"]
                         + [control for control, _ in tuple(TRANSITIONS.values())[3:]])

    def test_hundred_draw_uses_long_press_and_closes_the_recurring_update(self):
        path = ROOT / "assets/resource/base/pipeline/无限池.json"
        nodes = json.loads(path.read_text(encoding="utf-8"))
        for name, duration in (("长按百抽", 20000), ("长按连续生成", 10000)):
            action = nodes[PREFIX + name]["action"]
            self.assertEqual(action["type"], "LongPress")
            self.assertEqual(action["param"]["duration"], duration)

        result, screen = self.replay("pool_hundred")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.state, "no_tickets")
        self.assertEqual(screen.hundred_hold_hits, 1)
        self.assertEqual(screen.actions, ["长按百抽", "清单更新提示关闭文字", "抽取结果返回文字"])
        self.assertIn((PREFIX + "连续抽取", "list_update_repeat", True), screen.task_steps)
        self.assertNotIn(RECOVERY_ENTRY, [entry for entry, _, _ in screen.task_steps])

    def test_does_not_dismiss_a_list_update_without_both_ocr_observations(self):
        for missing in ("清单更新提示标题", "清单更新提示关闭文字"):
            with self.subTest(missing=missing):
                result, screen = self.replay("list_update", missing_list_update_evidence=missing)
                self.assertIs(result, runtime.LotteryResult.FAILED)
                self.assertEqual(screen.state, "list_update")
                self.assertEqual(screen.actions, [])
                self.assertIn((RECOVERY_ENTRY, "list_update", False), screen.task_steps)

    def test_empty_result_needs_one_dialogue_tap_before_the_list_update(self):
        result, screen = self.replay("empty_dialogue")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.actions, ["底部对话", "清单更新提示关闭文字", "抽取结果返回文字"])
        self.assertNotIn(RECOVERY_ENTRY, [entry for entry, _, _ in screen.task_steps])

    def test_grey_return_advances_dialogue_with_prizes_remaining(self):
        result, screen = self.replay("partial_dialogue")
        self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
        self.assertEqual(screen.actions, ["底部对话", "抽取结果返回文字"])

    def test_persistent_grey_return_does_not_repeat_dialogue_tap(self):
        result, screen = self.replay("stuck_dialogue")
        self.assertIs(result, runtime.LotteryResult.FAILED)
        self.assertEqual(screen.actions, ["底部对话"])

    def test_return_dimmed_by_overlay_is_left_alone(self):
        result, screen = self.replay("empty_dimmed")
        self.assertIs(result, runtime.LotteryResult.FAILED)
        self.assertEqual(screen.actions, [])

    def test_draws_the_displayed_remaining_batch_before_falling_back_to_a_single_draw(self):
        for quantity, suffix in ((82, ""), (97, "个")):
            with self.subTest(ocr_text=f"{quantity}{suffix}"):
                result, screen = self.replay("pool_remainder", remainder_quantity=quantity, remainder_suffix=suffix)
                self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
                self.assertEqual(screen.state, "no_tickets")
                self.assertEqual(screen.actions, ["剩余批量数量", "抽取结果返回文字"])
                self.assertEqual(screen.notice_checks, [])

    def test_exhausted_pool_reads_an_isolated_digit_in_either_balance_region(self):
        for balance in (0, 1):
            for source in ("upper", "lower"):
                with self.subTest(balance=balance, source=source):
                    result, screen = self.replay(
                        "no_tickets", exhausted_balance=balance, exhausted_balance_source=source,
                    )
                    self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
                    self.assertEqual(screen.actions, [])
                    self.assertEqual(screen.insufficient_hits, [("no_tickets", source)])

    def test_zero_or_one_on_a_result_page_does_not_end_the_lottery(self):
        for balance in (0, 1):
            with self.subTest(balance=balance):
                result, screen = self.replay("result1", result_balance_noise=balance)
                self.assertIs(result, runtime.LotteryResult.EXHAUSTED)
                self.assertEqual(screen.state, "no_tickets")
                self.assertIn("百抽数量", screen.actions)
                self.assertNotIn(("result1", "upper"), screen.insufficient_hits)
                self.assertNotIn(("result1", "lower"), screen.insufficient_hits)
