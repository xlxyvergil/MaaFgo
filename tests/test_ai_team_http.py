"""Exercise the AI tab over its production loopback HTTP and SSE boundary."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from agent.battle_editor.ai_team import chat
from agent.battle_editor.server import create_server


class AiTeamHTTPTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        web = self.root / "assets/web/battle-editor"
        web.mkdir(parents=True)
        (web / "index.html").write_text("editor", encoding="utf-8")
        self.server = create_server(self.root, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.stop()
        self.thread.join()
        self.server.server_close()

    def connect(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        request_headers = {"X-Editor-Token": self.server.token, "Content-Type": "application/json"}
        conn.request(method, path, json.dumps(body) if body is not None else None,
                     {**request_headers, **(headers or {})})
        return conn, conn.getresponse()

    def request(self, *args, **kwargs):
        conn, response = self.connect(*args, **kwargs)
        with response:
            data = response.read()
        conn.close()
        return response.status, json.loads(data)

    def test_new_routes_share_security_boundary_before_access(self):
        routes = [("GET", "status"), ("GET", "quests?q=sample"), ("POST", "search"),
                  ("POST", "chat"), ("GET", "training"), ("PUT", "training/8")]
        for method, route in routes:
            with self.subTest(route=route):
                status, result = self.request(method, "/api/ai-team/" + route, {},
                                              headers={"X-Editor-Token": ""})
                self.assertEqual((status, result["error"]["code"]), (403, "invalid_token"))
        for header, code in [({"Host": "outside.invalid"}, "invalid_host"),
                             ({"Origin": "https://outside.invalid"}, "invalid_origin"),
                             ({"X-Editor-Project": "other"}, "project_mismatch")]:
            self.assertEqual(self.request("PUT", "/api/ai-team/training/8", {"np": 2}, header)[1]["error"]["code"], code)
        self.assertFalse((self.root / "config/BattleEditor/ai-team/training.json").exists())

    def test_capability_training_and_inventory_refresh(self):
        self.assertTrue(self.request("GET", "/api/capabilities")[1]["features"]["aiTeam"])
        self.assertEqual(self.request("GET", "/api/ai-team/training"), (200, {"entries": []}))
        entry = self.request("PUT", "/api/ai-team/training/8", {"np": 2})[1]
        self.assertEqual(entry["np"], 2)
        status = self.request("GET", "/api/ai-team/status")[1]
        self.assertEqual(status["inventory"]["servants"], {
            "available": False, "scanComplete": False, "count": 0, "generatedAt": None})
        self.assertEqual(status["training"]["count"], 1)
        self.assertFalse(status["model"]["configured"])
        folder = self.root / "config/Inventory"
        folder.mkdir(parents=True)
        (folder / "player_servants.json").write_text('{"servants":[8],"scan_complete":true,"generated_at":"fixture"}', "utf-8")
        self.assertEqual(self.request("GET", "/api/ai-team/status")[1]["inventory"]["servants"],
                         {"available": True, "scanComplete": True, "count": 1, "generatedAt": "fixture"})
        self.assertEqual(self.request("GET", "/api/ai-team/training")[1]["entries"], [entry])
        self.assertTrue(self.request("PUT", "/api/ai-team/training/8", {})[1]["deleted"])
        self.assertEqual(self.request("PUT", "/api/ai-team/training/-1", {})[0], 400)

    def test_get_quests_then_search_without_model(self):
        status, result = self.request("GET", "/api/ai-team/quests?q=saber-94145437")
        self.assertEqual(status, 200)
        quest = result["quests"][0]
        self.assertEqual(quest["kind"], "grand")
        with patch("agent.battle_editor.ai_team.ranking.search_common_teams",
                   return_value={"total": 14, "nextOffset": None, "teams": []}) as fetch:
            self.assertEqual(self.request("POST", "/api/ai-team/search", {"questKey": quest["key"], "offset": 12}),
                             (200, {"questKey": quest["key"], "total": 14, "nextOffset": None, "teams": [],
                                    "constraints": {"require": [], "exclude": [], "costLimit": 117}}))
            fetch.assert_called_once_with(quest["key"], resolved_quest=quest, offset=12)
        self.assertEqual(self.request("GET", "/api/ai-team/quests?q=a&q=b")[0], 400)
        self.assertEqual(self.request("POST", "/api/ai-team/search", {"questKey": {"url": "invalid"}})[0], 400)
        self.assertEqual(self.request("POST", "/api/ai-team/chat", {"message": 42})[0], 400)

    def test_sse_error_and_done_are_separate_frames(self):
        conn, response = self.connect("POST", "/api/ai-team/chat", {"message": "测试组队"})
        with response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get_content_type(), "text/event-stream")
            self.assertIsNone(response.getheader("Content-Length"))
            frames = response.read().decode().strip().split("\n\n")
        conn.close()
        self.assertEqual([frame.splitlines()[0] for frame in frames], ["event: error", "event: done"])
        self.assertEqual(json.loads(frames[0].split("data: ")[1])["code"], "ai_team_model")

    def test_streaming_reply_reaches_browser_before_the_last_chunk(self):
        from test_ai_team_chat import CATALOG
        from agent.battle_editor.ai_team.openai_compat import ChatResult

        received = threading.Event()

        def stream(messages, tools):
            yield "前辈"
            # Same bound as the loopback connection. A buffered response deadlocks here.
            if not received.wait(5):
                raise AssertionError("first delta was buffered")
            yield "，你好"
            return ChatResult({"role": "assistant", "content": "前辈，你好"}, 0, {})

        settings = Mock(model="fixture", thinking="disabled", problem=None)
        settings.provider.return_value.stream_chat.side_effect = stream
        with patch.object(chat, "load_settings", return_value=settings), \
                patch.object(self.server, "catalog", return_value=CATALOG):
            conn, res = self.connect("POST", "/api/ai-team/chat", {"message": "你好", "stream": True})
            self.addCleanup(conn.close)
            events = []
            with res:
                while line := res.readline():
                    event = line.decode().strip().removeprefix("event: ")
                    data = json.loads(res.readline().decode().removeprefix("data: "))
                    res.readline()
                    events.append((event, data))
                    if event == "delta":
                        received.set()
        self.assertEqual([name for name, _ in events], ["conversation", "delta", "delta", "sent", "reply", "done"])
        self.assertEqual("".join(row["text"] for name, row in events if name == "delta"),
                         dict(events)["reply"]["text"])
        settings.provider.return_value.chat.assert_not_called()

    def test_resume_preview_requires_a_boolean(self):
        status, error = self.request("POST", "/api/ai-team/chat", {"message": "继续", "resumePreview": "false"})
        self.assertEqual(status, 400)
        self.assertIn("resumePreview", error["error"]["message"])

    def test_invalid_plan_summary_is_rejected_as_sse_before_loading_credentials(self):
        valid = {"team": [None] * 6, "mysticCodeId": None, "turns": 0}
        variants = [None, valid | {"team": []}, valid | {"turns": -1}, valid | {"turns": False},
                    valid | {"mysticCodeId": 0}, valid | {"mysticCodeId": True},
                    *[valid | {"team": [member] + [None] * 5} for member in (
                        {"slot": 2, "svtId": 9, "support": False},
                        {"slot": 1, "svtId": 0, "support": False},
                        {"slot": 1, "svtId": True, "support": False},
                        {"slot": 1, "svtId": 9, "support": "false"},
                        {"slot": 1, "svtId": 9, "support": False, "inventory": []},
                    )]]
        with patch.object(chat, "load_settings") as settings:
            for plan in variants:
                with self.subTest(plan=plan):
                    conn, response = self.connect("POST", "/api/ai-team/chat", {"message": "测试组队", "plan": plan})
                    with response:
                        self.assertEqual(response.status, 200)
                        frames = response.read().decode().strip().split("\n\n")
                    conn.close()
                    self.assertEqual([frame.splitlines()[0] for frame in frames], ["event: error", "event: done"])
                    self.assertEqual(json.loads(frames[0].split("data: ")[1])["code"], "ai_team_plan")
        settings.assert_not_called()

    def test_live_preview_reaches_the_next_tool_call_and_is_corrected_before_display(self):
        from test_ai_team_chat import CATALOG, NO_FIELDS, FakeSettings, assistant, reply, tool

        def write(slot, svt):
            member = {"slot": slot, "servant": svt, "support": False, **NO_FIELDS}
            return assistant(tool("write_plan", {"questKey": None, "mysticCode": None, "team": [member],
                                                  "turns": []}, f"call-{svt}"))

        fake = FakeSettings(outputs=[write(1, 604200), write(2, 500800), reply("预览已调整。")])
        reports, plans = [], []
        with patch.object(chat, "load_settings", return_value=fake), \
                patch.object(self.server, "catalog", return_value=CATALOG):
            conn, response = self.connect("POST", "/api/ai-team/chat", {"message": "组队", "checkPreview": True})
            with response:
                while line := response.readline():
                    event = line.decode().strip().removeprefix("event: ")
                    data = json.loads(response.readline().decode().removeprefix("data: "))
                    response.readline()
                    if event == "check":
                        slot = data["plan"]["team"][-1]["slot"]
                        reports.append(slot)
                        preview = {"id": data["id"], "failed": [], "warnings": [], "data": {
                            "title": "仅本地草稿", "actions": [], "team": {
                                "onFieldSvts": [{"svtId": 604200}, None, None], "backupSvts": [None]*3}}}
                        if slot == 1:
                            preview["data"]["team"]["onFieldSvts"][1] = {"svtId": 604200}
                            preview["failed"] = ["第 1 回合：目标尚未上场"]
                            preview["warnings"] = ["超出基础 CD 预览"]
                        self.assertEqual(self.request("POST", "/api/ai-team/check", preview)[0], 200)
                        self.assertEqual(self.request("POST", "/api/ai-team/check", preview)[0], 409)
                    elif event == "plan":
                        plans.append(data)
                    elif event == "done":
                        break
            conn.close()
        self.assertEqual(reports, [1, 2])
        self.assertEqual(len(plans), 1)
        self.assertEqual([row["svtId"] for row in plans[0]["team"]], [604200, 500800])
        self.assertFalse(plans[0]["workshop"]["errors"])
        first = json.loads(fake.requests[1][0][-1]["content"])["workshop"]
        self.assertTrue(first["errors"])
        self.assertIn("超出基础 CD 预览", first["warnings"])
        self.assertEqual(first["failed"], ["第 1 回合：目标尚未上场"])
        self.assertNotIn("仅本地草稿", json.dumps(fake.requests, ensure_ascii=False))
        record, = (self.root / "config/BattleEditor/ai-team/conversations").glob("*.json")
        self.assertNotIn("仅本地草稿", record.read_text("utf-8"))
        self.assertEqual(self.server.team_checks, {})
        self.assertFalse(list((self.root / "config/Battle").glob("*.json")))

    def test_cancel_during_preview_check_releases_the_request_and_stops_chat(self):
        from test_ai_team_chat import CATALOG, NO_FIELDS, FakeSettings, assistant, tool
        member = {"slot": 1, "servant": 604200, "support": False, **NO_FIELDS}
        fake = FakeSettings(outputs=[assistant(tool("write_plan", {
            "questKey": None, "mysticCode": None, "team": [member], "turns": []}))])
        with patch.object(chat, "load_settings", return_value=fake), \
                patch.object(self.server, "catalog", return_value=CATALOG):
            conn, response = self.connect("POST", "/api/ai-team/chat", {"message": "组队", "checkPreview": True})
            with response:
                while line := response.readline():
                    if line.strip() == b"event: check":
                        self.assertTrue(self.server.team_checks)
                        break
                else:
                    self.fail("missing check event")
            conn.close()
            self.server.stop()
            self.thread.join()
            self.server.server_close()
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(self.server.team_checks, {})

    def test_aborting_fetch_during_first_call_prevents_second(self):
        started, release = threading.Event(), threading.Event()
        completed_write = threading.Event()
        settings = Mock(problem=None, model="fixture", thinking="disabled")
        def complete(messages, tools):
            started.set()
            if not release.wait(5):
                raise AssertionError("client did not cancel")
            return Mock(message={"role": "assistant", "content": "测试"}, elapsed_ms=1, usage={"total_tokens": 1})
        settings.provider.return_value.chat.side_effect = complete
        original = chat.BattleStorage.write_editor_json
        def observe_write(storage, path, document):
            original(storage, path, document)
            if document["turns"][-1]["calls"]:
                completed_write.set()
        with patch.object(chat, "load_settings", return_value=settings), \
                patch.object(chat.BattleStorage, "write_editor_json", observe_write), \
                patch.object(self.server, "catalog", return_value={"servants": []}):
            conn, response = self.connect("POST", "/api/ai-team/chat", {"message": "组队"})
            try:
                self.assertEqual(response.readline().strip(), b"event: conversation")
                cid = json.loads(response.readline().removeprefix(b"data: "))["conversationId"]
                self.assertTrue(started.wait(5))
            finally:
                response.close()
                conn.close()
                release.set()
            self.assertTrue(completed_write.wait(5))
        self.assertEqual(settings.provider.call_count, 1)
        self.assertEqual(settings.provider.return_value.chat.call_count, 1)
        file = self.root / "config/BattleEditor/ai-team/conversations" / f"{cid}.json"
        turn, = json.loads(file.read_text("utf-8"))["turns"]
        self.assertEqual((turn["status"], len(turn["calls"])), ("interrupted", 1))
