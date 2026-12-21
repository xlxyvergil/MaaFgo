"""SE.RA.PH 主线与道具兑换，使用模拟画面验证支付条件。"""

from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from test_main_story import Context
from main_interlude_action import MainInterludeAction, SeraphRunner
from main_story_action import StoryStopped, StoryQuestRetry, StoryRunner
from seraph_shop import SeraphShop


KEY = "大门钥匙(猫)"
PREFIX = "深海电脑乐土-"


class ShopContext(Context):
    def run_recognition(self, name, image, pipeline_override=None):
        self.recognitions.append(name)
        field = name.removeprefix(PREFIX)
        text = image.get(field)
        if not text:
            return NS(hit=False)
        row = NS(box=[794, 315, 104, 21])
        return NS(hit=True, box=row.box, filtered_results=[row], best_result=NS(text=text))


def shop_frames():
    shop = {"商店": True, "樱纸币": True, "余额": "0", "主线钥匙": True, "剩余一次": True,
            "商品名": "大门钥匙（猫）", "列表价格": "300", "主线-列表后退": True}
    currency = {"纸币确认标题": True, "单价": True, "增加": True, "确认纸币兑换": True}
    receipt = {"成功获得": True, "关闭获得": True}
    return [
        {"地图": True, "交换道具": True}, shop, shop,
        currency, currency, dict(currency, 获得="300", 支出="300,000"),
        {"成功获得": True}, receipt, dict(shop, 余额="300"),
        {"确认主线钥匙": True, "钥匙支付纸币": True, "钥匙名": KEY, "钥匙价格": "300", "确认钥匙兑换": True},
        receipt, shop,
    ]


def setup_runner(frames=()):
    ctx = ShopContext(frames)
    ctx.nodes["主线物语-配置"] = {"attach": {"story": "seraph"}}
    runner = MainInterludeAction().create_runner(ctx)
    now = [0.]
    runner.clock = lambda: now[0]
    runner.sleep = lambda seconds: now.__setitem__(0, now[0] + seconds)
    return runner


