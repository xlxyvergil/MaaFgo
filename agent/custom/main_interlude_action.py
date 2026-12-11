"""主线物语的终点与活动专用界面，单场仍使用自动推主线。"""

import re

from maa.agent.agent_server import AgentServer

import mfaalog
from main_story_action import (
    MainStoryAction, StoryMapTargetNotFound, StoryQuestRetry, StoryRunner, StoryStopped,
)


class ImaginaryVoyageRunner(StoryRunner):
    task_name = "自动主线物语"
    story_name = "虚数大海战 幻想急航"

    def __init__(self, context):
        super().__init__(context)
        self.finished = False
        self.scan_goal = None
        self.search_shadows = False

    def reset_restriction_state(self):
        super().reset_restriction_state()
        self.scripted_sortie = False
        self.torpedo_final = False

    def panel(self, image):
        return bool(self.reco("虚数大海战-副本列表", image)) or (
            bool(self.reco("虚数大海战-地图标题", image)) and (
                super().panel(image) or bool(self.reco("虚数大海战-普通敌影列表", image))
            )
        )

    def on_map(self, image):
        return bool(self.reco("虚数大海战-地图", image))

    def map_target(self, image):
        next_node = "主线-地图NEXT"
        if self.scan_goal is None:
            if result := self.reco(next_node, image):
                return next_node, result
            goal = self.points("虚数大海战-下个局面点数", image)
            if goal is None:
                return None
            points = self.points("虚数大海战-当前探查点数", image)
            if points is None or points >= goal:
                return None
            self.scan_goal = goal
        if self.scan_goal is not None:
            points = self.points("虚数大海战-当前探查点数", image)
            if points is None or points < self.scan_goal:
                for node in ("虚数大海战-漂流物图标", "虚数大海战-可扫描地格"):
                    if result := self.reco(node, image):
                        return node, result
                node = "虚数大海战-普通敌影图标"
                if self.search_shadows and (result := self.reco(node, image)):
                    return node, result
                return None
            self.scan_goal = None
        result = self.reco(next_node, image)
        return (next_node, result) if result else None

    def map_target_opened(self, image):
        return any(self.reco(node, image) for node in (
            "虚数大海战-扫描方式", "虚数大海战-漂流物列表",
        )) or self.panel(image)

    def map_swipe_nodes(self):
        yield from ("虚数大海战-向右下查找",) * 3
        yield from super().map_swipe_nodes()

    def locate(self):
        self.search_shadows = False
        try:
            return super().locate()
        except StoryMapTargetNotFound:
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
        if kwargs.get("entering") and kwargs.get("forming") and self.request_reinforcement(image):
            return True
        node = "虚数大海战-关闭新扫描器说明"
        if result := self.reco(node, image):
            self.action(node, result)
            return True
        if self.dismiss_command_code(image):
            return True
        if self.reco("虚数大海战-扫描方式", image):
            node = "虚数大海战-选择刑部结界扫描"
            result = self.reco(node, image)
            if not result:
                raise StoryStopped("已打开“海域扫描”，但未能识别“刑部结界扫描”。请检查第一项扫描方式是否可用，处理后重新启动【自动主线物语】。")
            self.action(node, result)
            deadline = self.clock() + 6
            while self.clock() < deadline:
                image = self.frame()
                if self.reco("虚数大海战-扫描确认文字", image):
                    break
                self.pause(0.3)
            else:
                raise StoryStopped("选择“刑部结界扫描”后未出现确认界面。请检查当前扫描提示，处理后重新启动【自动主线物语】。")
        if self.reco("虚数大海战-扫描确认文字", image):
            node = "虚数大海战-执行扫描"
            result = self.reco(node, image)
            if not result:
                raise StoryStopped("扫描确认已出现，但没有识别到“执行”按钮。请检查当前扫描提示，处理后重新启动【自动主线物语】。")
            self.collect_points(node, result, image, "海域扫描")
            return True
        if self.reco("虚数大海战-地图标题", image):
            if self.reco("虚数大海战-漂流物确认标题", image):
                node = "虚数大海战-开始回收漂流物"
                result = self.reco(node, image)
                if not result:
                    raise StoryStopped("已打开“回收漂流物”确认框，但未识别到“任务开始”按钮。请检查当前弹窗，处理后重新启动【自动主线物语】。")
                self.collect_points(node, result, image, "回收漂流物")
                return True
            node = "虚数大海战-漂流物列表"
            if result := self.reco(node, image):
                self.action(node, result)
                return True
            if back := self.reco("主线-列表后退", image):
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

    def dismiss_command_code(self, image):
        for node in ("虚数大海战-收取指令纹章", "虚数大海战-关闭指令纹章详情"):
            if result := self.reco(node, image):
                self.action(node, result)
                return True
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
            if self.dismiss_command_code(image):
                continue
            if reward := self.reco("主线-任务完成报酬", image):
                self.action("主线-任务完成报酬", reward)
                continue
            if not self.on_map(image):
                continue
            after = self.points("虚数大海战-当前探查点数", image)
            if after is not None and after == previous and after > before:
                if self.scan_goal is None:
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
        failure = None
        for entry in ("虚数大海战-重新进入剧情地图", "地图导航-虚数大海战"):
            for name in ("地图导航-主线查找入口", "地图导航-主线物语归位", "地图导航-查找虚数大海战"):
                self.ctx.clear_hit_count(name)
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
        kind = super().enter(current)
        self.finished = bool(final and final.hit and kind == "story")
        return kind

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


_STORIES = {"imaginary_voyage": ImaginaryVoyageRunner}


@AgentServer.custom_action("auto_main_interlude")
class MainInterludeAction(MainStoryAction):
    task_name = "自动主线物语"

    def create_runner(self, context):
        config = (context.get_node_data("主线物语-配置") or {}).get("attach", {})
        runner_class = _STORIES.get(config.get("story"))
        if runner_class is None:
            raise StoryStopped("无法读取所选物语。请在【自动主线物语】的“主线物语”选项中选择要推进的物语，再重新启动。")
        return runner_class(context)
