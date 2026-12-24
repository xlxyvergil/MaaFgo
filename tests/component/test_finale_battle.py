"""终章选关与两种连续战斗入口的交接，使用合成列表和真实 MaaFramework。"""
import json
import time
import unittest
from types import SimpleNamespace

import cv2
import numpy as np
from maa.context import ContextEventSink
from maa.event_sink import NotificationType
from maa.tasker import Tasker

from test_interlude_reentry_framework import synthetic_home, template
from test_main_story_framework import FrameworkResources, ROOT, ScreenController
from finale_recognition import ATLAS_SPOTS, FinaleMapPoint, FinaleRetryMapPoint, label_key


def read(name):
    return json.loads((ROOT / "assets" / name).read_text(encoding="utf8"))


def place(image, name, x, y):
    patch = template(name)
    h, w = patch.shape[:2]
    image[y:y+h, x:x+w] = patch


class QuestList(ScreenController):
    def __init__(self, count, *, stuck=False, story=False, support=True, mark=None):
        super().__init__(np.zeros((720, 1280, 3), np.uint8))
        self.count, self.stuck, self.story, self.support = count, stuck, story, support
        self.selected = []
        self.offset = 0
        self.mark = mark

    def swipe(self, x1, y1, x2, y2, duration):
        if x1 >= 1250:
            self.offset = 0
        elif not self.stuck:
            distance = 374 if y1 - y2 > 300 else 93.5
            self.offset = min((self.count - 1) * 187, self.offset + distance)
        return super().swipe(x1, y1, x2, y2, duration)

    def screencap(self):
        frame = self.image.copy()
        if self.selected:
            if self.support:
                place(frame, "助战选择界面标记.png", 970, 9)
            return frame
        place(frame, "后退按钮.png", 29, 27)
        if not self.offset:
            place(frame, "chaldea_gate/每日任务-顶部滑块.png", 1240, 99)
        elif self.offset == (self.count - 1) * 187:
            place(frame, "chaldea_gate/每日任务-顶部滑块.png", 1240, 327 if self.count == 6 else 302)
        if self.mark:
            place(frame, "battle/上次执行.png", 624, self.mark)
        for i in range(self.count):
            y = 205 + 187 * i - round(self.offset)
            if 95 <= y <= 600:
                place(frame, "副本打开标记-感叹号.png", 1188, y)
        if self.story:
            place(frame, "CitLostbelt/终章-主线关卡.png", 781, 162)
        return frame

    def click(self, x, y):
        self.selected.append(1 + round((y - 196 + self.offset) / 187))
        return super().click(x, y)


