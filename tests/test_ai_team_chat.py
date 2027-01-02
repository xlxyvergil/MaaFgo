"""Scripted workshop conversations exercise local tools without an account or network."""
from dataclasses import dataclass, field
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.battle_editor.ai_team.openai_compat import ChatResult
from agent.battle_editor.ai_team import chat, chat_tools
from agent.battle_editor.ai_team.plan import EMPTY_PLAN
from agent.battle_editor.ai_team import quests
from agent.battle_editor.ai_team.training import list_training


NO_FIELDS = {"level": None, "np": None, "ascension": None, "skills": None, "appends": None, "grand": None, "equips": None}
QUEST = {"key": "interlude:5:1", "name": "测试幕间", "kind": "interlude", "detail": "术士 · 幕间一",
         "questIds": [501], "phase": 2}
OTHER = dict(QUEST, key="interlude:5:2", name="另一幕间")
CATALOG = {
    "servants": [{"id": 604200, "name": "光之高扬斯卡娅", "classKey": "assassin", "className": "杀",
                  "skills": [{"num": 1, "name": "测试充能"}]},
                 {"id": 500800, "name": "梅林", "classKey": "caster", "className": "术"}, {"id": 200100, "name": "卫宫", "className": "弓"},
                 {"id": 601500, "name": "卫宫〔Assassin〕", "className": "杀"}, {"id": 7, "name": "未涉及的从者"},
                 {"id": 503900, "name": "斯卡哈·斯卡蒂", "className": "术", "np": {"cardType": 1}},
                 {"id": 901400, "name": "斯卡哈·斯卡蒂", "className": "尺", "np": {"cardType": 3}}],
    "inventory": {"servants": [7, 604200], "servantsStatus": {"scanComplete": True}, "accountMarker": "私有库存内容"},
}
PAGE = {"questKey": QUEST["key"], "nextOffset": None, "total": 1, "teams": [{
    "team": {"id": 101, "name": "分享方案", "upvotes": 9, "turnCount": 3,
             "servants": [{"svtId": 604200, "support": False, "equipId": 111}, None, None, None, None, None]},
    "fit": {"status": "replace", "missing": [0], "confirm": [], "notes": [], "cost": 16},
}]}
PICK = {"teamId": 101, "slot": 0, "svtId": 500800, "name": "梅林"}


def tool(name, args, identifier="call_1"):
    return {"id": identifier, "type": "function", "function": {
        "name": name, "arguments": json.dumps(args, ensure_ascii=False),
    }}


def assistant(*calls, text=None, reasoning=None):
    row = {"role": "assistant", "content": text}
    if calls:
        row["tool_calls"] = list(calls)
    if reasoning is not None:
        row["reasoning_content"] = reasoning
    return row


def reply(text="这是我的答复。"):
    return assistant(text=text)


def queue(*steps):
    return {"expected": [s["task"] for s in steps], "changes": [{"op": "add", "step": s} for s in steps]}


