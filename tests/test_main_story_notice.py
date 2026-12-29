"""主线公告关闭必须执行叶子动作，并先于背景地图判断。"""
import unittest

from test_main_story import MAP, runner
from main_story_action import StoryRunner, StoryStopped
from strengthening_action import StrengtheningRunner


class NoticeRoutingTests(unittest.TestCase):
    def test_dubai_confirmation_cannot_fall_through_to_start_or_generic_close(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic):
                r, c = runner(config={"server": "cn", "auto_handle_restrictions": automatic})
                c.nodes["资源包配置"]["attach"]["loaded_resource_package"] = "cn"
                image = {"主线-迪拜通知底板", "主线-迪拜地图标题", "进本-编队提示-点击开始", "进本-普通告知弹窗关闭"}
                with self.assertRaisesRegex(StoryStopped, "迪拜弹窗"):
                    r.interrupt(image, entering=True)
                self.assertEqual((c.actions, c.tasks), ([], []))

    def test_dubai_handler_requires_the_cn_story_task_and_cn_assets(self):
        counter = "主线-迪拜计数提升继续"
        for server, layer, kind, matched in (("cn", "cn", StoryRunner, True),
                                             ("jp", "cn", StoryRunner, False),
                                             ("cn", "base", StoryRunner, False),
                                             ("cn", "cn", StrengtheningRunner, False)):
            with self.subTest(server=server, layer=layer, kind=kind):
                r, c = runner(config={"server": server}, runner_type=kind)
                c.nodes["资源包配置"]["attach"]["loaded_resource_package"] = layer
                self.assertEqual(r._dubai_notice({counter}), matched)
                self.assertEqual(c.actions, [(counter, {})] if matched else [])

    def test_missing_notice_ocr_cannot_click_a_background_start(self):
        for clue in ({"主线-迪拜通知底板"}, {"主线-迪拜通知单按钮", "主线-迪拜观光通知关闭"}):
            for page in (None, "进本-队伍确认"):
                r, c = runner(config={"server": "cn", "auto_handle_restrictions": True})
                c.nodes["资源包配置"]["attach"]["loaded_resource_package"] = "cn"
                with self.assertRaisesRegex(StoryStopped, "迪拜弹窗"):
                    r.interrupt(clue | {"进本-编队提示-点击开始"}, entering=True, confirmed_page=page)
                self.assertEqual((c.tasks, c.actions), ([], []))

    def test_early_returns_still_observe_the_transition_to_a_new_counter(self):
        from unittest.mock import patch

        r, c = runner(config={"server": "cn"})
        c.nodes["资源包配置"]["attach"]["loaded_resource_package"] = "cn"
        name = "主线-迪拜计数提升继续"
        self.assertTrue(r.interrupt({name}))
        with patch.object(r, "_handle_restricted_formation", return_value=True):
            for _ in range(2):
                self.assertTrue(r.interrupt(set(), forming=True))
        self.assertTrue(r.interrupt({name}))
        self.assertEqual(c.actions, [(name, {}), (name, {})])

    def test_counter_is_clicked_once_until_it_disappears(self):
        r, c = runner(config={"server": "cn"})
        c.nodes["资源包配置"]["attach"]["loaded_resource_package"] = "cn"
        name = "主线-迪拜计数提升继续"
        self.assertTrue(r.interrupt({name}))
        with self.assertRaisesRegex(StoryStopped, "停止重复"):
            r.interrupt({name})
        self.assertFalse(r.interrupt(set()))
        with self.assertRaisesRegex(StoryStopped, "停止重复"):
            r.interrupt({name})
        self.assertFalse(r.interrupt(set()))
        self.assertFalse(r.interrupt(set()))
        self.assertTrue(r.interrupt({name}))
        self.assertEqual(c.actions, [(name, {}), (name, {})])
        self.assertEqual((r.completed, r.battles), (0, 0))

    def test_partial_notice_blocks_generic_actions_even_on_confirmed_page(self):
        r, c = runner(config={"server": "cn", "auto_handle_restrictions": True})
        c.nodes["资源包配置"]["attach"]["loaded_resource_package"] = "cn"
        for evidence in ({"主线-迪拜观光通知正文"}, {"主线-迪拜通知底板", "主线-迪拜地图标题"}):
            with self.assertRaisesRegex(StoryStopped, "迪拜弹窗"):
                r.interrupt(evidence | {"进本-编队提示-点击开始"}, entering=True, confirmed_page="进本-队伍确认")
        self.assertEqual((c.actions, c.tasks), ([], []))

    def test_notice_before_visible_map_during_settlement(self):
        name = "主线-右上公告关闭"
        r, c = runner([MAP | {name}, MAP, MAP])
        r.settle()
        self.assertEqual([n for n, _ in c.actions], [name])
        self.assertEqual(c.tasks, [])

    def test_notice_in_each_stage(self):
        name = "主线-右上公告关闭"
        for flags in ({}, {"entering": True}, {"forming": True}):
            with self.subTest(flags=flags):
                r, c = runner()
                self.assertTrue(r.interrupt({name}, **flags))
                self.assertEqual([n for n, _ in c.actions], [name])
                self.assertEqual(c.nodes[name]["action"]["type"], "Click")

    def test_ordinary_notice_uses_click_leaf_not_dispatcher(self):
        name = "进本-普通告知弹窗关闭"
        r, c = runner()
        self.assertTrue(r.interrupt({name, "进本-关闭告知弹窗"}))
        self.assertEqual([n for n, _ in c.actions], [name])
        self.assertEqual(c.nodes[name]["action"]["type"], "Click")

    def test_map_without_notice_has_no_click(self):
        r, c = runner()
        self.assertFalse(r.interrupt(MAP))
        self.assertEqual(c.actions, [])


if __name__ == "__main__":
    unittest.main()