class FinaleBattleTests(FrameworkResources, unittest.TestCase):
    def test_both_input_modes_use_the_same_target(self):
        task = read("tasks/终章.json")["task"][0]
        options = read("options/终章.json")["option"]
        self.assertIn("终章-选点方式", task["option"])
        self.assertNotIn("team_index", task["option"])
        self.assertNotIn("终章-地图点名称", task["option"])
        choices = options["终章-选点方式"]["cases"]
        self.assertEqual([case["option"] for case in choices], [["终章-已知点位"], ["终章-地图点名称"]])
        known = options["终章-已知点位"]["cases"]
        self.assertEqual([case["name"] for case in known], list(ATLAS_SPOTS))
        for option in [*known, options["终章-地图点名称"]]:
            config = option["pipeline_override"]["终章-地名中心"]["attach"]
            self.assertEqual(config["target"], option.get("name", "{map_position_name}"))

    def test_suffixes_and_separators(self):
        for i in range(1, 8):
            for label in (f"Ｌｏｓｔｂｅｌｔ／Ｎｏ．{i}", f"LostbeIt - N0 / {i}", f"No.{i}"):
                self.assertEqual(label_key(label), f"Lostbelt-No.{i}")
        for label in ("Lostbelt-NO_No.", "Lostbelt／NO＼No.", "Lostbelt-NO No.", "NO/No."):
            self.assertEqual(label_key(label), "Lostbelt-NO_No.")
        for label in ("Lostbelt-No.", "No.0", "Lostbelt-No.10", "1", "No.1/7", "No.1X",
                      "Lostbelt-No.4Lostbelt-No.3", "Lostbelt-No.*"):
            self.assertNotIn(label_key(label), ATLAS_SPOTS)
        self.assertEqual(label_key("迦勒底亞斯／內部"), label_key("迦勒底亞斯/内部"))
        self.assertNotEqual(label_key("A.B"), label_key("AxB"))

    def test_missing_number_stops_before_search(self):
        for value in ("", "Lostbelt-No.", "1", "Lostbelt-NO_No.", "迦勒底亚斯内部外围"):
            context = SimpleNamespace(get_node_data=lambda node: {"attach": {"target": value}})
            argv = SimpleNamespace(custom_recognition_param='{"invalid_target":true}')
            stopped = FinaleMapPoint().analyze(context, argv)
            self.assertEqual(stopped is not None, value in ("", "Lostbelt-No.", "1"))

    @staticmethod
    def recognize(target, items, panel=False, retry=None, atlas=None):
        calls = []

        def run(node, image, override=None):
            calls.append((node, override))
            rows = items if override is None else retry
            return SimpleNamespace(hit=bool(rows), filtered_results=rows)

        context = SimpleNamespace(
            run_recognition=run, clone=lambda: context,
            get_node_data=lambda node: {"attach": {"target": target}},
        )
        params = {"atlas": atlas} if atlas else ({"panel": True} if panel else None)
        argv = SimpleNamespace(image=None, custom_recognition_param=json.dumps(params))
        return FinaleMapPoint().analyze(context, argv), calls

    def test_zoomed_map_requires_matching_label_near_expected_edge_position(self):
        expected = {
            "迦勒底亚斯内部外围": ("top", 647, 229),
            "Lostbelt-No.1": ("top", 884, 479),
            "Lostbelt-No.2": ("bottom", 949, 196),
            "Lostbelt-No.3": ("bottom", 788, 407),
            "Lostbelt-No.4": ("bottom", 501, 407),
            "Lostbelt-No.5": ("bottom", 331, 201),
            "Lostbelt-No.6": ("top", 388, 486),
            "Lostbelt-No.7": ("top", 640, 370),
            "Lostbelt-NO_No.": ("bottom", 640, 438),
        }
        for name, (edge, x, y) in expected.items():
            with self.subTest(target=name):
                for mode in ("known", "top", "bottom"):
                    hit, calls = self.recognize(name, [], atlas=mode)
                    self.assertEqual(hit is not None, mode in ("known", edge))
                    self.assertFalse(calls)
                label = SimpleNamespace(text=name.replace("-", "／"), box=[x-62, y-7, 120, 15])
                point, calls = self.recognize(name, [], retry=[label], atlas="read")
                self.assertEqual(list(point.box), [x-2, y, 1, 1])
                self.assertEqual(len(calls), 1)
                roi = calls[0][1]["终章-地图地名"]["recognition"]["param"]["roi"]
                self.assertEqual(roi, [x-100, y-33, 200, 66])
                wrong = SimpleNamespace(text="No.4" if name.endswith("3") else "No.3", box=label.box)
                for retry in ([], [wrong], [label, label]):
                    self.assertIsNone(self.recognize(name, [], retry=retry, atlas="read")[0])
        for mode in ("known", "top", "bottom", "read"):
            self.assertEqual(self.recognize("其他地点", [], atlas=mode), (None, []))

    def test_center_requires_one_match(self):
        item = SimpleNamespace(box=[587, 345, 232, 34], text="迦勒底亚斯内部外围")
        for n in range(3):
            point, _ = self.recognize(item.text, [item] * n)
            if n == 1:
                self.assertEqual(list(point.box), [703, 362, 1, 1])
            else:
                self.assertIsNone(point)

    def test_map_and_panel_verify_the_same_number_even_if_ocr_splits_it(self):
        items = [SimpleNamespace(text="Lostbelt/", box=[265, 475, 100, 22]),
                 SimpleNamespace(text="No.3", box=[370, 475, 55, 22])]
        for panel in (False, True):
            point, calls = self.recognize("Lostbelt-No.3", items, panel)
            self.assertEqual(list(point.box), [345, 486, 1, 1])
            self.assertEqual(calls, [("终章-列表地名" if panel else "终章-地图地名", None)])
            self.assertIsNone(self.recognize("Lostbelt-No.4", items, panel)[0])

    def test_atlas_projection_requires_fresh_label_before_clicking(self):
        def item(name, x, y):
            return SimpleNamespace(text=name, box=[x-65, y-10, 130, 20])

        anchors = [item("Lostbelt-No.1", 802, 193), item("Lostbelt-No.6", 470, 197)]
        merged = item("Lostbelt/No.4Lostbelt/No.3", 652, 520)
        target = "Lostbelt-No.3"
        for retry in ([], [item("Lostbelt-No.4", 740, 520)], [item("Lostbelt-No.3", 550, 520)]):
            point, calls = self.recognize(target, [*anchors, merged], retry=retry)
            self.assertIsNone(point)
            self.assertEqual(len(calls), 2)
        point, calls = self.recognize(target, [*anchors, merged], retry=[item("Lostbelt/No.3", 740, 520)])
        self.assertEqual(list(point.box), [740, 520, 1, 1])
        x, y, w, h = calls[1][1]["终章-地图地名"]["recognition"]["param"]["roi"]
        self.assertTrue(x < 740 < x+w and y < 520 < y+h and w <= 300 and h <= 88)
        self.assertEqual(len(self.recognize(target, anchors, panel=True)[1]), 1)
        self.assertEqual(len(self.recognize(target, anchors[:1])[1]), 1)

    def run_task(self, controller, mode, overrides, *, start_timeout=250):
        task = read("tasks/终章.json")["task"][0]
        override = task["pipeline_override"]
        modes = read("options/战斗方式.json")["option"]["battle_mode"]["cases"]
        override.update(next(c for c in modes if c["name"] == mode)["pipeline_override"])
        override.update(overrides)
        # 战斗入口只记录交接，不执行出击。
        for key in ("执行战斗结束", "全局-战前吃体力"):
            override[key] = {"enabled": False}
        for key in ("原生自动战斗_多次入口", "执行bbc战斗"):
            override[key] = {"action": {"type": "DoNothing"}, "next": []}
        for key in [*read("resource/base/pipeline/终章.json"), "通用战斗调度",
                    "执行章节导航", "执行bbc战斗", "原生自动战斗_多次入口", "战斗完成信息", "bbc弹窗信息输出"]:
            override.setdefault(key, {}).update(pre_delay=0, post_delay=0, rate_limit=10, timeout=250)
        override["执行章节导航"]["timeout"] = start_timeout

        events = []

        class Actions(ContextEventSink):
            def on_node_action(self, context, noti_type, detail):
                if noti_type == NotificationType.Succeeded:
                    events.append(detail.name)

        resource = self.resource("cn")
        self.assertTrue(resource.register_custom_recognition("finale_map_point", FinaleMapPoint()))
        self.assertTrue(resource.register_custom_action("finale_retry_map_point", FinaleRetryMapPoint()))
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        tasker.add_context_sink(Actions())
        try:
            job = tasker.post_task(task["entry"], override)
            deadline = time.monotonic() + 10
            while not job.status.done and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(job.status.succeeded, events)
            self.assertNotIn("执行队伍选择", events)
            self.assertNotIn("队伍选择", events)
            return events
        finally:
            tasker.post_stop().wait()

    def run_list(self, controller, position, mode, *, resume=False):
        cases = read("options/终章.json")["option"]["终章-副本顺序"]["cases"]
        self.assertEqual(cases[position - 1]["name"], f"第{position}个")
        return self.run_task(controller, mode, {
            **cases[position - 1].get("pipeline_override", {}),
            "执行章节导航": {"next": ["终章-核对地点"]},
            "终章-列表地名确认": {"recognition": {"type": "DirectHit"}},
            **({"终章-重进上次执行": {"enabled": True}} if resume else {}),
        })

    def test_start_on_support_or_formation_hands_off_once_without_navigation(self):
        class LoadingScreen(ScreenController):
            def __init__(self, frame, delay):
                super().__init__(frame)
                self.remaining = delay

            def screencap(self):
                if self.remaining:
                    self.remaining -= 1
                    return np.zeros_like(self.image)
                return super().screencap()

        for mode, engine in (("native", "原生自动战斗_多次入口"), ("bbc", "执行bbc战斗")):
            for node, name, x, y, delay in (
                ("终章-助战确认", "助战选择界面标记.png", 970, 9, 0),
                ("终章-助战确认", "助战选择界面标记.png", 974, 11, 5),
                ("终章-编队确认", "battle/开始任务.png", 1101, 649, 0),
                ("终章-编队确认", "battle/战斗开始.png", 1097, 653, 5),
            ):
                with self.subTest(mode=mode, page=node, delay=delay):
                    frame = np.zeros((720, 1280, 3), np.uint8)
                    place(frame, name, x, y)
                    screen = LoadingScreen(frame, delay)
                    events = self.run_task(screen, mode, {
                        "地图导航": {"action": {"type": "StopTask"}},
                    }, start_timeout=4000)
                    self.assertLess(events.index(node), events.index(engine), events)
                    self.assertEqual([e for e in events if e in ("原生自动战斗_多次入口", "执行bbc战斗")], [engine])
                    self.assertFalse({"地图导航", "回主界面", "终章-查找地点", "终章-进入副本"} & set(events), events)
                    self.assertFalse(screen.clicks or screen.swipes)

    def test_unconfirmed_start_falls_back_to_navigation_without_battle(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        # 单个 NPC 标记和详情弹窗中的开始按钮均不足以确认当前页面。
        place(frame, "support/助战NPC.png", 1060, 205)
        place(frame, "battle/开始任务.png", 650, 530)
        screen = ScreenController(frame)
        events = self.run_task(screen, "native", {"地图导航": {"action": {"type": "StopTask"}}})
        self.assertEqual(events[-1], "地图导航", events)
        self.assertFalse({"终章-转地图导航", "终章-编队确认", "终章-助战确认", "原生自动战斗_多次入口"} & set(events))
        self.assertFalse(screen.clicks or screen.swipes)

    def test_start_on_finale_map_skips_navigation_otherwise_navigates(self):
        home = synthetic_home()
        place(home, "CitLostbelt/终章.png", 779, 353)
        other = np.zeros_like(home)
        place(other, "菜单2.png", 1124, 627)
        place(other, "map/UI隐藏.png", 1032, 639)
        finale, raid = other.copy(), other.copy()
        place(finale, "CitLostbelt/终章-空洞天球理论.png", 701, 5)
        place(raid, "CitLostbelt/终章-追忆战标题.png", 655, 4)

        class StartScreen(ScreenController):
            def click_key(self, keycode):
                if keycode != 111 or self.image is not other:
                    return False
                self.image = home
                return True

            def click(self, x, y):
                if self.image is home and 779 <= x < 960 and 353 <= y < 415:
                    self.image = finale
                return super().click(x, y)

        # 使用真实的任务入口、地图识别和导航，到达选点节点即停止。
        overrides = {"终章-查找地点": {"action": {"type": "StopTask"}}}
        for node in ("地图导航", "地图导航-从主界面开始", "幕间-导航列表归位", "地图导航-终章主界面入口",
                     "回主界面", "主界面判断-main-ui", "主界面判断-返回", "无弹窗", "初始化界面"):
            overrides[node] = dict(pre_delay=0, post_delay=0, repeat_delay=0, post_wait_freezes=0)
        for mode, start in (("native", finale), ("bbc", raid), ("native", other), ("bbc", home)):
            direct = start is finale or start is raid
            with self.subTest(mode=mode, direct=direct):
                screen = StartScreen(start)
                events = self.run_task(screen, mode, overrides)
                self.assertEqual(events[-2:], ["地图导航-终章确认地图", "终章-查找地点"], events)
                self.assertEqual(events.count("回主界面"), int(start is other), events)
                self.assertEqual(events.count("地图导航-终章主界面入口"), int(not direct), events)
                if direct:
                    self.assertNotIn("地图导航", events)
                    self.assertFalse(screen.clicks or screen.swipes)

    @staticmethod
    def raid_tutorial_frames():
        raid = np.zeros((720, 1280, 3), dtype=np.uint8)
        place(raid, "菜单2.png", 1124, 627)
        place(raid, "map/UI隐藏.png", 1032, 639)
        place(raid, "CitLostbelt/终章-追忆战标题.png", 655, 4)
        pages = []
        for title, x, y, button, bx, by in (
            ("空想树弱化", 556, 35, "battle/教程前进.png", 1058, 651),
            ("牵绊威力", 392, 35, "CitLostbelt/终章-说明关闭.png", 1225, 12),
            ("玛修宝具", 176, 50, "CitLostbelt/终章-说明关闭.png", 1225, 12),
        ):
            frame = np.zeros_like(raid)
            place(frame, f"CitLostbelt/终章-{title}.png", x + 4, y + 3)
            place(frame, button, bx - 3, by + 4)
            pages.append(frame)
        return pages, raid

    def test_slow_finale_entry_handles_tutorial_before_first_map(self):
        pages, raid = self.raid_tutorial_frames()
        home = synthetic_home()
        place(home, "CitLostbelt/终章.png", 779, 353)
        middle = np.zeros_like(home)
        place(middle, "ordealcall/oc.png", 1029, 4)
        place(middle, "CitLostbelt/终章.png", 777, 174)
        entries = ["地图导航-终章主界面入口", "地图导航-终章二次入口"]
        tutorial = ["终章-说明前进", "终章-牵绊说明关闭", "终章-玛修说明关闭"]
        navigation = read("resource/base/pipeline/地图导航-主线.json")
        finale = read("resource/base/pipeline/终章.json")
        for node in entries:
            self.assertEqual(navigation[node]["timeout"], 60000)
        for node in tutorial:
            self.assertEqual(finale[node]["timeout"], 30000)

        class LoadingScreen(ScreenController):
            remaining = 0

            def click(self, x, y):
                self.image = sequence[len(self.clicks)]
                self.remaining = 2
                return super().click(x, y)

            def screencap(self):
                if self.remaining:
                    self.remaining -= 1
                    return np.zeros_like(self.image)
                return super().screencap()

        for via_middle in (False, True):
            with self.subTest(via_middle=via_middle):
                sequence = ([middle] if via_middle else []) + pages + [raid]
                screen = LoadingScreen(home)
                overrides = {
                    "执行章节导航": {"next": ["地图导航-终章"]},
                    "终章-查找地点": {"action": {"type": "StopTask"}},
                }
                for node in entries:
                    overrides[node] = dict(pre_delay=0, post_delay=0, rate_limit=10, timeout=1000)
                events = self.run_task(screen, "native", overrides)
                expected = entries[:2 if via_middle else 1] + tutorial + ["地图导航-终章确认地图", "终章-查找地点"]
                self.assertEqual(events[-len(expected):], expected)
                self.assertEqual(len(screen.clicks), len(sequence))
                self.assertFalse(screen.swipes)

    def test_raid_tutorial_requires_matching_title_and_button(self):
        pages, raid = self.raid_tutorial_frames()

        class Tutorial(ScreenController):
            def click(self, x, y):
                self.image = [pages[1], pages[2], raid][len(self.clicks)]
                return super().click(x, y)

        for after_map in (False, True):
            with self.subTest(after_map=after_map):
                screen = Tutorial(pages[0])
                overrides = {"终章-查找地点": {"action": {"type": "StopTask"}}}
                if after_map:
                    # 实机先命中地图，选点前才出现说明。关闭后停在第二次地图确认。
                    overrides = {
                        "执行章节导航": {"next": ["终章-查找地点"]},
                        "地图导航-终章确认地图": {"action": {"type": "StopTask"}},
                    }
                events = self.run_task(screen, "native", overrides)
                index = events.index("终章-说明前进")
                self.assertEqual(events[index:index + 4], [
                    "终章-说明前进", "终章-牵绊说明关闭", "终章-玛修说明关闭", "地图导航-终章确认地图",
                ])
                self.assertEqual(len(screen.clicks), 3)
                self.assertTrue(1050 <= screen.clicks[0][0] < 1215 and 650 <= screen.clicks[0][1] < 700)
                self.assertTrue(all(1220 <= x < 1270 and 10 <= y < 62 for x, y in screen.clicks[1:]))
                self.assertFalse(screen.swipes)

        # 第一页标题配第二页的关闭按钮时不能执行任何点击或启动地图轮巡。
        wrong = pages[0].copy()
        wrong[640:] = 0
        wrong[:80, 1200:] = pages[1][:80, 1200:]
        screen = ScreenController(wrong)
        events = self.run_task(screen, "native", {
            "执行章节导航": {"next": ["终章-查找地点"]},
            "终章-地名不完整": {"enabled": False},
        })
        self.assertEqual(events[-1], "终章-地点未打开")
        self.assertFalse(screen.clicks or screen.swipes)

    def test_selected_row_hands_off_once_after_support(self):
        for position in range(1, 7):
            mode = "native" if position % 2 else "bbc"
            with self.subTest(position=position, mode=mode):
                screen = QuestList(6, mark=128)
                events = self.run_list(screen, position, mode)
                self.assertEqual(screen.selected, [position], events)
                self.assertTrue(880 <= screen.clicks[0][0] <= 940)
                self.assertEqual(events.count("终章-列表复位"), int(position != 6))
                self.assertEqual(len(screen.swipes), 5 if position == 6 else 1 + 2 * max(0, position - 2))
                for key, engine in (("原生自动战斗_多次入口", "native"), ("执行bbc战斗", "bbc")):
                    self.assertEqual(events.count(key), int(mode == engine), events)
                    if engine == mode:
                        self.assertLess(events.index("终章-助战确认"), events.index(key))

    def test_reopen_prefers_mark_and_same_card_info_before_any_swipe(self):
        for position, mark, row in ((6, 128, 1), (5, 316, 2), (4, 128, 1), (6, 495, 3)):
            with self.subTest(position=position, mark=mark):
                screen = QuestList(6, mark=mark)
                events = self.run_list(screen, position, "native", resume=True)
                self.assertIn("终章-重进上次执行", events)
                self.assertEqual(screen.selected, [row])
                self.assertFalse(screen.swipes)

    def test_reopen_without_valid_mark_uses_configured_position(self):
        graph = read("resource/base/pipeline/终章.json")
        self.assertEqual(graph["终章-第六关滑到底"]["post_delay"], 2000)
        for position, mark in ((4, None), (5, 215), (6, None), (6, 215)):
            with self.subTest(position=position, mark=mark):
                screen = QuestList(6, mark=mark)
                events = self.run_list(screen, position, "native", resume=True)
                self.assertNotIn("终章-重进上次执行", events)
                self.assertEqual(screen.selected, [position])
                if position == 6:
                    self.assertEqual(screen.swipes, [(975, 535, 975, 136)] * 5)
                else:
                    self.assertEqual(screen.swipes[0], (1257, 126, 1257, 94))

    @staticmethod
    def point_frame(name="Lostbelt-No.1", x=534, y=418):
        raid = FinaleBattleTests.raid_tutorial_frames()[1]
        cv2.putText(raid, name, (x, y), cv2.FONT_HERSHEY_SIMPLEX, .9, (255, 255, 255), 2, cv2.LINE_AA)
        return raid

    def run_point(self, screen, entry="终章-打开地点"):
        cases = read("options/终章.json")["option"]["终章-副本顺序"]["cases"]
        return self.run_task(screen, "native", {
            **cases[4]["pipeline_override"],
            "执行章节导航": {"next": [entry]},
            "终章-地名中心": {"attach": {"target": "Lostbelt-No.1"}},
        })

    def test_retry_rechecks_map_and_replays_the_selected_row_only_once(self):
        moved = self.point_frame(x=798, y=490)

        class Map(ScreenController):
            panel = None

            def screencap(self):
                if not self.panel:
                    return super().screencap()
                frame = self.panel.screencap()
                if not self.panel.selected:
                    cv2.putText(frame, "Lostbelt-No.1", (225, 498), cv2.FONT_HERSHEY_SIMPLEX,
                                .9, (255, 255, 255), 2, cv2.LINE_AA)
                    if not rows and first_mark:
                        place(frame, "battle/上次执行.png", 624, first_mark)
                    if rows and not self.panel.swipes and reopened_mark:
                        place(frame, "battle/上次执行.png", 624, reopened_mark)
                return frame

            def click(self, x, y):
                if self.panel:
                    self.panel.click(x, y)
                    rows.extend(self.panel.selected)
                    if len(rows) <= returns:
                        self.panel = None
                        self.image = moved
                elif miss and not self.clicks:
                    self.image = moved
                else:
                    self.panel = QuestList(6)
                return super().click(x, y)

            def swipe(self, x1, y1, x2, y2, duration):
                if x1 < 1250:  # 排除打开列表后的滚动条归顶。
                    self.panel.swipe(x1, y1, x2, y2, duration)
                return super().swipe(x1, y1, x2, y2, duration)

        for miss, returns, first_mark, reopened_mark in (
            (False, 0, 0, 0), (True, 0, 0, 0), (False, 1, 0, 0), (False, 2, 0, 0), (True, 1, 0, 0),
            (False, 1, 0, 128), (False, 1, 128, 128), (False, 1, 316, 0), (False, 1, 316, 316),
            (True, 0, 128, 0),
        ):
            with self.subTest(miss=miss, returns=returns, marks=(first_mark, reopened_mark)):
                rows = []
                screen = Map(self.point_frame())
                events = self.run_point(screen)
                retry = int(miss or returns > 0)
                self.assertEqual(events.count("终章-补点地点"), retry, events)
                self.assertEqual(events.count("终章-重进上次执行"), int(bool(reopened_mark)), events)
                expected = [5]
                if not miss and returns:
                    expected.append({128: 1, 316: 2}.get(reopened_mark, 5))
                self.assertEqual(rows, expected, events)
                self.assertEqual(events.count("终章-列表复位"), expected.count(5))
                self.assertEqual(len(screen.clicks), 1 + retry + len(rows))
                self.assertAlmostEqual(screen.clicks[0][0], 618, delta=6)
                if retry:
                    self.assertAlmostEqual(screen.clicks[1 if miss else 2][0], 882, delta=6)
                success = returns + miss <= 1
                self.assertEqual(events.count("原生自动战斗_多次入口"), int(success), events)
                if not success:
                    self.assertEqual(events[-1], "终章-未进入助战")

    def test_zoomed_retry_stops_after_second_miss(self):
        screen = ScreenController(self.point_frame(x=798, y=490))
        events = self.run_point(screen, "终章-坐标选点")
        self.assertEqual(events.count("终章-坐标选点"), 1)
        self.assertEqual(events[-2:], ["终章-补点地点", "终章-地点未打开"])
        self.assertEqual(len(screen.clicks), 2)
        self.assertFalse(screen.swipes)

    def test_retry_requires_same_visible_point_and_no_foreground(self):
        class ChangedScreen(ScreenController):
            def click(self, x, y):
                self.image = changed
                return super().click(x, y)

        overlays = {
            "后退按钮.png": (29, 27),
            "副本打开标记-感叹号.png": (1188, 205),
            "助战选择界面标记.png": (970, 9),
            "友情召唤/仓满关闭.png": (594, 545),
            "apple_gold.png": (318, 119),
        }
        for case in ("地点变化", "地图消失", *overlays):
            with self.subTest(case=case):
                changed = self.point_frame("Lostbelt-No.2" if case == "地点变化" else "Lostbelt-No.1")
                if case == "地图消失":
                    changed[600:] = 0
                elif case in overlays:
                    place(changed, case, *overlays[case])
                screen = ChangedScreen(self.point_frame())
                events = self.run_point(screen)
                self.assertEqual(events[-1], "终章-地点未打开", events)
                self.assertEqual(len(screen.clicks), 1)
                self.assertFalse(screen.swipes)

    def test_stop_never_returns_to_battle_dispatch(self):
        for position, screen, reason in (
            (1, QuestList(1, story=True), "终章-主线关卡"),
            (2, QuestList(1), "终章-未找到副本"),
            (3, QuestList(4, stuck=True), "终章-未确认翻行"),
            (5, QuestList(4), "终章-未找到副本"),
            (6, QuestList(5), "终章-未确认第六关"),
            (6, QuestList(6, stuck=True), "终章-未确认第六关"),
            (6, QuestList(6, story=True), "终章-主线关卡"),
            (1, QuestList(1, support=False), "终章-未进入助战"),
        ):
            with self.subTest(position=position, reason=reason):
                events = self.run_list(screen, position, "native")
                self.assertEqual(events[-1], reason, events)
                self.assertEqual(screen.selected, [1] if not screen.support else [])
                self.assertNotIn("原生自动战斗_多次入口", events)
                self.assertNotIn("战斗完成信息", events)