class SeraphTests(unittest.TestCase):
    def test_centered_arrow_skips_multiscale_only_outside_bb(self):
        runner = setup_runner()
        image = {"居中箭头": True, "主线-地图NEXT": True}
        self.assertEqual(runner.map_target(image)[0], PREFIX + "居中箭头")
        self.assertNotIn("主线-地图NEXT", runner.ctx.recognitions)
        self.assertIsNone(runner.map_target(dict(image, 当前BB=True)))
        self.assertEqual(runner.map_target({"闭幕问号": True})[0], PREFIX + "闭幕问号")

    def test_heart_location_alone_cannot_confirm_the_last_quest(self):
        panel = {"列表": True, "主线-列表NEXT": True, "唯一之心": True, "亮色标题": True}
        runner = setup_runner([panel])
        with self.assertRaisesRegex(StoryStopped, "电子之海"):
            runner.enter(None)
        self.assertFalse(runner.ctx.actions)

    def test_heart_locked_backs_out_once_without_visiting_shop(self):
        panel = {"列表": True, "主线-列表NEXT": True, "唯一之心": True, "主线-列表后退": True}
        runner = setup_runner([panel, panel])
        runner.exchange_keys = True
        with self.assertRaisesRegex(StoryQuestRetry, "前置战斗"):
            runner.enter(None)
        with self.assertRaisesRegex(StoryStopped, "前置战斗"):
            runner.enter(None)
        self.assertFalse(runner.final_battle)
        self.assertNotIn(PREFIX + "关卡条件", runner.ctx.recognitions)
        self.assertEqual(runner.ctx.actions, [("主线-列表后退", {})])

    def test_heart_requires_successful_settlement(self):
        panel = {"列表": True, "主线-列表NEXT": True, "唯一之心": True, "亮色标题": True, "BB终点": True}
        runner = setup_runner([panel, panel])
        with patch.object(runner, "locate", side_effect=[True, True]), \
                patch.object(StoryRunner, "enter", return_value="battle"), \
                patch.object(runner, "fight"), \
                patch.object(runner, "settle", side_effect=[StoryQuestRetry("重试"), None]) as settle:
            self.assertIn("唯一之心", runner.run())
        self.assertEqual(settle.call_count, 2)
        self.assertEqual((runner.completed, runner.battles), (1, 1))

    def test_retry_does_not_mark_unrelated_battle_as_final(self):
        panel = {"列表": True, "主线-列表NEXT": True, "唯一之心": True, "亮色标题": True, "BB终点": True}
        runner = setup_runner([panel])
        with patch.object(runner, "locate", side_effect=[True, None, StoryStopped("找不到下一关")]), \
                patch.object(StoryRunner, "enter", return_value="battle"), \
                patch.object(runner, "fight", side_effect=[StoryQuestRetry("重试"), None]), \
                patch.object(runner, "settle"):
            with self.assertRaisesRegex(StoryStopped, "找不到下一关"):
                runner.run()
        self.assertFalse(runner.final_battle)

    def test_bb_ignores_locked_next_and_searches_for_open_stage(self):
        runner = setup_runner()
        swipes = iter(runner.map_swipe_nodes())
        locked = {"当前BB": True, "主线-地图NEXT": True}
        self.assertIsNone(runner.map_target(locked))
        self.assertEqual(next(swipes), PREFIX + "BB向下查找")
        self.assertEqual(runner.map_target(dict(locked, BB开放点=True))[0], PREFIX + "BB开放点")
        self.assertNotIn("主线-地图NEXT", runner.ctx.recognitions)
        self.assertEqual(runner.map_target({"主线-地图NEXT": True})[0], "主线-地图NEXT")

    def test_epilogue_handles_bb_reward_and_navigates_only_after_terminal(self):
        home = {"地图导航-主界面": True}
        reward = {"关闭BB详情": True}
        runner = setup_runner([home])
        self.assertFalse(runner.story_end_screen(home))
        self.assertFalse(runner.interrupt(reward, entering=True))

        def epilogue(_target):
            self.assertTrue(runner.story_end_screen(home))
            self.assertFalse(runner.interrupt(reward))
            self.assertTrue(runner.interrupt(reward, entering=True))
            return "story"

        with patch.object(StoryRunner, "enter", side_effect=epilogue):
            runner.enter_unlocked({"终幕末节": True}, NS(box=[710, 205, 1, 1]))
        self.assertFalse(runner.epilogue)
        self.assertEqual([name for name, _ in runner.ctx.actions], [PREFIX + "关闭BB详情"])
        self.assertIn("地图导航-主线物语下翻", runner.ctx.cleared)
        self.assertEqual([name for name, _ in runner.ctx.tasks], ["地图导航-深海电脑乐土"])

    def test_close_shop_after_story_without_reentering(self):
        shop = {"闭幕商店": True}
        runner = setup_runner([shop])
        self.assertTrue(runner.story_end_screen(shop))
        with patch.object(StoryRunner, "enter", return_value="story"):
            runner.enter_unlocked({}, NS(box=[710, 205, 1, 1]))
        self.assertEqual([name for name, _ in runner.ctx.actions], [PREFIX + "闭幕商店"])
        self.assertFalse(runner.ctx.tasks)

    def test_lock_requires_explicit_opt_in_and_is_not_clicked(self):
        panel = {"列表": True, "主线-列表NEXT": True, "关卡条件": "拥有大门钥匙（猫）后开放"}
        runner = setup_runner([panel] * 3)
        self.assertIsInstance(runner, SeraphRunner)
        with self.assertRaisesRegex(StoryStopped, "自动兑换主线钥匙"):
            runner.enter(None)
        runner.exchange_keys = True
        with patch.object(SeraphShop, "unlock", return_value=KEY) as unlock:
            with self.assertRaises(StoryQuestRetry):
                runner.enter(None)
            unlock.assert_called_once_with((KEY,), panel)
            with self.assertRaisesRegex(StoryStopped, "已兑换"):
                runner.enter(None)
            self.assertEqual(unlock.call_count, 1)
        self.assertFalse(runner.ctx.actions)

    def test_dual_key_rechecks_after_each_purchase(self):
        panel = {"列表": True, "主线-列表NEXT": True, "关卡条件": "拥有大门钥匙（滑轨）&铃鹿之钥后开放"}
        runner = setup_runner([panel, panel])
        runner.exchange_keys = True
        with patch.object(SeraphShop, "unlock", side_effect=["铃鹿之钥", "大门钥匙(滑轨)"]) as unlock:
            for candidates in (("大门钥匙(滑轨)", "铃鹿之钥"), ("大门钥匙(滑轨)",)):
                with self.assertRaises(StoryQuestRetry):
                    runner.enter(None)
                unlock.assert_called_with(candidates, panel)
        self.assertEqual(runner.completed, 0)

    def test_sold_out_row_never_triggers_payment(self):
        sold = dict(shop_frames()[1], 剩余一次=False)
        runner = setup_runner([sold] * 15)
        with self.assertRaisesRegex(StoryStopped, "未找到可兑换"):
            SeraphShop(runner).find_key((KEY,), sold)
        self.assertNotIn(PREFIX + "商品名", runner.ctx.recognitions)
        self.assertTrue(all(name == PREFIX + "商店下滑" for name, _ in runner.ctx.actions))

    def test_fresh_marker_only_and_no_generic_story_fallback(self):
        runner = setup_runner([{"列表": True}, {"列表": True, "主线-列表NEXT": True, "亮色标题": True}])
        with self.assertRaisesRegex(StoryStopped, "下一个"):
            runner.enter(NS(box=[700, 203, 1, 1]))
        self.assertIsNone(runner.map_target({"主线-地图提亚马特": True}))
        with patch.object(StoryRunner, "enter", return_value="story") as enter:
            runner.enter(None)
            self.assertEqual(enter.call_args.args[0].box, [794, 315, 104, 21])
        self.assertNotIn(PREFIX + "关卡条件", runner.ctx.recognitions)

    def test_unknown_dimmed_row_is_not_clicked(self):
        runner = setup_runner([{"列表": True, "主线-列表NEXT": True}])
        with self.assertRaisesRegex(StoryStopped, "开放条件"):
            runner.enter(None)
        self.assertFalse(runner.ctx.actions)

    def test_no_task_panel_requires_kp_and_close(self):
        runner = setup_runner()
        panel = {"空列表": True, "主线-列表后退": True}
        self.assertFalse(runner.interrupt(panel))
        self.assertTrue(runner.interrupt(dict(panel, KP=True)))
        self.assertEqual(runner.ctx.actions, [("主线-列表后退", {})])

    def test_exact_purchase_waits_out_subtitle(self):
        runner = setup_runner(shop_frames())
        SeraphShop(runner).unlock((KEY,), {"主线-列表后退": True})
        self.assertEqual([name.removeprefix(PREFIX) for name, _ in runner.ctx.actions], [
            "主线-列表后退", "交换道具", "樱纸币", "增加", "增加", "确认纸币兑换",
            "关闭获得", "主线钥匙", "确认钥匙兑换", "关闭获得", "主线-列表后退",
        ])

    def test_existing_balance_skips_qp_exchange(self):
        frames = shop_frames()
        runner = setup_runner([frames[0], *frames[8:]])
        SeraphShop(runner).unlock((KEY,), {"主线-列表后退": True})
        self.assertNotIn((PREFIX + "确认纸币兑换", {}), runner.ctx.actions)
        self.assertIn((PREFIX + "确认钥匙兑换", {}), runner.ctx.actions)

    def test_bad_payment_data_cannot_confirm(self):
        for index, field, value in [
            (1, "列表价格", "100,000"), (2, "余额", "300"), (5, "获得", "100"),
            (5, "支出", "30,000"), (5, "单价", False), (8, "余额", "0"),
            (9, "钥匙名", "大门钥匙（手肘）"), (9, "钥匙价格", "500"), (9, "钥匙支付纸币", False),
        ]:
            with self.subTest(field=field):
                frames = shop_frames()
                frames[index] = {**frames[index], field: value}
                runner = setup_runner(frames)
                with self.assertRaises(StoryStopped):
                    SeraphShop(runner).unlock((KEY,), {"主线-列表后退": True})
                self.assertNotIn((PREFIX + "确认钥匙兑换", {}), runner.ctx.actions)
                if index <= 5:
                    self.assertNotIn((PREFIX + "确认纸币兑换", {}), runner.ctx.actions)