@dataclass
class FakeSettings:
    model: str = "fixture"
    thinking: str = "disabled"
    problem: None = None
    outputs: list = field(default_factory=list)
    requests: list = field(default_factory=list)

    def provider(self):
        return self

    def chat(self, messages, tools):
        self.requests.append(deepcopy((messages, tools)))
        return ChatResult(self.outputs.pop(0), 3.5, {"total_tokens": 38})


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = FakeSettings()
        self.enterContext(patch.object(chat, "load_settings", return_value=self.settings))
        self.lookup = self.enterContext(patch.object(chat_tools, "search_quests", return_value=[QUEST, OTHER]))
        self.by_key = self.enterContext(patch.object(chat_tools, "quest_by_key",
                                                     side_effect=lambda key, **_: {q["key"]: q for q in (QUEST, OTHER)}.get(key)))
        self.rank = self.enterContext(patch.object(chat_tools, "search_ranked", return_value=deepcopy(PAGE)))
        self.enterContext(patch.object(chat_tools, "replacement_candidates", return_value=[PICK]))

    def events(self, message, *outputs, conversation=None, connected=lambda: True, **options):
        self.settings.outputs.extend(outputs)
        return chat.chat_events(self.root, conversation, message, connected=connected, catalog=lambda: CATALOG, **options)

    def record(self, cid):
        return json.loads((self.root / "config/BattleEditor/ai-team/conversations" / f"{cid}.json").read_text("utf-8"))

    def result(self, index=-1):
        """The tool result the model saw last in request `index`."""
        return json.loads(self.settings.requests[index][0][-1]["content"])

    def test_system_prompt_starts_with_bb_persona_and_keeps_all_rules(self):
        list(self.events("梅林适合这队吗？", reply()))
        system = self.settings.requests[0][0][0]
        self.assertEqual(system["role"], "system")
        prompt, _, _ = system["content"].partition("\n会话状态（JSON）：")
        self.assertEqual(prompt, f"{chat._PERSONA}\n\n规则：\n{chat._RULES}")

    def test_plain_question_needs_no_tools_and_keeps_no_session_state(self):
        events = list(self.events("梅林强不强？", reply("一般来说，梅林擅长红卡队辅助。"), cost_limit=90))
        values = dict(events)
        self.assertEqual([name for name, _ in events], ["conversation", "sent", "reply", "done"])
        self.assertEqual(values["reply"], {"text": "一般来说，梅林擅长红卡队辅助。", "recommend": [], "substitutions": []})
        self.lookup.assert_not_called()
        self.rank.assert_not_called()
        context = json.loads(self.settings.requests[0][0][0]["content"].split("会话状态（JSON）：", 1)[1])
        self.assertEqual(context["costLimit"], 90)
        saved = self.record(values["conversation"]["conversationId"])
        self.assertEqual(saved.keys() - {"id", "turns", "plan", "searched"}, set())
        self.assertEqual(saved["turns"][0]["tools"], [])
        self.assertEqual(saved["turns"][0]["calls"][0]["usage"], {"total_tokens": 38})

    def test_mxu_workflow_asks_first_and_emits_one_final_list_without_a_battle_edit(self):
        catalog = chat_tools.TaskCatalog(Path(__file__).resolve().parents[1])
        self.enterContext(patch.object(chat_tools, "TaskCatalog", return_value=catalog))
        first = dict(self.events("我想强化几个角色", reply("请告诉 BB 名字和各自的目标等级。")))
        self.assertNotIn("mxuTasks", first)
        cid = first["conversation"]["conversationId"]
        step = {"task": "强化从者", "servant": "梅林", "level": 80, "options": []}
        events = list(self.events("梅林和光之高扬斯卡娅分别到80和90级",
            assistant(tool("inspect_mxu_task", {"task": None, "option": None, "query": None, "page": 1})),
            assistant(tool("plan_mxu_tasks", queue(step, dict(step, servant=604200, level=90)), "call_2")),
            reply("请核对任务后导入。"), conversation=cid))
        self.assertEqual([k for k, _ in events][-3:], ["mxuTasks", "reply", "done"])
        self.assertNotIn("plan", dict(events))
        self.assertNotIn("training", dict(events))
        plan = dict(events)["mxuTasks"]
        self.assertIn("梅林", plan["tasks"][0]["title"])
        self.assertIn("Lv.90", plan["tasks"][1]["title"])
        self.assertIn("MaaFgo://tab-sharing/v1/", plan["text"])
        self.assertEqual(self.result()["tasks"], plan["tasks"])
        self.assertNotIn("tab-sharing", json.dumps(self.record(cid)))
        self.assertNotIn("tab-sharing", json.dumps(self.settings.requests))
        edited = dict(self.events("只要梅林，改成90",
            assistant(tool("plan_mxu_tasks", {"expected": ["强化从者"], "changes": [
                {"op": "remove", "id": 2}, {"op": "set", "id": 1, "servant": None, "level": 90, "options": []}]})),
            reply(), conversation=cid))
        self.assertEqual(len(edited["mxuTasks"]["tasks"]), 1)
        self.assertIn("Lv.90", edited["mxuTasks"]["tasks"][0]["title"])
        self.assertNotEqual(edited["mxuTasks"]["text"], plan["text"])

    def test_invalid_mxu_revision_never_offers_an_earlier_list_or_model_defined_actions(self):
        catalog = chat_tools.TaskCatalog(Path(__file__).resolve().parents[1])
        self.enterContext(patch.object(chat_tools, "TaskCatalog", return_value=catalog))
        step = {"task": "截图", "servant": None, "level": None, "options": []}
        for attempt in (dict(queue(step), preActions=[]), queue(dict(step, task="假的任务"))):
            with self.subTest(attempt=attempt):
                events = dict(self.events("安排任务", assistant(tool("plan_mxu_tasks", queue(step))),
                    assistant(tool("plan_mxu_tasks", attempt, "bad")), reply()))
                self.assertIn("error", self.result())
                self.assertNotIn("mxuTasks", events)
                self.assertNotIn("mxuDraft", self.record(events["conversation"]["conversationId"]))

    def test_mxu_draft_survives_unrelated_turns_failed_updates_and_reissue(self):
        catalog = chat_tools.TaskCatalog(Path(__file__).resolve().parents[1])
        self.enterContext(patch.object(chat_tools, "TaskCatalog", return_value=catalog))
        first = {"task": "强化从者", "servant": "梅林", "level": 90, "options": []}
        shot = {"task": "截图", "servant": None, "level": None, "options": []}
        request = queue(first, shot)
        incomplete = dict(request, changes=request["changes"][:1])
        events = dict(self.events("梅林升到90，然后截一张图",
            assistant(tool("plan_mxu_tasks", incomplete)), assistant(tool("plan_mxu_tasks", request, "fix")), reply()))
        state = json.loads(self.settings.requests[0][0][0]["content"].split("会话状态（JSON）：")[1])
        self.assertIn("截图", state["mxuCatalog"]["noOptions"])
        self.assertIn("技能升级", state["mxuCatalog"]["withOptions"])
        self.assertIn("可导入", state["mxuCatalog"]["notes"]["技能升级"])
        self.assertIn("顺序", self.result(-2)["error"]["message"])
        cid = events["conversation"]["conversationId"]
        draft = self.record(cid)["mxuDraft"]
        self.assertEqual([t["task"] for t in draft["tasks"]], ["强化从者", "截图"])
        how = dict(self.events("这段文本在哪里粘贴？", assistant(tool("show_mxu_import", {"includeDraft": False})),
                               reply(), conversation=cid))
        self.assertEqual(how["reply"]["mxuGuide"], events["mxuTasks"]["guide"])
        self.assertEqual(how["reply"]["mxuGuide"], state["mxuImportGuide"])
        self.assertIn("MXU 客户端新建空白标签页", state["mxuImportGuide"])
        self.assertIn("从剪贴板导入配置", state["mxuImportGuide"])
        self.assertNotIn("mxuTasks", how)
        wrong = {"expected": ["强化从者"], "changes": [{"op": "remove", "id": 2},
                 {"op": "set", "id": 1, "servant": None, "level": 121, "options": []}]}
        failed = dict(self.events("梅林改成121，删掉最后一项", assistant(tool("plan_mxu_tasks", wrong)),
            assistant(tool("show_mxu_import", {"includeDraft": True}, "old")), reply(), conversation=cid))
        self.assertNotIn("mxuTasks", failed)
        self.assertEqual(self.record(cid)["mxuDraft"], draft)
        show = dict(self.events("重发清单", assistant(tool("show_mxu_import", {"includeDraft": True})),
                                reply(), conversation=cid))
        self.assertEqual(show["mxuTasks"], events["mxuTasks"])
        self.assertNotIn("mxuGuide", show["reply"])
        self.assertNotIn("tab-sharing", json.dumps(self.settings.requests))
        self.assertNotIn("tab-sharing", json.dumps(self.record(cid)))
        other = dict(self.events("重发", assistant(tool("show_mxu_import", {"includeDraft": True})), reply()))
        self.assertNotIn("mxuTasks", other)
        self.assertIn("error", self.result())

    def test_interrupted_mxu_answer_does_not_replace_last_complete_draft(self):
        catalog = chat_tools.TaskCatalog(Path(__file__).resolve().parents[1])
        self.enterContext(patch.object(chat_tools, "TaskCatalog", return_value=catalog))
        shot = {"task": "截图", "servant": None, "level": None, "options": []}
        first = dict(self.events("截屏", assistant(tool("plan_mxu_tasks", queue(shot))), reply()))
        cid = first["conversation"]["conversationId"]
        with closing(self.events("再截一次", assistant(tool("plan_mxu_tasks", dict(queue(shot), expected=["截图", "截图"]))),
                                 reply(), conversation=cid)) as stream:
            for event, data in stream:
                if event == "mxuTasks":
                    self.assertEqual(len(data["tasks"]), 2)
                    break
        saved = self.record(cid)
        self.assertEqual(saved["turns"][-1]["status"], "interrupted")
        self.assertEqual(len(saved["mxuDraft"]["tasks"]), 1)

    def test_servant_search_distinguishes_collection_number_from_internal_id(self):
        data = {"servants": [
            {"id": 705100, "collectionNo": 440, "name": "莉莉丝", "className": "狂"},
            {"id": 405900, "collectionNo": 478, "name": "莉莉丝", "className": "骑"},
        ]}
        tools = chat_tools.WorkshopTools(self.root, {"turns": []}, data, EMPTY_PLAN, 117)
        result, _ = tools.search("servant", "莉莉丝", 1)
        self.assertCountEqual([(r["collectionNo"], r["id"], r["className"]) for r in result["results"]],
                              [(440, 705100, "狂"), (478, 405900, "骑")])

    def test_lookup_bond_chat_is_read_only_and_filters_the_requested_ascension(self):
        rows = [{"id": 444, "name": "奥尔加玛丽", "aliases": [445], "cost": 16,
                 "bond": {"tags": ["star_power", "female", "lawful"],
                          "tags_by_ascension": {"1-2": ["lawful_evil", "star_power"], "3-4": ["lawful_good"]}}}]
        args = {"servantId": 445, "scopes": [], "mode": "all", "ascension": 3, "ownedOnly": False, "page": 1}
        before = deepcopy(rows)
        with patch.dict(CATALOG, servants=rows):
            events = dict(self.events("她灵基3能吃哪些礼装？", assistant(tool("lookup_bond", args)), reply()))
        self.assertNotIn("plan", events)
        self.assertEqual(rows, before)
        self.assertEqual(events["step"]["text"], "查询羁绊户口：奥尔加玛丽、灵基 3")
        result = self.result()
        self.assertNotIn("私有库存内容", str(result))
        self.assertEqual(result["results"][0]["matches"], {"秩序且善": ["灵基 3-4"], "秩序且女性": ["不限形态"]})
        self.assertEqual(result["equips"]["秩序且善"], "检查报告")

    def test_lookup_bond_keeps_costumes_separate_from_ascensions(self):
        data = {"servants": [{"id": 1, "name": "形态测试", "bond": {
            "tags": ["female", "has_sprite"], "tags_by_costume": ["beast_species"],
            "tags_by_ascension": {"1-2": ["lawful_good"], "3-4": ["lawful_neutral"]}}}]}
        tools = chat_tools.WorkshopTools(self.root, {"turns": []}, data, EMPTY_PLAN, 117)
        args = {"servantId": 1, "scopes": ["兽科", "秩序且善"], "mode": "all",
                "ascension": None, "ownedOnly": False, "page": 1}
        self.assertEqual(tools.lookup_bond(**args)[0]["total"], 0)
        either, _ = tools.lookup_bond(**(args | {"mode": "any"}))
        self.assertEqual(either["results"][0]["matches"], {"兽科": ["特定灵衣"], "秩序且善": ["灵基 1-2"]})
        specific, _ = tools.lookup_bond(**(args | {"scopes": [], "ascension": 4}))
        self.assertEqual(set(specific["results"][0]["matches"]), {"拥有灵衣之人", "秩序且女性"})

    def test_lookup_bond_invalid_queries_are_recoverable(self):
        args = {"servantId": None, "scopes": [], "mode": "all", "ascension": None, "ownedOnly": False, "page": 1}
        for extra in ({}, {"scopes": ["不存在"]}, {"ascension": 5, "scopes": ["兽科"]}, {"servantId": 999}):
            with self.subTest(extra=extra):
                list(self.events("查户口", assistant(tool("lookup_bond", args | extra)), reply()))
                self.assertEqual(self.result()["error"]["code"], "ai_team_tool_arguments")

    def test_lookup_bond_intersection_union_cost_pagination_and_partial_inventory(self):
        rows = [{"id": n, "name": f"从者{n}", "cost": 30 - n, "bond": {"tags": ["beast_species", "has_sprite"]}}
                for n in range(1, 27)]
        rows.extend([{"id": 27, "name": "形态互斥", "bond": {"tags_by_ascension": {"1": ["has_sprite"],
                       "2-4": ["beast_species"]}}}, {"id": 28, "name": "未收录"}])
        rows[0]["aliases"] = [101]
        catalog = {"servants": rows, "inventory": {"servants": [101]}}
        tools = chat_tools.WorkshopTools(self.root, {"turns": []}, catalog, EMPTY_PLAN, 117)
        args = {"servantId": None, "scopes": ["兽科", "拥有灵衣之人", "兽科"], "mode": "all",
                "ascension": None, "ownedOnly": False, "page": 1}
        first, _ = tools.lookup_bond(**args)
        self.assertEqual((first["total"], first["nextPage"], first["results"][0]["id"]), (26, 2, 26))
        self.assertIn("缺少羁绊资料", str(first["notes"]))
        second, _ = tools.lookup_bond(**(args | {"page": 2}))
        self.assertEqual([item["id"] for item in second["results"]], [1])
        self.assertIsNone(second["nextPage"])
        union, _ = tools.lookup_bond(**(args | {"mode": "any"}))
        self.assertEqual(union["total"], 27)
        owned, _ = tools.lookup_bond(**(args | {"ownedOnly": True}))
        self.assertEqual([item["id"] for item in owned["results"]], [1])
        self.assertIn("持有情况未知", str(owned["notes"]))

    def test_quest_search_lists_candidates_and_binds_nothing(self):
        events = list(self.events("光狐的幕间",
            assistant(tool("search", {"kind": "quest", "query": "幕间", "page": 1})), reply("有两个候选。")))
        values = dict(events)
        self.assertEqual(values["quests"], {"quests": [QUEST, OTHER]})
        found = self.result()
        self.assertEqual([row["key"] for row in found["results"]], [QUEST["key"], OTHER["key"]])
        self.assertIsNone(found["nextPage"])
        self.assertEqual(self.record(values["conversation"]["conversationId"]).keys() & {"quest", "pending"}, set())

    def test_only_the_last_quest_search_of_a_turn_reaches_the_ui(self):
        self.lookup.side_effect = [[QUEST, OTHER], [OTHER], []]
        search = {"kind": "quest", "query": "幕间", "page": 1}
        events = list(self.events("光狐的幕间", assistant(tool("search", search)),
                                  assistant(tool("search", search | {"query": "另一幕间"})), reply("是这个吗？")))
        self.assertEqual([data for name, data in events if name == "quests"], [{"quests": [OTHER]}])
        # A final search that finds nothing leaves no stale candidates either.
        self.settings.outputs.clear()
        self.lookup.side_effect = [[QUEST, OTHER], []]
        events = list(self.events("光狐的幕间", assistant(tool("search", search)),
                                  assistant(tool("search", search | {"query": "不存在"})), reply("查不到。")))
        self.assertNotIn("quests", dict(events))

    def test_steps_name_what_each_tool_call_looks_at(self):
        teams = {"questKey": QUEST["key"], "require": [], "exclude": [500800], "maxTurns": None,
                 "costLimit": None, "page": 1}
        events = list(self.events("光狐幕间有哪些分享队？不要梅林",
            assistant(tool("search", {"kind": "servant", "query": "水CD", "page": 1}),
                      tool("get_servant", {"id": 604200, "part": "skills"}, "call_2"),
                      tool("search_teams", teams, "call_3"), tool("search", "不是 JSON", "call_4")),
            reply()))
        # The quest is named by its key until a tool has read it; showing a step never looks anything up.
        self.assertEqual([data["text"] for name, data in events if name == "step"],
                         ["搜索从者：水CD", "查看从者：光之高扬斯卡娅 技能", f'搜索分享队：{QUEST["key"]}，排除 梅林', "搜索"])
        self.by_key.reset_mock()
        self.by_key.side_effect = quests.EditorError("ai_team_atlas", "网络不可用")
        events = list(self.events("另一幕间呢", assistant(tool("get_quest", {"key": OTHER["key"], "part": "summary"})),
                                  assistant(tool("search_teams", teams | {"questKey": OTHER["key"]})), reply()))
        steps = [data["text"] for name, data in events if name == "step"]
        self.assertEqual(steps, [f'查看关卡：{OTHER["key"]}', f'搜索分享队：{OTHER["key"]}，排除 梅林'])
        self.assertEqual(self.by_key.call_count, 2, "only the tools themselves read the quest")
        self.assertEqual(dict(events)["reply"]["text"], "这是我的答复。", "a failed quest lookup is a tool error, not a failed turn")

    def test_choosing_a_quest_is_an_ordinary_message(self):
        # A clicked candidate arrives as text; the model reads the key and calls tools with it.
        values = dict(self.events(f'就打 另一幕间（key: {OTHER["key"]}）',
            assistant(tool("search_teams", {"questKey": OTHER["key"], "require": [], "exclude": [],
                                            "maxTurns": None, "costLimit": None, "page": 1})), reply()))
        self.assertIn("teams", values)
        self.assertEqual(self.rank.call_args.args[0], OTHER)

    def test_search_teams_takes_constraints_as_parameters_and_show_teams_marks_them(self):
        args = {"questKey": QUEST["key"], "require": [], "exclude": [500800], "maxTurns": 3, "costLimit": None, "page": 1}
        events = list(self.events("光狐幕间有哪些分享队？不要梅林",
            assistant(tool("search_teams", args | {"exclude": [999999999]})),
            assistant(tool("search_teams", args)),
            assistant(tool("show_teams", {"teamIds": [999], "substitutions": []})),
            assistant(tool("show_teams", {"teamIds": [101], "substitutions": ["101:1:500800"]})),
            reply("推荐 #101，可以复核替补。"), cost_limit=90))
        values = dict(events)
        self.assertEqual(self.rank.call_count, 1)
        self.assertEqual(self.rank.call_args.args[3], {"require": [], "exclude": [500800], "maxTurns": 3, "costLimit": 90})
        self.assertEqual(self.rank.call_args.kwargs, {"offset": 0})
        found = self.result(2)
        self.assertEqual([member["slot"] for member in found["teams"][0]["servants"]], [1])
        self.assertEqual(found["substitutions"], {"101:1:500800": {**PICK, "slot": 1}})
        self.assertEqual(self.result(3)["error"]["code"], "ai_team_tool_arguments")
        self.assertEqual(values["reply"]["recommend"], [101])
        self.assertEqual(values["reply"]["substitutions"], [{"teamId": 101, "slot": 0, "svtId": 500800}])
        self.assertNotIn("私有库存内容", json.dumps(self.settings.requests, ensure_ascii=False))
        self.assertNotIn("未涉及的从者", json.dumps(self.settings.requests, ensure_ascii=False))

    def test_shown_teams_may_come_from_an_earlier_turn(self):
        args = {"questKey": QUEST["key"], "require": [], "exclude": [], "maxTurns": None, "costLimit": None, "page": 2}
        first = dict(self.events("找分享队", assistant(tool("search_teams", args)), reply()))
        self.assertEqual(self.rank.call_args.kwargs, {"offset": 12})
        cid = first["conversation"]["conversationId"]
        second = dict(self.events("就推荐刚才那个", assistant(tool("show_teams", {"teamIds": [101], "substitutions": []})),
                                  reply(), conversation=cid))
        self.assertEqual(second["reply"]["recommend"], [101])

    def test_get_team_reads_members_and_turns_of_a_searched_team(self):
        args = {"questKey": QUEST["key"], "require": [], "exclude": [], "maxTurns": None, "costLimit": None, "page": 1}
        data = {"actions": [{"type": "skill", "svt": 0, "skill": 1, "options": {"playerTarget": 2}},
                            {"type": "skill", "skill": 2}, {"type": "attack", "attacks": [{"svt": 0, "isTD": True}]},
                            {"type": "attack", "attacks": []}]}
        imported = []
        def team_import(source):
            imported.append(source)
            return {"data": data}
        list(self.events("这队怎么打", assistant(tool("get_team", {"teamId": 101, "part": "turns"})),
                         assistant(tool("search_teams", args)),
                         assistant(tool("get_team", {"teamId": 101, "part": "members"}),
                                   tool("get_team", {"teamId": 101, "part": "turns"}, "call_2")),
                         reply(), team_import=team_import))
        self.assertEqual(self.result(1)["error"]["code"], "ai_team_tool_arguments")
        members, turns = (json.loads(item["content"]) for item in self.settings.requests[-1][0][-2:])
        self.assertEqual(members["id"], 101)
        self.assertEqual(turns["turns"], [
            {"turn": 1, "actions": [{"skill": 2, "by": "前排1", "target": "前排3"}, {"skill": 3, "by": "御主"}],
             "noblePhantasms": ["前排1"]},
            {"turn": 2, "actions": [], "noblePhantasms": []}])
        self.assertEqual(imported, ["101"])

    def test_training_checks_the_catalogue_and_levels_then_records(self):
        args = {"svtId": 604200, "np": 1, "skills": [10, 10, 10]}
        events = dict(self.events("我的光狐是宝1，技能10/10/10",
            assistant(tool("record_training", args | {"svtId": 999999})),
            assistant(tool("record_training", args | {"np": 0, "skills": []})),
            assistant(tool("record_training", args | {"skills": [10, 10]})),
            assistant(tool("record_training", args)),
            reply("已登记。")))
        self.assertEqual([(row["svtId"], row["np"], row["skills"]) for row in list_training(self.root)],
                         [(604200, 1, [10, 10, 10])])
        self.assertEqual(events["training"]["updated"][0]["svtId"], 604200)
        for request in self.settings.requests[1:4]:
            self.assertIn("error", json.loads(request[0][-1]["content"]))

    def test_reply_text_is_passed_through_unchanged(self):
        events = dict(self.events("请记下：我的梅林是宝1", reply("记下了，前辈。")))
        self.assertEqual(events["reply"]["text"], "记下了，前辈。")
        self.assertNotIn("training", events)

    def test_direct_member_edits_do_not_repeat_on_the_next_turn_with_same_identities(self):
        current = {**EMPTY_PLAN, "team": [{"slot": 1, "svtId": 604200, "support": False}] + [None] * 5}
        member = {"slot": 1, "servant": None, "support": None, **NO_FIELDS}
        proposal = {"team": [dict(member, level=100)], "questKey": None, "mysticCode": None, "turns": []}
        first = dict(self.events("光狐等级 100", assistant(tool("write_plan", proposal)), reply(), plan=current))
        self.assertEqual(first["plan"]["team"][0]["lv"], 100)
        follow = dict(self.events("只修改宝具等级", assistant(tool("write_plan", {
            **proposal, "team": [dict(member, np=2)]})), reply(), plan=current,
            conversation=first["conversation"]["conversationId"], resume_preview=False))
        self.assertEqual(follow["plan"]["team"], [
            {"slot": 1, "svtId": 604200, "support": False, "equipId": None, "tdLv": 2}])

    def test_write_plan_is_validated_and_only_emits_a_preview(self):
        member = {"slot": 1, "servant": "光狐", "support": True, **NO_FIELDS}
        action = {"kind": "skill", "actor": {"slot": 1, "name": "光狐"}, "skill": 2, "target": None, "enemy": None}
        proposal = {"team": [member], "questKey": None, "mysticCode": None,
                    "turns": [{"turn": 1, "mode": "append", "actions": [action]}]}
        events = list(self.events("用助战光狐打头阵。T1 光狐 2 技能。",
            assistant(tool("write_plan", proposal | {"team": [member | {"servant": 999999}]})),
            assistant(tool("write_plan", proposal)), reply("请确认预览后应用。"), plan=EMPTY_PLAN))
        values = dict(events)
        self.assertEqual(values["plan"], {
            "team": [{"slot": 1, "svtId": 604200, "support": True, "equipId": None}], "mysticCodeId": None,
            "turns": [{"turn": 1, "mode": "append", "actions": [
                {"kind": "skill", "actor": 1, "skill": 2, "target": None, "enemy": None}
            ]}], "unresolved": [],
        })
        self.assertIn("999999", json.loads(self.settings.requests[1][0][-1]["content"])["skipped"][0])
        self.assertEqual([name for name, _ in events].count("plan"), 1)
        self.assertEqual([name for name, _ in events][-4:], ["sent", "plan", "reply", "done"])
        self.assertEqual(self.record(values["conversation"]["conversationId"])["plan"], EMPTY_PLAN)
        self.assertEqual(list((self.root / "config").rglob("*.json")),
                         [self.root / "config/BattleEditor/ai-team/conversations" / f'{values["conversation"]["conversationId"]}.json'])
        self.lookup.assert_not_called()
        self.rank.assert_not_called()

    def test_write_plan_changes_only_the_named_member_fields_and_turns(self):
        catalog = deepcopy(CATALOG)
        catalog["equips"] = [{"id": 9400480, "name": "黑之圣杯"}, {"id": 9409470, "name": "午后茶会"}]
        action = {"kind": "skill", "actor": {"slot": 1, "name": None}, "skill": 1, "target": None, "enemy": None}
        first = {"questKey": None, "mysticCode": None, "team": [
            {"slot": 1, "servant": 604200, "support": False, **NO_FIELDS},
            {"slot": 2, "servant": 500800, "support": True, **NO_FIELDS}],
            "turns": [{"turn": 1, "mode": "replace", "actions": [action]},
                      {"turn": 2, "mode": "replace", "actions": [action | {"skill": 2}]}]}
        change = {"questKey": None, "mysticCode": None, "turns": [
            {"turn": 2, "mode": "replace", "actions": [action | {"skill": 3}]}], "team": [
            {"slot": 1, "servant": None, "support": None, **NO_FIELDS, "grand": True, "np": 7,
             "skills": [10, 10, 10], "appends": [0, 10],
             "equips": [{"equip": "黑之圣杯", "level": 100, "limitBreak": True},
                        {"equip": "不存在的礼装", "level": None, "limitBreak": None}]},
            {"slot": 2, "servant": None, "support": None, **NO_FIELDS,
             "equips": [{"equip": "午后茶会", "level": None, "limitBreak": True},
                        {"equip": 9400480, "level": 0, "limitBreak": None}]},
            {"slot": 3, "servant": None, "support": None, **NO_FIELDS, "level": 90}]}
        self.settings.outputs.extend([assistant(tool("write_plan", first)), assistant(tool("write_plan", change, "b")), reply()])
        values = dict(chat.chat_events(self.root, None, "组队，然后改一下", connected=lambda: True, catalog=lambda: catalog))
        plan = values["plan"]
        self.assertEqual(plan["team"], [
            {"slot": 1, "svtId": 604200, "support": False, "equipId": 9400480, "grandSvt": True, "skillLvs": [10, 10, 10],
             "appendLvs": [0, 10], "equips": [{"id": 9400480, "lv": 100, "limitBreak": True}]},
            {"slot": 2, "svtId": 500800, "support": True, "equipId": 9409470,
             "equips": [{"id": 9409470, "lv": None, "limitBreak": True}, {"id": 9400480, "lv": None, "limitBreak": None}]}])
        # Turn 1 is kept from the first preview; turn 2 is the one the change names.
        self.assertEqual([(turn["turn"], turn["actions"][0]["skill"]) for turn in plan["turns"]], [(1, 1), (2, 3)])
        # Each note names the slot it is about, so the preview card marks it without reading the text.
        for fact, slot in (("宝具等级 7 超出 1–5", 1), ("不存在的礼装", 1), ("礼装等级 0 超出 1–100", 2),
                           ("编队第 3 位：这个位置还没有从者", 3)):
            self.assertEqual([item["slots"] for item in plan["unresolved"] if fact in item["text"]], [[slot]], fact)

    def test_ask_choice_shows_a_card_and_checks_the_options(self):
        options = [{"label": "两处都删", "detail": "预览和工坊都改"}, {"label": "只删预览", "detail": "工坊不动"}]
        events = list(self.events("删掉梅林",
            assistant(tool("ask_choice", {"question": "删哪里？", "options": options[:1], "recommended": None})),
            assistant(tool("ask_choice", {"question": "删哪里？", "options": options, "recommended": 3}, "b")),
            assistant(tool("ask_choice", {"question": "删哪里？", "options": options, "recommended": 1}, "c")),
            reply("请选一个。")))
        self.assertEqual([data for name, data in events if name == "choice"],
                         [{"question": "删哪里？", "options": options, "recommended": 1}])
        errors = [json.loads(self.settings.requests[i][0][-1]["content"]).get("error", {}).get("message") for i in (1, 2, 3)]
        self.assertIn("2–4", errors[0])
        self.assertIn("1–2", errors[1])
        self.assertIsNone(errors[2])
        self.assertIn("请你选择", [data["text"] for name, data in events if name == "step"])

    def test_write_plan_rejects_a_slot_that_contradicts_the_current_team(self):
        current = deepcopy(EMPTY_PLAN)
        current["team"][:2] = [{"slot": 1, "svtId": 500800, "support": False},
                               {"slot": 2, "svtId": 604200, "support": False}]
        current["turns"] = 3
        message = "把第二回合改成梅林 3 技能给光狐"
        action = {"kind": "skill", "actor": {"slot": 1, "name": "梅林"}, "skill": 3,
                  "target": {"slot": 2, "name": "光狐"}, "enemy": None}
        def proposal(actor):
            return {"team": [], "questKey": None, "mysticCode": None, "turns": [{"turn": 2, "mode": "replace",
                    "actions": [action | {"actor": {"slot": actor, "name": "梅林"}}]}]}
        rejected = dict(self.events(message, assistant(tool("write_plan", proposal(2))), reply("请确认位置。"), plan=current))
        self.assertNotIn("plan", rejected)
        doc = self.record(rejected["conversation"]["conversationId"])
        self.assertEqual(doc["turns"][0]["tools"][0]["result"]["status"], "clarification_needed")
        prepared = dict(self.events(message, assistant(tool("write_plan", proposal(1))), reply("请应用。"), plan=current))
        self.assertEqual(prepared["plan"]["turns"][0]["mode"], "replace")
        self.assertEqual(self.record(prepared["conversation"]["conversationId"])["plan"], current)

    def test_write_plan_lists_grand_class_and_duplicate_issues_on_the_preview(self):
        grand = quests.search_quests("狂冠位战")[0]
        self.by_key.side_effect = quests.quest_by_key
        team = [{"slot": 1, "servant": 604200, "support": False, **NO_FIELDS},
                {"slot": 2, "servant": 604200, "support": False, **NO_FIELDS},
                {"slot": 3, "servant": 604200, "support": True, **NO_FIELDS},
                {"slot": 4, "servant": 500800, "support": False, **NO_FIELDS}]
        values = dict(self.events("狂冠位战，先这样排",
            assistant(tool("write_plan", {"questKey": grand["key"], "mysticCode": None, "team": team, "turns": []})),
            reply("预览里有待确认的项目。")))
        issues = self.result()["teamIssues"]
        # The quest the issues were checked against is returned as a fact.
        self.assertEqual(self.result()["quest"], {"key": grand["key"], "name": grand["name"]})
        self.assertEqual(len(issues), 5)
        self.assertEqual(sum("不是本关可出战的职阶" in issue for issue in issues), 4)
        self.assertIn("第 1、2 位", issues[-1])
        self.assertEqual([item["text"] for item in values["plan"]["unresolved"]], issues)
        self.assertEqual([item["slots"] for item in values["plan"]["unresolved"]], [[1], [2], [3], [4], [1, 2]])
        self.assertEqual(len(values["plan"]["team"]), 4)
        # Without a quest only the duplicate is a fact the tool can check.
        self.settings.outputs.clear()
        list(self.events("先这样排", assistant(tool("write_plan", {"questKey": None, "mysticCode": None,
                                                                    "team": team, "turns": []})), reply()))
        self.assertEqual(len(self.result()["teamIssues"]), 1)
        self.assertIsNone(self.result()["quest"])

    def test_grand_bond_reads_the_class_limit_from_the_quest_key(self):
        # Real local directory; no case-specific class or quest ID in the runner.
        candidates = quests.search_quests("狂冠位战")
        self.assertGreater(len(candidates), 1)
        self.lookup.return_value = candidates
        self.by_key.side_effect = quests.quest_by_key
        member = {"slot": 1, "servant": "光狐", "support": False, **NO_FIELDS}
        options = dict(ownedServantsOnly=None, ownedEquipsOnly=None, confirmedMlbOnly=None, modifyEquips=None,
                       costLimit=103, excludeServants=[], reservedSupportSlot=3)
        seen = []

        def planner(snapshot, supplied):
            seen.append(supplied.get("allowedClassKeys"))
            team = deepcopy(snapshot["team"])
            self.assertEqual(team["onFieldSvts"][0]["svtId"], 604200)
            self.assertIs(supplied["preferOwnerBond"], True)
            self.assertEqual((supplied["costLimit"], supplied["reservedSupportSlot"]), (103, 2))
            team["backupSvts"][0] = {"svtId": 7, "supportType": "none", "equip1": {"id": 444, "limitBreak": True}}
            return {"data": {"team": team}, "summary": {"beforeBond": 1200, "afterBond": 2480, "gain": 1280,
                    "beforeCost": 16, "afterCost": 36, "costLimit": 103, "addedServants": 1,
                    "method": "测试", "reservedSupportSlot": 2}, "warnings": ["只使用合成库存"]}

        empty = {"onFieldSvts": [None, None, None], "backupSvts": [None, None, None]}
        # The team preview does not wait for a quest; bond planning without a quest says so.
        initial = list(self.events("狂冠位战，前排放光狐，剩下位置按羁绊优化。",
            assistant(tool("search", {"kind": "quest", "query": "狂冠位战", "page": 1})),
            assistant(tool("write_plan", {"team": [member], "questKey": None, "mysticCode": None, "turns": []})),
            assistant(tool("optimize_bond", {"questKey": None, **options})), reply("请选择难度。"),
            bond_team=empty, bond_planner=planner))
        names = [event for event, _ in initial]
        self.assertLess(names.index("quests"), names.index("plan"))
        draft = dict(initial)["plan"]
        self.assertEqual(draft["team"], [{"slot": 1, "svtId": 604200, "support": False, "equipId": None}])
        self.assertIsNone(draft["bond"]["summary"]["allowedClasses"])
        self.assertIn("没有指定关卡", self.result()["note"])
        identifier = dict(initial)["conversation"]["conversationId"]
        # The user applied the team preview, so the workshop snapshot now holds it.
        applied = {"onFieldSvts": [{"svtId": 604200, "supportType": "none"}, None, None], "backupSvts": [None, None, None]}

        followup = list(self.events(f'就打 {candidates[0]["name"]}（key: {candidates[0]["key"]}），按羁绊优化',
            assistant(tool("get_quest", {"key": candidates[0]["key"], "part": "restrictions"})),
            assistant(tool("optimize_bond", {"questKey": candidates[0]["key"], **options})), reply("请应用。"),
            conversation=identifier, bond_team=applied, bond_planner=planner))
        self.assertEqual(seen, [None, ["berserker"]])
        self.assertEqual(json.loads(self.settings.requests[-2][0][-1]["content"])["allowedClasses"], ["berserker"])
        draft = dict(followup)["plan"]
        self.assertEqual(draft["bond"]["patch"][0]["slot"], 4)
        self.assertEqual(draft["bond"]["patch"][0]["member"]["equip1"]["id"], 444)
        sent_summary = self.record(identifier)["turns"][1]["tools"][1]["result"]
        self.assertNotIn("patch", sent_summary)
        self.assertEqual(sent_summary["summary"]["reservedSupportSlot"], 3)

    def test_bond_planning_continues_the_last_preview_until_the_workshop_changes(self):
        member = {"slot": 1, "servant": 604200, "support": False, **NO_FIELDS}
        options = dict(ownedServantsOnly=None, ownedEquipsOnly=None, confirmedMlbOnly=None, modifyEquips=None,
                       costLimit=None, excludeServants=[], reservedSupportSlot=None)
        empty = {"onFieldSvts": [None, None, None], "backupSvts": [None, None, None]}
        seen = []

        def planner(snapshot, supplied):
            seen.append([m and m["svtId"] for m in snapshot["team"]["onFieldSvts"]])
            team = deepcopy(snapshot["team"])
            team["backupSvts"][0] = {"svtId": 7, "supportType": "none", "equip1": {"id": 444, "limitBreak": True}}
            return {"data": {"team": team}, "summary": {"beforeBond": 1, "afterBond": 2, "gain": 1, "beforeCost": 1,
                    "afterCost": 2, "costLimit": 117, "addedServants": 1, "method": "测试",
                    "reservedSupportSlot": 2}, "warnings": []}

        first = dict(self.events("前排放光狐，先组队", assistant(tool("write_plan", {
            "team": [member], "questKey": None, "mysticCode": None, "turns": []})), reply(), bond_team=empty))
        identifier = first["conversation"]["conversationId"]
        optimize = lambda **extra: dict(self.events("按羁绊优化", assistant(tool("optimize_bond", {"questKey": None, **options})),
                                                    reply(), conversation=identifier, bond_team=empty,
                                                    bond_planner=planner, **extra))
        # Not applied: the workshop is as it was, so the preview is the starting team.
        values = optimize()
        self.assertEqual(seen[-1], [604200, None, None])
        self.assertEqual(values["plan"]["team"], first["plan"]["team"])
        self.assertEqual(values["plan"]["bond"]["patch"][0]["slot"], 4)
        context = json.loads(self.settings.requests[-2][0][0]["content"].split("会话状态（JSON）：", 1)[1])
        self.assertEqual(context["writeContext"]["slots"], [{"slot": 1, "name": "光之高扬斯卡娅", "support": False}])
        # A later turn that only sets member requirements keeps the bond fills and equipment, also on a filled slot.
        grand = {"slot": 1, "servant": None, "support": None, **NO_FIELDS, "grand": True}
        follow = dict(self.events("1 号位设冠位，4 号位要技能 10/10/10", assistant(tool("write_plan", {
            "team": [grand, grand | {"slot": 4, "grand": None, "skills": [10, 10, 10]}], "questKey": None,
            "mysticCode": None, "turns": []})), reply(), conversation=identifier, bond_team=empty))
        self.assertEqual(follow["plan"]["bond"], values["plan"]["bond"])
        self.assertEqual([(row["slot"], row["svtId"], row.get("grandSvt"), row.get("skillLvs")) for row in follow["plan"]["team"]],
                         [(1, 604200, True, None), (4, 7, None, [10, 10, 10])])
        self.assertEqual([(item["text"][-12:], item["slots"]) for item in follow["plan"]["unresolved"]],
                         [("羁绊估算仍是改动前的值。", [])])
        context = json.loads(self.settings.requests[-2][0][0]["content"].split("会话状态（JSON）：", 1)[1])
        self.assertEqual([row["slot"] for row in context["writeContext"]["slots"]], [1, 4])
        # Another servant in a filled slot undoes the planning there, so the estimate goes.
        other = dict(self.events("4 号位换梅林", assistant(tool("write_plan", {
            "team": [{"slot": 4, "servant": 500800, "support": False, **NO_FIELDS}], "questKey": None,
            "mysticCode": None, "turns": []})), reply(), conversation=identifier, bond_team=empty))
        self.assertNotIn("bond", other["plan"])
        self.assertEqual([item["slots"] for item in other["plan"]["unresolved"] if "羁绊估算已移除" in item["text"]], [[4]])
        # The workshop changed since (applied, then edited): the workshop is the starting team.
        changed = deepcopy(EMPTY_PLAN)
        changed["team"][1] = {"slot": 2, "svtId": 500800, "support": False}
        values = optimize(plan=changed)
        self.assertEqual(seen[-1], [None, None, None])
        self.assertEqual(values["plan"]["team"], [])

    def test_bond_planning_starts_from_the_previews_equipment_and_grand_flags(self):
        catalog = deepcopy(CATALOG)
        catalog["equips"] = [{"id": 9400480, "name": "黑之圣杯"}]
        workshop = {"onFieldSvts": [{"svtId": 604200, "supportType": "none", "ceId": 111},
                                    {"svtId": 500800, "supportType": "none", "equip1": {"id": 222}}, None],
                    "backupSvts": [None, None, None]}
        seen = []

        def planner(snapshot, supplied):
            seen.append(deepcopy(snapshot["team"]["onFieldSvts"]))
            return {"data": snapshot, "summary": {"beforeBond": 1, "afterBond": 1, "gain": 0, "beforeCost": 1,
                    "afterCost": 1, "costLimit": 117, "addedServants": 0, "method": "测试",
                    "reservedSupportSlot": 2}, "warnings": []}

        rows = [{"slot": 1, "servant": None, "support": None, **NO_FIELDS, "grand": True,
                 "equips": [{"equip": 9400480, "level": 100, "limitBreak": True}]},
                {"slot": 2, "servant": None, "support": None, **NO_FIELDS, "equips": []}]
        options = dict(ownedServantsOnly=None, ownedEquipsOnly=None, confirmedMlbOnly=None, modifyEquips=None,
                       costLimit=None, excludeServants=[], reservedSupportSlot=None)
        plan = deepcopy(EMPTY_PLAN)
        plan["team"][:2] = [{"slot": 1, "svtId": 604200, "support": False}, {"slot": 2, "svtId": 500800, "support": False}]
        self.settings.outputs.extend([assistant(tool("write_plan", {"team": rows, "questKey": None, "mysticCode": None,
                                                                    "turns": []})),
                                      assistant(tool("optimize_bond", {"questKey": None, **options}, "b")), reply()])
        list(chat.chat_events(self.root, None, "1 号位冠位带黑杯，2 号位不带礼装，然后按羁绊优化", connected=lambda: True,
                              catalog=lambda: catalog, plan=plan, bond_team=workshop, bond_planner=planner))
        first, second, _ = seen[0]
        self.assertEqual((first.get("grandSvt"), first["equip1"], "ceId" in first),
                         (True, {"id": 9400480, "lv": 100, "limitBreak": True}, False))
        self.assertNotIn("equip1", second)

    def test_a_nickname_with_no_match_lists_the_closest_catalogue_aliases(self):
        catalog = deepcopy(CATALOG)
        catalog["servants"].append({"id": 704700, "name": "阿尔托莉雅·卡斯特", "className": "狂", "searchAliases": ["水C呆"]})
        self.settings.outputs.extend([assistant(tool("search", {"kind": "servant", "query": "水CD", "page": 1}),
                                                tool("search", {"kind": "servant", "query": "水X", "page": 1}, "b")),
                                      reply()])
        list(chat.chat_events(self.root, None, "水CD", connected=lambda: True, catalog=lambda: catalog))
        near, none = (json.loads(item["content"]) for item in self.settings.requests[-1][0][-2:])
        # The closest spellings come first, each with its similarity; the model judges them, nothing is cut off.
        self.assertEqual((near["results"][0]["id"], near["results"][0]["matchedAlias"], near["results"][0]["similarity"]),
                         (704700, "水c呆", 0.67))
        self.assertEqual(len(near["results"]), 5)
        self.assertEqual([row["similarity"] for row in near["results"]],
                         sorted((row["similarity"] for row in near["results"]), reverse=True))
        self.assertIn("没有精确匹配", near["message"])
        # One character of two differs (similarity 0.5): still listed, below the closer ones.
        self.assertEqual(len(none["results"]), 5)
        # A name written straight into the plan gets the same hint.
        self.settings.outputs.extend([assistant(tool("write_plan", {"questKey": None, "mysticCode": None, "turns": [],
            "team": [{"slot": 2, "servant": "水CD", "support": False, **NO_FIELDS}]})), reply()])
        values = dict(chat.chat_events(self.root, None, "2 号位水CD", connected=lambda: True, catalog=lambda: catalog))
        self.assertIn("水c呆 → 阿尔托莉雅·卡斯特（狂） 0.67", self.result()["nameIssues"][0]["message"])

    def test_search_finds_bundled_bbc_nicknames(self):
        # agent/chaldea/bbc_servant_ids.json maps 水C呆 to 704700; the catalogue row itself has no such alias.
        catalog = deepcopy(CATALOG)
        catalog["servants"] += [{"id": 504500, "name": "阿尔托莉雅·卡斯特", "className": "术"},
                                {"id": 704700, "name": "阿尔托莉雅·卡斯特", "className": "狂"}]
        self.settings.outputs.extend([assistant(tool("search", {"kind": "servant", "query": "水C呆", "page": 1})), reply()])
        list(chat.chat_events(self.root, None, "水C呆", connected=lambda: True, catalog=lambda: catalog))
        found = json.loads(self.settings.requests[-1][0][-1]["content"])
        self.assertEqual([row["id"] for row in found["results"]], [704700])
        self.assertNotIn("matchedAlias", found["results"][0])

    def test_search_lists_variants_and_owned_reads_only_the_selected_fact(self):
        events = dict(self.events("卫宫和我的光狐怎么样？",
            assistant(tool("search", {"kind": "servant", "query": "卫宫", "page": 1}, "a"),
                      tool("get_servant", {"id": 604200, "part": "owned"}, "b")),
            reply("请确认是哪位卫宫。")))
        context = self.settings.requests[1][0]
        ambiguous, known = (json.loads(item["content"]) for item in context[-2:])
        self.assertLessEqual({200100, 601500}, {item["id"] for item in ambiguous["results"]})
        self.assertEqual((known["id"], known["owned"], known["training"]), (604200, True, None))
        self.assertNotIn("私有库存内容", json.dumps(context, ensure_ascii=False))
        self.assertEqual(events["reply"]["recommend"], [])

    def test_equipment_missing_at_scan_has_unknown_ownership(self):
        catalog = deepcopy(CATALOG)
        catalog["equips"] = [{"id": 9311670, "name": "向着约定的未来"}]
        catalog["inventory"] = {"equips": [], "equipsStatus": {"scanComplete": True, "missingTemplateIds": [9311670]}}
        self.settings.outputs.extend([assistant(tool("get_equip", {"id": 9311670})), reply()])
        list(chat.chat_events(self.root, None, "我有向着约定的未来吗", connected=lambda: True, catalog=lambda: catalog))
        found = self.result()
        self.assertIsNone(found["owned"])
        self.assertIn("不知道", found["note"])

    def test_unscanned_inventory_reports_owned_as_unknown(self):
        catalog = deepcopy(CATALOG)
        catalog["inventory"] = {"servants": [], "servantsStatus": {"scanComplete": False}}
        self.settings.outputs.extend([assistant(tool("search", {"kind": "servant", "query": "光狐", "page": 1})), reply()])
        list(chat.chat_events(self.root, None, "我有光狐吗", connected=lambda: True, catalog=lambda: catalog))
        found = self.result()
        self.assertTrue(all(row["owned"] is None for row in found["results"]))
        self.assertIn("不知道", found["note"])

    def test_servant_parts_are_sliced_and_nickname_search_pages(self):
        list(self.events("我的 CBA 怎么用？",
            assistant(tool("search", {"kind": "servant", "query": "CBA", "page": 1})),
            assistant(tool("get_servant", {"id": 503900, "part": "np"}, "a"),
                      tool("get_servant", {"id": 604200, "part": "skills"}, "b"),
                      tool("get_servant", {"id": 604200, "part": "stats"}, "c")),
            reply()))
        self.assertEqual(json.loads(self.settings.requests[1][0][-1]["content"])["results"][0]["id"], 503900)
        np, skills, stats = (json.loads(item["content"]) for item in self.settings.requests[-1][0][-3:])
        self.assertEqual((np["id"], np["cardColor"]), (503900, "arts"))
        self.assertEqual(np.keys(), {"id", "name", "cardColor", "np"})
        self.assertTrue(skills["skills"] and all(line.startswith(("技能", "职阶被动")) for line in skills["skills"]))
        self.assertEqual(stats["className"], "杀")

    def test_write_plan_accepts_a_catalogue_id_for_a_nickname_the_catalogue_lacks(self):
        member = {"slot": 1, "servant": 604200, "support": False, **NO_FIELDS}
        values = dict(self.events("前排放小狐狸",
            assistant(tool("write_plan", {"team": [member], "questKey": None, "mysticCode": None, "turns": []})),
            reply(), plan=EMPTY_PLAN))
        self.assertEqual(values["plan"]["team"], [{"slot": 1, "svtId": 604200, "support": False, "equipId": None}])

    def test_context_budget_ends_a_tool_loop_and_the_next_turn_learns_why(self):
        request = assistant(tool("get_servant", {"id": 604200, "part": "skills"}))
        dict(self.events("光狐怎么样", reply()))
        messages, tools = self.settings.requests[-1]
        first = len(chat.json_data({"tools": tools, "messages": messages}).encode())
        # Fits the first request, not the second once a full servant record is added.
        with patch.object(chat, "_CONTEXT_BYTES", first + 200):
            events = dict(self.events("光狐怎么样", *[request] * 5))
        cid = events["conversation"]["conversationId"]
        saved = self.record(cid)["turns"][0]
        self.assertEqual((events["error"]["code"], saved["status"]), ("ai_team_context", "error"))
        self.assertEqual(len(saved["calls"]), 1)
        self.assertIn("done", events)
        self.settings.outputs.clear()
        list(self.events("继续", reply("刚才那轮内容太多，换个问法吧。"), conversation=cid))
        state = json.loads(self.settings.requests[-1][0][0]["content"].split("会话状态（JSON）：", 1)[1])
        self.assertEqual(state["previousTurnError"]["code"], "ai_team_context")
        self.assertEqual(state["previousTurnError"]["request"], "光狐怎么样")

    def test_disconnect_before_next_call_is_persisted_as_interrupted(self):
        online = True
        events = self.events("光狐的幕间", assistant(tool("search", {"kind": "quest", "query": "幕间", "page": 1})),
                             connected=lambda: online)
        observed = []
        for name, data in events:
            observed.append((name, data))
            if name == "step":
                online = False
        self.assertNotIn("done", dict(observed))
        self.assertEqual(len(self.settings.requests), 1)
        cid = dict(observed)["conversation"]["conversationId"]
        self.assertEqual(self.record(cid)["turns"][0]["status"], "interrupted")

    def test_request_thinking_level_overrides_mxu_and_is_validated(self):
        values = dict(self.events("光狐怎么样", reply(), thinking="max"))
        self.assertEqual(self.record(values["conversation"]["conversationId"])["turns"][0]["calls"][0]["thinking"], "max")
        rejected = dict(self.events("光狐怎么样", thinking="medium"))
        self.assertEqual(rejected["error"]["code"], "ai_team_thinking")
        self.assertEqual(len(self.settings.requests), 1)

    def test_next_turn_replays_tool_calls_results_and_reasoning(self):
        self.settings.thinking = "high"
        reason = "  需要查询本地资料。\n"
        turn = dict(self.events("我的光狐怎么样",
            assistant(tool("get_servant", {"id": 604200, "part": "skills"}), reasoning=reason),
            assistant(text="你的光狐已持有。", reasoning="最终思考。")))
        active = self.settings.requests[1][0]
        self.assertEqual(active[-2]["reasoning_content"], reason)
        self.assertEqual(active[-1]["tool_call_id"], active[-2]["tool_calls"][0]["id"])
        cid = turn["conversation"]["conversationId"]
        list(self.events("继续说", reply(), conversation=cid))
        history = self.settings.requests[-1][0]
        self.assertEqual([item["role"] for item in history], ["system", "user", "assistant", "tool", "assistant", "user"])
        self.assertEqual(history[2]["tool_calls"][0]["function"]["name"], "get_servant")
        self.assertEqual(json.loads(history[3]["content"])["id"], 604200)
        self.assertEqual(history[4], {"role": "assistant", "content": "你的光狐已持有。", "reasoning_content": "最终思考。"})
        self.settings.thinking = "disabled"
        list(self.events("再说", reply(), conversation=cid))
        self.assertNotIn("reasoning_content", json.dumps(self.settings.requests[-1][0]))

    def test_history_compacts_old_tool_results_before_dropping_turns(self):
        first = dict(self.events("光狐怎么样", assistant(tool("get_servant", {"id": 604200, "part": "skills"})), reply("持有。")))
        cid = first["conversation"]["conversationId"]
        list(self.events("继续", reply("好。"), conversation=cid))
        full, tools = self.settings.requests[-1]
        result = json.loads(full[3]["content"])
        self.assertEqual(result["id"], 604200)
        self.assertGreater(len(full[3]["content"].encode()), 300)
        # A budget that fits the turn only once its tool result is omitted.
        budget = len(chat.json_data({"tools": tools, "messages": full}).encode()) - len(full[3]["content"].encode()) + 300
        with patch.object(chat, "_CONTEXT_BYTES", budget):
            list(self.events("再问", reply(), conversation=cid))
        messages = self.settings.requests[-1][0]
        self.assertEqual(messages[1]["content"], "光狐怎么样")
        self.assertEqual(messages[2]["tool_calls"][0]["function"]["name"], "get_servant")
        self.assertEqual(json.loads(messages[3]["content"]).keys(), {"omitted"})
        self.assertEqual(messages[4]["content"], "持有。")

    def test_conversation_saved_before_tool_replay_keeps_message_and_reply(self):
        first = dict(self.events("光狐怎么样", assistant(tool("get_servant", {"id": 604200, "part": "skills"})), reply("持有。")))
        cid = first["conversation"]["conversationId"]
        path = self.root / "config/BattleEditor/ai-team/conversations" / f"{cid}.json"
        doc = json.loads(path.read_text("utf-8"))
        for call in doc["turns"][0]["calls"]:
            call.pop("assistant")
        path.write_text(json.dumps(doc, ensure_ascii=False), "utf-8")
        list(self.events("继续", reply(), conversation=cid))
        messages = self.settings.requests[-1][0]
        self.assertEqual([(m["role"], m["content"]) for m in messages[1:]],
                         [("user", "光狐怎么样"), ("assistant", "持有。"), ("user", "继续")])

    def test_history_budget_discards_oldest_whole_turn_and_keeps_state(self):
        first = dict(self.events("最早的长请求 " + "甲" * 5000, reply("最早的回复。")))
        cid = first["conversation"]["conversationId"]
        list(self.events("最近问的内容", reply("最近回复。"), conversation=cid))
        previous, tools = self.settings.requests[-1]
        retained = [previous[0], {"role": "user", "content": "最近问的内容"},
                    {"role": "assistant", "content": "最近回复。"}, {"role": "user", "content": "我再追问"}]
        budget = len(chat.json_data({"tools": tools, "messages": retained}).encode())
        with patch.object(chat, "_CONTEXT_BYTES", budget):
            list(self.events("我再追问", reply(), conversation=cid))
        messages, _ = self.settings.requests[-1]
        self.assertEqual([msg["content"] for msg in messages[1:]], ["最近问的内容", "最近回复。", "我再追问"])
        context = json.loads(messages[0]["content"].split("会话状态（JSON）：", 1)[1])
        self.assertEqual(context["costLimit"], 117)
        self.assertEqual(context["plan"], EMPTY_PLAN)
        self.assertEqual(len(self.record(cid)["turns"]), 3)

    def test_start_cost_and_session_errors_stop_before_model(self):
        self.assertEqual(dict(self.events("梅林", cost_limit=True))["error"]["code"], "ai_team_constraints")
        with closing(self.events("梅林")) as active:
            cid = next(active)[1]["conversationId"]
            self.assertEqual(dict(self.events("梅林", conversation=cid))["error"]["code"], "ai_team_conversation_busy")
        self.assertEqual(dict(self.events("梅林", conversation="../unsafe"))["error"]["code"], "ai_team_conversation_id")
        self.assertEqual(dict(self.events("梅林", conversation="0" * 32))["error"]["code"], "ai_team_conversation_missing")
        self.assertFalse(self.settings.requests)
