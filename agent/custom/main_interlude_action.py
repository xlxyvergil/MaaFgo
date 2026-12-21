"""主线物语的终点与活动专用界面，单场仍使用自动推主线。"""

import re

from maa.agent.agent_server import AgentServer

import mfaalog
from main_story_action import (
    MainStoryAction, StoryMapTargetNotFound, StoryQuestRetry, StoryRunner, StoryStopped,
)
from seraph_shop import SeraphShop, read_text


class InterludeRunner(StoryRunner):
    task_name = "自动主线物语"

    def reset_navigation(self):
        for name in ("地图导航-主线查找入口", "地图导航-主线物语归位", "地图导航-主线物语下翻"):
            self.ctx.clear_hit_count(name)

    def dismiss_card_reward(self, image):
        for node in ("虚数大海战-收取卡片奖励", "虚数大海战-关闭奖励详情"):
            if result := self.reco(node, image):
                self.action(node, result)
                return True
        return False


class ImaginaryVoyageRunner(InterludeRunner):
    story_name = "虚数大海战 幻想急航"

    def __init__(self, context):
        super().__init__(context)
        self.finished = False
        self.final_story = False
        self.scan_goal = None
        self.exploring_abyss = False
        self.search_shadows = False
        self.recentered = False

    def reset_restriction_state(self):
        super().reset_restriction_state()
        self.scripted_sortie = False
        self.torpedo_final = False

    def frame(self):
        image = super().frame()
        if self.reco("虚数大海战-服务器维护", image):
            raise StoryStopped("游戏显示“服务器维护中”，无法继续推进。请在维护结束后登录国服，进入“虚数大海战 幻想急航”并重新启动【自动主线物语】。")
        return image

    def panel(self, image):
        return bool(self.reco("虚数大海战-副本列表", image)) or (
            bool(self.reco("虚数大海战-地图标题", image)) and (
                super().panel(image) or bool(self.reco("虚数大海战-普通敌影列表", image))
            )
        )

    def on_map(self, image):
        return bool(self.reco("虚数大海战-地图", image))

    def reco(self, name, image):
        result = super().reco(name, image)
        if name != "主线-地图NEXT" or not result:
            return result
        best = (getattr(result, "raw_detail", None) or {}).get("best") or {}
        scale = (best.get("detail") or {}).get("scale")
        if scale not in (0.75, 1.0):
            return result
        # 缩放后的通用点击点可能还在蓝色标志上。每次重试都用同帧的船体复核。
        x, y, _, _ = result.box
        if not (55 <= x <= 1230 and y <= 545):
            return result
        node = "虚数大海战-鹦鹉螺号船身"
        ship = self.ctx.run_recognition(node, image, pipeline_override={
            node: {"recognition": {"param": {"roi": [x - 55, y, 100, min(90, 605 - y)]}}},
        })
        if ship and ship.hit:
            return ship
        if scale == 1.0 and y >= 65:
            node = "虚数大海战-主线敌影"
            enemy = self.ctx.run_recognition(node, image, pipeline_override={
                node: {"recognition": {"param": {"roi": [x - 36, y - 26, 72, 94]}}},
            })
            if enemy and enemy.hit:
                return enemy
        return result

    def map_target(self, image):
        next_node = "主线-地图NEXT"
        abyss = self.scan_goal is None and self.reco("虚数大海战-当前深渊", image)
        if abyss:
            if key := self.reco("虚数大海战-幕外入口", image):
                # 未开放的漩涡也会显示 NEXT。只在本图标右上角复核数量，
                # 不借用相邻敌影和漂流物的角标。箭头浮动，落点取图标中心。
                self.exploring_abyss = True
                x, y, w, h = key.box
                badge = "虚数大海战-幕外开放角标"
                count = self.ctx.run_recognition(badge, image, pipeline_override={
                    badge: {"recognition": {"param": {"roi": [x + 32, y - 40, 56, 60]}}},
                })
                if count and count.hit and (marker := self.reco(next_node, image)):
                    mx, my, _, _ = marker.box
                    if x <= mx < x + w and y - 58 <= my < y + h:
                        return next_node, key
        if self.exploring_abyss:
            if not abyss:
                raise StoryStopped("未能确认当前海域是“深渊”。请在地图右侧选择“深渊”，再重新启动【自动主线物语】。")
            node = "虚数大海战-深渊扫描"
            if result := self.reco(node, image):
                return node, result
            return None
        if self.scan_goal is None:
            if result := self.reco(next_node, image):
                return next_node, result
            if not self.recentered and abyss:
                if back := self.reco("虚数大海战-返回管理室", image):
                    return "虚数大海战-返回管理室", back
            goal = self.points("虚数大海战-下个局面点数", image)
            if goal is None:
                return None
            points = self.points("虚数大海战-当前探查点数", image)
            if points is None:
                return None
            if points >= goal:
                # 第四幕结束后地图缩小，NEXT 可能整个藏在右侧海域按钮后面。
                if not self.recentered and (back := self.reco("虚数大海战-返回管理室", image)):
                    return "虚数大海战-返回管理室", back
                return None
            self.scan_goal = goal
        else:
            points = self.points("虚数大海战-当前探查点数", image)
            if points is not None and points >= self.scan_goal:
                self.scan_goal = None
                result = self.reco(next_node, image)
                return (next_node, result) if result else None
        for node in ("虚数大海战-漂流物图标", "虚数大海战-可扫描地格"):
            if result := self.reco(node, image):
                return node, result
        node = "虚数大海战-普通敌影图标"
        if self.search_shadows and (result := self.reco(node, image)):
            return node, result
        return None

    def map_target_opened(self, image):
        # 新海域的支援通知和扫描器解锁公告可能在点击地图点之后才依次出现。
        # 交回外层先关公告，不能把公告下方透出的地图当成点击失败。
        if any(self.reco(node, image) for node in (
            "主线-右上公告关闭", "虚数大海战-关闭海域通知",
            "虚数大海战-新扫描器说明", "虚数大海战-选择刑部结界扫描", "虚数大海战-漂流物列表",
        )) or self.panel(image):
            return True
        if self.reco("虚数大海战-扫描方式", image):
            raise StoryStopped("已打开“海域扫描”，但未能识别“刑部结界扫描”。请检查第一项扫描方式是否可用，处理后重新启动【自动主线物语】。")
        return False

    def open_panel(self, result, node="主线-地图NEXT"):
        if node == "虚数大海战-返回管理室":
            self.reopen_map()
            return
        super().open_panel(result, node)

    def map_swipe_nodes(self):
        # 第五幕结算时地图先出现，NEXT 稍后才浮现。首次漏检先原地等一轮，
        # 让 locate 重新检查弹窗和标记，避免把刚出现的关卡滑出屏幕。
        if self.scan_goal is None and not self.exploring_abyss:
            yield "全局空节点"
        if self.exploring_abyss:
            # 船在右下，先向深渊中部和上方探查，再保留完整轮巡。
            yield from ("巡-初始化上滑",) * 2
        else:
            yield from ("虚数大海战-向右下查找",) * 3
        yield from super().map_swipe_nodes()

    def locate(self):
        self.search_shadows = False
        self.recentered = False
        try:
            return super().locate()
        except StoryMapTargetNotFound:
            if self.exploring_abyss:
                raise StoryStopped("深渊中未找到幕外关卡或可扫描的绿色地格。请检查右侧是否选中“深渊”，将地图移到可扫描区域后重试。")
            if self.scan_goal is None:
                raise
        self.search_shadows = True
        mfaalog.info(f"[{self.task_name}] 可见海域已没有可扫描地格或漂流物，查找可解除封锁的普通敌影")
        try:
            return super().locate()
        except StoryMapTargetNotFound as exc:
            raise StoryStopped(f"虚数探查点数尚未达到 {self.scan_goal}，也未找到可处理的扫描地格、漂流物或普通敌影。请检查当前海域是否有敌影挡住扫描路线。") from exc

    def find_in_panel(self, image):
        if self.search_shadows and (result := self.reco("虚数大海战-普通敌影列表", image)):
            return result
        return super().find_in_panel(image)

    def points(self, node, image):
        result = self.reco(node, image)
        if result:
            number = re.search(r"\d[\d,，.．]*", result.best_result.text)
            if number:
                return int(re.sub(r"\D", "", number[0]))
        return None

    def interrupt(self, image, **kwargs):
        if kwargs.get("entering") and kwargs.get("forming"):
            if self.reco("全局-支援不存在", image):
                raise StoryStopped("游戏提示“该支援角色不存在”，本次无法进入战斗。请点击“退出”重新登录，再从“虚数大海战 幻想急航”的海图重新启动【自动主线物语】。")
            if self.request_reinforcement(image):
                return True
        node = "虚数大海战-关闭新扫描器说明"
        if result := self.reco(node, image):
            self.action(node, result)
            return True
        if self.dismiss_card_reward(image):
            return True
        node = "虚数大海战-选择刑部结界扫描"
        if result := self.reco(node, image):
            self.action(node, result)
            deadline = self.clock() + 6
            while self.clock() < deadline:
                image = self.frame()
                if self.reco("虚数大海战-扫描确认文字", image):
                    break
                self.pause(0.3)
            else:
                raise StoryStopped("选择“刑部结界扫描”后未出现确认界面。请检查当前扫描提示，处理后重新启动【自动主线物语】。")
        node = "虚数大海战-执行扫描"
        if result := self.reco(node, image):
            self.collect_points(node, result, image, "海域扫描")
            return True
        if self.reco("虚数大海战-扫描确认文字", image):
            raise StoryStopped("扫描确认已出现，但没有识别到“执行”按钮。请检查当前扫描提示，处理后重新启动【自动主线物语】。")
        if self.reco("虚数大海战-地图标题", image):
            node = "虚数大海战-关闭海域通知"
            if result := self.reco(node, image):
                self.action(node, result)
                return True
            node = "虚数大海战-开始回收漂流物"
            if result := self.reco(node, image):
                self.collect_points(node, result, image, "回收漂流物")
                return True
            if back := self.reco("主线-列表后退", image):
                if self.reco("虚数大海战-漂流物确认标题", image):
                    raise StoryStopped("已打开“回收漂流物”确认框，但未识别到“任务开始”按钮。请检查当前弹窗，处理后重新启动【自动主线物语】。")
                node = "虚数大海战-漂流物列表"
                if result := self.reco(node, image):
                    self.action(node, result)
                    return True
                if self.reco("虚数大海战-深渊解锁提示", image):
                    self.exploring_abyss = True
                    self.scan_goal = None
                    mfaalog.info(f"[{self.task_name}] 鹦鹉螺号的下一关需要推进深渊探查，返回海图寻找幕外关卡")
                    self.action("主线-列表后退", back)
                    self.pause(1)
                    if kwargs.get("entering"):
                        raise StoryQuestRetry("当前关卡尚未解锁，已返回深渊探查。")
                    return True
                goal = self.points("虚数大海战-探查点数解锁提示", image)
                shadow_locked = self.reco("虚数大海战-第四海域敌影解锁提示", image)
                if goal is not None or shadow_locked:
                    points = self.points("虚数大海战-当前探查点数", image)
                    if shadow_locked:
                        # 这一关还要求扫完一处敌影。点数达标时再扫描一次，然后重查 NEXT 状态。
                        if points is None:
                            raise StoryStopped("第四海域的下一关仍锁定，但未能读取当前探查点数。请确认左上角点数可见，再重新启动【自动主线物语】。")
                        self.scan_goal = max(113000, points + 1)
                        message = "第四幕第 3 节要求达到 113,000 点并探查完整一处第四海域敌影，继续探查海域"
                    else:
                        if points is not None and points >= goal:
                            raise StoryStopped(f"当前探查点数已达到 {goal}，但下一关仍显示锁定。请确认副本卡片上的解锁条件，处理后重新启动【自动主线物语】。")
                        self.scan_goal = goal
                        message = f"下一个关卡需要 {goal} 点虚数探查点数，继续探查海域"
                    mfaalog.info(f"[{self.task_name}] {message}")
                    self.action("主线-列表后退", back)
                    self.pause(1)
                    if kwargs.get("entering"):
                        raise StoryQuestRetry("当前关卡尚未解锁，已返回地图探查。")
                    return True
            elif ((self.scan_goal is not None or self.exploring_abyss)
                  and kwargs.get("forming") and not kwargs.get("entering")
                  and self.reco("虚数大海战-返回管理室", image)
                  and not self.reco("主线-编队弹窗关闭保底", image)):
                # 海图控件会透过延迟弹出的通知，必须保留关闭按钮兜底。
                return False
        return super().interrupt(image, **kwargs)

    def request_reinforcement(self, image):
        if self.reco("虚数大海战-援护确认标题", image):
            node = "虚数大海战-确认援护并出击"
            result = self.reco(node, image)
            if not result:
                raise StoryStopped("援护请求已选好，但未识别到“确定”按钮。请在游戏中确认援护或关闭弹窗后重试。")
            self.action(node, result)
            return True
        if self.reco("虚数大海战-援护请求标题", image):
            candidates = ("虚数大海战-选择推荐援护", "虚数大海战-选择千代纸突击队")
            if self.torpedo_final:
                candidates = ("虚数大海战-选择齐声呐喊", *candidates)
            for node in candidates:
                if result := self.reco(node, image):
                    self.action(node, result)
                    return True
            raise StoryStopped("已打开援护请求，但未识别到推荐援护或“千代纸突击队”。请将援护列表滑到顶部，关闭弹窗后重新启动【自动主线物语】。")
        return False

    def collect_points(self, node, result, image, operation):
        before = self.points("虚数大海战-当前探查点数", image)
        if before is None:
            raise StoryStopped(f"未能读取{operation}前的虚数探查点数。请确认左上角点数可见，再重新启动【自动主线物语】。")
        self.action(node, result)
        deadline = self.clock() + 25
        previous = None
        while self.clock() < deadline:
            self.pause(0.6)
            image = self.frame()
            if self.dismiss_card_reward(image):
                continue
            if reward := self.reco("主线-任务完成报酬", image):
                self.action("主线-任务完成报酬", reward)
                continue
            if not self.on_map(image):
                continue
            after = self.points("虚数大海战-当前探查点数", image)
            if after is not None and after == previous and after > before:
                if self.scan_goal is None and not self.exploring_abyss:
                    goal = self.points("虚数大海战-下个局面点数", image)
                    if goal is not None and after < goal:
                        self.scan_goal = goal
                mfaalog.info(f"[{self.task_name}] {operation}完成，当前虚数探查点数 {after}")
                if self.scan_goal is not None and after >= self.scan_goal:
                    self.scan_goal = None
                    if not self.reco("主线-地图NEXT", image):
                        self.reopen_map()
                return
            previous = after
        raise StoryStopped(f"{operation}后未确认虚数探查点数增加。请检查当前地图或提示，再重新启动【自动主线物语】。")

    def reopen_map(self):
        self.recentered = True
        failure = None
        for entry in ("虚数大海战-重新进入剧情地图", "地图导航-虚数大海战"):
            self.reset_navigation()
            try:
                self.task(entry)
                return
            except StoryStopped as exc:
                failure = exc
                if not self.reco("地图导航-主界面", self.frame()):
                    break
        raise StoryStopped("探查点数已达标，但未能重新打开剧情地图。请从主界面底部进入“主线物语”，打开“虚数大海战 幻想急航”后重试。") from failure

    def enter(self, _result):
        # 关卡标题与 NEXT 位于同一卡片，只读取本次要点击的行。
        image = self.frame()
        shadow = "虚数大海战-普通敌影列表"
        if self.search_shadows and (result := self.reco(shadow, image)):
            self.action(shadow, result)
            return self.wait_after_quest_click(shadow)
        current = self.reco("主线-列表NEXT", image) if self.panel(image) else None
        if not current:
            raise StoryStopped("未能重新确认虚数大海战的“下一个”关卡。请保留副本列表，重新启动【自动主线物语】。")
        self.scripted_sortie = bool(self.reco("虚数大海战-鱼雷手渔场第二节", image)) and not self.reco(
            "虚数大海战-鱼雷手首段完成", image
        )
        _, y, _, _ = current.box
        title_roi = [770, max(0, y - 89), 350, 58]
        torpedo_title = "虚数大海战-鱼雷手渔场末节"
        torpedo = self.ctx.run_recognition(torpedo_title, image, pipeline_override={
            torpedo_title: {"recognition": {"param": {"roi": title_roi}}},
        })
        self.torpedo_final = bool(torpedo and torpedo.hit)
        final_title = "虚数大海战-暗幕标题"
        final = self.ctx.run_recognition(final_title, image, pipeline_override={
            final_title: {"recognition": {"param": {"roi": title_roi}}},
        })
        self.final_story = bool(final and final.hit)
        try:
            kind = super().enter(current)
            self.finished = self.final_story and kind == "story"
        finally:
            self.final_story = False
        self.exploring_abyss = False
        return kind

    def story_end_screen(self, image):
        # 国服「暗幕 混沌兼善」领取报酬后直接回终端，沿用剧情返回的持续确认。
        return self.final_story and bool(self.reco("地图导航-主界面", image))

    def finished_during_battle_entry(self, image):
        if not self.scripted_sortie:
            return False
        if self.on_map(image) and (target := self.reco("主线-地图NEXT", image)):
            self.open_panel(target)
            image = self.frame()
        if not (self.panel(image) and self.reco("虚数大海战-鱼雷手渔场第二节", image)
                and self.reco("虚数大海战-鱼雷手首段完成", image)):
            return False
        self.scripted_sortie = False
        mfaalog.info(f"[{self.task_name}] 已确认“鱼雷手的渔场(2/4)”的首段演出完成，继续下一阶段")
        return True

    def battle_override(self, use_default):
        override = super().battle_override(use_default)
        if self.torpedo_final and self.current_restricted:
            override["原生自动战斗入口"]["attach"]["native_battle_config_node"] = "虚数大海战-鱼雷手渔场末节策略"
        return override

    def run(self):
        while not self.finished:
            completed = self.completed
            self.advance()
            if self.completed > completed:
                mfaalog.info(f"[{self.task_name}] {self.story_name}已推进 {self.completed} 关，战斗 {self.battles} 场")
        return f"已完成{self.story_name}的暗幕，本次推进 {self.completed} 关，完成战斗 {self.battles} 场"


