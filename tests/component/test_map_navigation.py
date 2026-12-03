"""用内存控制器验证地图导航的主界面准备和抵达交接。"""
import json
import time
import unittest

import numpy as np
from maa.tasker import Tasker

from test_interlude_reentry_framework import read_image, synthetic_home
from test_main_story_framework import FrameworkResources, ROOT, ScreenController


class NavigationController(ScreenController):
    def __init__(self, start, can_return, can_open, can_scroll):
        home = synthetic_home()
        destination = np.zeros_like(home)
        destination[200:284, 400:583] = home[2:86, 5:188]
        self.pages = {
            "home": home,
            "map": read_image(ROOT / "tests/fixtures/interlude/cn_map_without_interlude_return.png"),
            "destination": destination,
        }
        self.page = start
        self.can_return = can_return
        self.can_open = can_open
        self.can_scroll = can_scroll
        self.events = []
        super().__init__(self.pages[start])

    def screencap(self):
        return self.pages[self.page].copy()

    def click_key(self, keycode):
        self.events.append((self.page, "key", keycode))
        if self.page == "map" and keycode == 111 and self.can_return:
            self.page = "home"
        return True

    def click(self, x, y):
        if self.page == "home" and (x, y) == (440, 310):
            self.events.append((self.page, "open"))
            if self.can_open:
                self.page = "destination"
            return True
        if self.page == "home" and x >= 1227 and 75 <= y < 150:
            self.events.append((self.page, "initialize"))
            return True
        self.events.append((self.page, "unexpected click", x, y))
        return False

    def swipe(self, x1, y1, x2, y2, duration):
        self.events.append((self.page, "swipe", x1, y1, x2, y2))
        return self.can_scroll and self.page == "home" and x1 == x2 == 929 and y1 < y2


class MapNavigationFrameworkTests(FrameworkResources, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        document = json.loads((ROOT / "assets/tasks/地图导航.json").read_text(encoding="utf-8"))
        cls.task = document["task"][0]

    def run_navigation(self, start, *, can_return=True, can_open=True, can_scroll=True, succeeds=True):
        resource = self.resource("cn")
        controller = NavigationController(start, can_return, can_open, can_scroll)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))

        overrides = {name: dict(node) for name, node in self.task["pipeline_override"].items()}
        fast_nodes = (
            "地图导航", "地图导航-从主界面开始", "地图导航-选择目的地", "幕间-导航列表归位",
            "回主界面", "主界面判断-main-ui", "主界面判断-返回", "回主界面的指引", "无弹窗",
            "有弹窗返回", "初始化界面",
        )
        for name in fast_nodes:
            overrides.setdefault(name, {}).update(
                pre_delay=0, post_delay=0, repeat_delay=0, post_wait_freezes=0,
                timeout=600, rate_limit=10,
            )
        overrides["地图导航-选择目的地"]["next"] = ["测试地图导航-打开目的地"]
        overrides["测试地图导航-打开目的地"] = {
            "action": {"type": "Click", "param": {"target": [440, 310, 1, 1]}},
            "next": ["测试地图导航-目的地界面"], "on_error": ["地图导航-未抵达"],
            "post_delay": 0, "timeout": 600, "rate_limit": 10,
        }
        overrides["测试地图导航-目的地界面"] = {
            "recognition": {"type": "TemplateMatch", "param": {
                "template": "main_ui.png", "roi": [400, 200, 183, 84], "threshold": 0.95,
            }},
            "next": ["地图导航-抵达"], "post_delay": 0,
        }
        job = tasker.post_task(self.task["entry"], overrides)
        deadline = time.monotonic() + 8
        try:
            while not job.status.done and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(job.status.done, "地图导航未在预期时间结束")
            self.assertEqual(job.status.succeeded, succeeds, controller.events)
        finally:
            tasker.post_stop().wait()
        return controller

    def assert_home_to_destination(self, controller):
        reset_count = 4
        self.assertEqual(controller.events[-(reset_count + 1):], [
            *([("home", "swipe", 929, 130, 929, 600)] * reset_count),
            ("home", "open"),
        ])

    def test_already_home_only_resets_and_opens_selected_destination(self):
        controller = self.run_navigation("home")
        self.assert_home_to_destination(controller)
        self.assertEqual(len(controller.events), 5)
        self.assertEqual(controller.page, "destination")

    def test_returns_from_map_before_resetting_the_right_list(self):
        controller = self.run_navigation("map")
        self.assertEqual(controller.events[0], ("map", "key", 111))
        self.assertTrue(all(event[1] == "initialize" for event in controller.events[1:-5]))
        self.assert_home_to_destination(controller)
        self.assertEqual(controller.page, "destination")

    def test_return_timeout_fails_without_scrolling_or_opening_a_destination(self):
        controller = self.run_navigation("map", can_return=False, succeeds=False)
        expected_count = self.task["pipeline_override"]["主界面判断-返回"]["max_hit"]
        self.assertEqual(controller.events, [("map", "key", 111)] * expected_count)

    def test_unconfirmed_destination_fails(self):
        controller = self.run_navigation("home", can_open=False, succeeds=False)
        self.assert_home_to_destination(controller)
        self.assertEqual(controller.page, "home")

    def test_failed_list_reset_stops_before_opening_a_destination(self):
        controller = self.run_navigation("home", can_scroll=False, succeeds=False)
        self.assertTrue(controller.events)
        self.assertTrue(all(event[1] == "swipe" for event in controller.events))
        self.assertEqual(controller.page, "home")

    def test_jp_ordeal_call_intermediate_screen_clicks_only_the_selected_chapter(self):
        resource = self.resource("jp")
        templates = ROOT / "assets/resource/base/image/ordealcall"
        title = read_image(templates / "oc.png")
        entry = "测试地图导航-奏章中转页"
        chapter_row = "地图导航-奏章二次入口"
        overrides = {
            entry: {"next": [chapter_row], "timeout": 750, "on_error": []},
            chapter_row: {"next": [], "on_error": [], "post_delay": 0},
            "地图导航-主线目标章节": {
                "recognition": {"param": {"template": "ordealcall/平面之月.png"}},
            },
        }
        for has_title, chapter, should_click in (
            (True, "平面之月", True),
            (False, "平面之月", False),
            (True, "伊底", False),
        ):
            with self.subTest(has_title=has_title, chapter=chapter):
                screen = np.zeros((720, 1280, 3), dtype=np.uint8)
                if has_title:
                    screen[8:8 + title.shape[0], 800:800 + title.shape[1]] = title
                badge = read_image(templates / f"{chapter}.png")
                x, y = 1044, 148
                height, width = badge.shape[:2]
                screen[y:y + height, x:x + width] = badge
                controller = ScreenController(screen)
                self.assertTrue(controller.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                try:
                    job = tasker.post_task(entry, overrides).wait()
                    self.assertEqual(job.succeeded, should_click)
                finally:
                    tasker.post_stop().wait()
                self.assertEqual(len(controller.clicks), int(should_click))
                for clicked_x, clicked_y in controller.clicks:
                    self.assertTrue(x <= clicked_x < x + width and y <= clicked_y < y + height)