class SeraphRunner(InterludeRunner):
    story_name = "深海电脑乐土 SE.RA.PH"

    def __init__(self, context):
        super().__init__(context)
        settings = (context.get_node_data("主线物语-配置") or {}).get("attach", {})
        self.exchange_keys = settings.get("seraph_keys") is True
        self.unlocked = set()
        self.epilogue = False
        self.bb_map = False
        self.heart_skipped = False
        self.final_battle = False

    def panel(self, image):
        return bool(self.reco("深海电脑乐土-列表", image))

    def on_map(self, image):
        return bool(self.reco("深海电脑乐土-地图", image))

    def story_end_screen(self, image):
        # 闭幕最后一段在领取任务报酬后自动跳到商店，沿用剧情返回的持续确认。
        if self.epilogue:
            return bool(self.reco("地图导航-主界面", image))
        return bool(self.reco("深海电脑乐土-闭幕商店", image))

    def map_target(self, image):
        self.bb_map = bool(self.reco("深海电脑乐土-当前BB", image))
        if self.bb_map:
            # 唯一之心未解锁时也标有“下一个”，先找带可挑战数量的地点。
            if badge := self.reco("深海电脑乐土-BB开放点", image):
                return "深海电脑乐土-BB开放点", badge
            return None
        if centered := self.reco("深海电脑乐土-居中箭头", image):
            return "深海电脑乐土-居中箭头", centered
        if marker := self.reco("主线-地图NEXT", image):
            return "主线-地图NEXT", marker
        if question := self.reco("深海电脑乐土-闭幕问号", image):
            return "深海电脑乐土-闭幕问号", question
        return None

    def map_swipe_nodes(self):
        if self.bb_map:
            yield from ("深海电脑乐土-BB向下查找",) * 3
            yield from ("深海电脑乐土-BB向上查找",) * 4
        yield from super().map_swipe_nodes()

    def interrupt(self, image, **kwargs):
        if self.epilogue and kwargs.get("entering"):
            for node in ("深海电脑乐土-关闭BB详情", "深海电脑乐土-关闭资料更新", "深海电脑乐土-关闭游戏公告"):
                if result := self.reco(node, image):
                    self.action(node, result)
                    return True
        if self.dismiss_card_reward(image):
            return True
        if self.reco("深海电脑乐土-空列表", image) and self.reco("深海电脑乐土-KP", image):
            if back := self.reco("主线-列表后退", image):
                self.action("主线-列表后退", back)
                self.pause(1)
                return True
        return super().interrupt(image, **kwargs)

    def enter_unlocked(self, image, current):
        node = "深海电脑乐土-终幕末节"
        title = self.ctx.run_recognition(node, image, pipeline_override={
            node: {"recognition": {"param": {"roi": [765, max(0, current.box[1] - 89), 310, 58]}}},
        })
        self.epilogue = bool(title and title.hit)
        try:
            kind = super().enter(current)
            if kind == "story":
                returned = self.frame()
                if self.epilogue and self.reco("地图导航-主界面", returned):
                    self.reset_navigation()
                    self.task("地图导航-深海电脑乐土")
                elif shop := self.reco("深海电脑乐土-闭幕商店", returned):
                    self.action("深海电脑乐土-闭幕商店", shop)
            return kind
        finally:
            self.epilogue = False

    def enter(self, _result):
        image = self.frame()
        current = self.reco("主线-列表NEXT", image) if self.panel(image) else None
        if not current:
            raise StoryStopped("未能重新确认深海电脑乐土的“下一个”关卡。请保留副本列表，重新启动【自动主线物语】。")
        # 锁定行也有 NEXT。已亮起的标题不需要读解锁条件。
        y = current.box[1]
        node = "深海电脑乐土-亮色标题"
        active = self.ctx.run_recognition(node, image, pipeline_override={
            node: {"recognition": {"param": {"roi": [781, max(0, y - 82), 322, 54]}}},
        })
        if active and active.hit:
            self.final_battle = bool(self.reco("深海电脑乐土-唯一之心", image))
            if self.final_battle and not self.reco("深海电脑乐土-BB终点", image):
                raise StoryStopped("未能确认“唯一之心”的最后一关。请检查列表是否显示“总有一天，在电子之海再会吧”，再重新启动【自动主线物语】。")
            return self.enter_unlocked(image, current)
        if self.reco("深海电脑乐土-唯一之心", image):
            back = self.reco("主线-列表后退", image)
            if self.heart_skipped or not back:
                raise StoryStopped("未确认“唯一之心”已开放。请检查 BB 地图上三场前置战斗是否已通关，回到地图后重试。")
            self.heart_skipped = True
            self.action("主线-列表后退", back)
            self.pause(1)
            raise StoryQuestRetry("“唯一之心”尚未开放，返回 BB 地图查找前置战斗。")
        title = read_text(self, "关卡条件", image, [774, max(0, y - 89), 346, 58])
        if match := re.fullmatch(r"拥有(.+)后开放", title):
            key = match[1].replace("＆", "&")
            if not self.exchange_keys:
                raise StoryStopped(f"下一关需要“{key}”。请在“交换道具”中兑换，或开启“自动兑换主线钥匙”后重新启动【自动主线物语】。")
            keys = tuple(name for name in key.split("&") if name and name not in self.unlocked)
            if not keys:
                raise StoryStopped(f"已兑换“{key}”，但游戏仍提示需要该道具。请确认开放条件，返回地图后重试。")
            # 第四幕同一关要求两把钥匙。每次只换一把，返回后重读条件。
            key = SeraphShop(self).unlock(keys, image)
            self.unlocked.add(key)
            raise StoryQuestRetry(f"已兑换“{key}”，重新查找下一关。")
        raise StoryStopped("未能确认深海电脑乐土的关卡标题或开放条件。请检查“下一个”所在的关卡，确认已开放后重试。")

    def run(self):
        while True:
            completed, battles = self.completed, self.battles
            self.final_battle = False
            self.advance()
            if self.final_battle and self.battles > battles:
                return f"已通关{self.story_name}的“唯一之心”，本次推进 {self.completed} 关，完成战斗 {self.battles} 场"
            if self.completed > completed:
                self.heart_skipped = False
                mfaalog.info(f"[{self.task_name}] {self.story_name}已推进 {self.completed} 关，战斗 {self.battles} 场")


_STORIES = {"imaginary_voyage": ImaginaryVoyageRunner, "seraph": SeraphRunner}


@AgentServer.custom_action("auto_main_interlude")
class MainInterludeAction(MainStoryAction):
    task_name = "自动主线物语"

    def create_runner(self, context):
        config = (context.get_node_data("主线物语-配置") or {}).get("attach", {})
        runner_class = _STORIES.get(config.get("story"))
        if runner_class is None:
            raise StoryStopped("无法读取所选物语。请在【自动主线物语】的“主线物语”选项中选择要推进的物语，再重新启动。")
        return runner_class(context)
