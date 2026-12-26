"""MCP protocol and Windows transport tests. Never use a player's MXU or credentials."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

if sys.platform == "win32":
    import _winapi as win

SCRIPT = Path(__file__).resolve().parents[1] / "agent" / "maafgo_mcp.py"
spec = importlib.util.spec_from_file_location("maafgo_mcp", SCRIPT)
mcp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mcp)
TOKEN = "ab" * 32
PAIR = {"MAAFGO_MCP_PID": str(os.getpid()), "MAAFGO_MCP_TOKEN": TOKEN}
MODERN = {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                     "io.modelcontextprotocol/clientCapabilities": {}}}


def rpc(method, rpc_id=None, **params):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if rpc_id is not None:
        message["id"] = rpc_id
    return (json.dumps(message, ensure_ascii=False) + "\n").encode()


def init(version="2025-11-25"):
    return rpc("initialize", 0, protocolVersion=version, capabilities={},
               clientInfo={"name": "测试", "version": "1"})


READY = init() + rpc("notifications/initialized")


def run(source):
    output = io.BytesIO()
    mcp.serve(io.BytesIO(source), output)
    return [json.loads(line) for line in output.getvalue().splitlines()]


class ProtocolTests(unittest.TestCase):
    def test_packaging_keeps_the_standalone_entry_and_normal_agent(self):
        installer = SCRIPT.parents[1] / "tools" / "install-MXU.py"
        module_spec = importlib.util.spec_from_file_location("mxu_mcp_package", installer)
        package = importlib.util.module_from_spec(module_spec)
        with patch.object(sys, "path", sys.path.copy()):
            module_spec.loader.exec_module(package)
        with tempfile.TemporaryDirectory(prefix="MaaFgo MCP 测试 ") as tmp:
            package.working_dir = Path(tmp) / "src"
            package.install_path = Path(tmp) / "package"
            src = package.working_dir / "agent"
            src.mkdir(parents=True)
            (src / SCRIPT.name).write_bytes(SCRIPT.read_bytes())
            (src / "main.py").write_text("", encoding="utf-8")
            package.install_path.mkdir()
            interface = package.install_path / "interface.json"
            interface.write_text('{"version":"fixture","agent":{}}', encoding="utf-8")
            package.install_agent()
            config = json.loads(interface.read_text(encoding="utf-8"))
            self.assertEqual(config["agent"]["child_args"], ["-u", "./agent/main.py"])
            self.assertEqual(config["version"], "fixture")
            script = package.install_path / "agent" / SCRIPT.name
            child = subprocess.run([sys.executable, "-I", "-B", "-u", str(script)],
                                   input=READY + rpc("tools/list", 1), cwd=tmp,
                                   capture_output=True, timeout=15, check=True)
            self.assertEqual(child.stderr, b"")
            self.assertEqual(len(json.loads(child.stdout.splitlines()[-1])["result"]["tools"]), 8)

    def test_isolated_subprocess_from_other_directory(self):
        stream = READY + rpc("tools/list", 1) + rpc("tools/call", "工具", name="get_context")
        child = subprocess.run([sys.executable, "-I", "-B", str(SCRIPT)], input=stream,
                               cwd=SCRIPT.parents[1] / "tests", capture_output=True, timeout=15,
                               env={**os.environ, **PAIR, "MAAFGO_MCP_PID": ""}, check=True)
        self.assertEqual(child.stderr, b"")
        self.assertNotIn(TOKEN.encode(), child.stdout)
        hello, tools, error = [json.loads(line) for line in child.stdout.splitlines()]
        self.assertEqual(hello["result"]["capabilities"], {"tools": {}})
        self.assertEqual([tool["name"] for tool in tools["result"]["tools"]],
                         ["get_context", "inspect_mxu_task", "preview_run", "start_run", "get_run", "stop_run",
                          "search_maafgo_guide", "lookup_fgo"])
        self.assertEqual(error["id"], "工具")
        self.assertTrue(error["result"]["isError"])
        self.assertEqual(error["result"]["structuredContent"]["code"], "unpaired")

    def test_legacy_negotiation_and_readiness(self):
        for version in mcp.LEGACY:
            self.assertEqual(run(init(version))[0]["result"]["protocolVersion"], version)
        result = run(rpc("ping", "p") + init("unknown") + rpc("tools/list", 1)
                     + rpc("notifications/initialized") + rpc("tools/list", 2)
                     + rpc("unknown", 3) + init())
        self.assertEqual(result[0]["result"], {})
        self.assertEqual(result[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertIn("error", result[2])
        self.assertIn("tools", result[3]["result"])
        self.assertEqual(result[4]["error"]["code"], -32601)
        self.assertIn("error", result[5])
        self.assertIn("error", run(rpc("initialize", 1, protocolVersion="2025-11-25"))[0])

    def test_stateless_modern_requests_do_not_open_legacy_session(self):
        incompatible = {**MODERN["_meta"], "io.modelcontextprotocol/protocolVersion": "unknown"}
        discover, tools, bad, legacy = run(rpc("server/discover", 1, **MODERN)
                                           + rpc("tools/list", 2, **MODERN)
                                           + rpc("tools/list", 3, _meta=incompatible)
                                           + rpc("tools/list", 4))
        self.assertIn(mcp.MODERN, discover["result"]["supportedVersions"])
        self.assertEqual(tools["result"]["resultType"], "complete")
        self.assertEqual(tools["result"]["cacheScope"], "private")
        self.assertEqual(tools["result"]["ttlMs"], 0)
        self.assertEqual(bad["error"]["code"], -32022)
        self.assertIn(mcp.MODERN, bad["error"]["data"]["supported"])
        self.assertIn("error", legacy)

    def test_recover_from_bad_framing_and_reject_duplicate_keys(self):
        start = rpc("tools/call", 4, name="start_run", arguments={"plan_id": "p", "request_id": "k"})
        bad = (b"\xff\nNaN\n[]\n{}\n" + b" " * (mcp.MAX_LINE + 1) + start
               + start.replace(b'"plan_id":', b'"plan_id":"x","plan_id":'))
        with patch.object(mcp, "_call") as call:
            results = run(READY + bad + rpc("ping", 5) + start.rstrip())
        call.assert_not_called()
        self.assertEqual([r["error"]["code"] for r in results[1:-2]],
                         [-32700, -32700, -32600, -32600, -32700, -32700])
        self.assertEqual(results[-2]["result"], {})
        self.assertEqual(results[-1]["error"]["code"], -32700)

    def test_notify_never_dispatches_or_replies(self):
        with patch.object(mcp, "_call") as call:
            results = run(READY + rpc("notifications/custom")
                          + rpc("tools/call", name="start_run", arguments={"plan_id": "p", "request_id": "r"}))
        call.assert_not_called()
        self.assertEqual(len(results), 1)

    def test_invalid_arguments_cannot_inject_targets_or_approval(self):
        arguments = {"plan_id": "p", "request_id": "req"}
        with patch.object(mcp, "_call") as call:
            for args in [[], {}, {"plan_id": "p"}, dict(arguments, confirmed=True),
                         dict(arguments, token="fake"), dict(arguments, pipeline={}),
                         dict(arguments, instance_id="other"), dict(arguments, plan_id="../x"),
                         dict(arguments, request_id="\n"), dict(arguments, plan_id=True),
                         dict(arguments, request_id="x" * 65)]:
                with self.subTest(args=args):
                    reply = run(READY + rpc("tools/call", 1, name="start_run", arguments=args))[-1]
                    self.assertTrue(reply["result"]["isError"])
            for params in [{"name": "execute"}, {"name": []}, {"name": "start_run", "arguments": arguments,
                                                                 "confirmed": True}]:
                self.assertEqual(run(READY + rpc("tools/call", 1, **params))[-1]["error"]["code"], -32602)
            call.assert_not_called()

    def test_catalogue_and_draft_schema(self):
        tools = {item["name"]: item for item in run(READY + rpc("tools/list", 1))[1]["result"]["tools"]}
        for name in ("inspect_mxu_task", "preview_run"):
            tool = tools[name]
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertEqual(tool["inputSchema"]["required"], ["instance_id"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        inspect = tools["inspect_mxu_task"]["inputSchema"]["properties"]
        self.assertEqual(set(inspect), {"instance_id", "task", "option", "query", "page", "page_size"})
        self.assertEqual(inspect["page_size"]["maximum"], 50)
        draft = tools["preview_run"]["inputSchema"]["properties"]["tasks"]
        self.assertEqual((draft["minItems"], draft["maxItems"]), (1, 100))
        self.assertEqual(draft["items"]["required"], ["name"])
        self.assertFalse(draft["items"]["additionalProperties"])
        self.assertFalse(tools["start_run"]["annotations"]["readOnlyHint"])

    def test_invalid_catalogue_queries_and_drafts_never_reach_the_pipe(self):
        def fails(name, extras, expected):
            args = {"instance_id": "target", **extras}
            result = run(READY + rpc("tools/call", 1, name=name, arguments=args))[-1]["result"]
            self.assertTrue(result["isError"])
            self.assertEqual(result["structuredContent"]["code"], expected)

        with patch.object(mcp, "_call") as call:
            for bad in [{"task": ""}, {"task": None}, {"query": True}, {"option": "战斗次数"},
                        {"page": 0}, {"page": True}, {"page": 1.1}, {"page": 2**32},
                        {"page_size": 0}, {"page_size": 51}]:
                with self.subTest(bad_query=bad):
                    fails("inspect_mxu_task", bad, "invalid_query")
            for bad in [{"pageSize": 4}, {"tasks": []}, {"instance_id": "../test"}]:
                with self.subTest(bad_query=bad):
                    fails("inspect_mxu_task", bad, "invalid_arguments")
            for tasks in [False, {}, [], None, ["截图"], [None], [{"options": {}}], [{"name": " "}],
                          [{"name": "截图", "pipeline_override": {"a": {}}}],
                          [{"name": "截图", "confirmed": True}], [{"name": "截图", "enabled": True}],
                          [{"name": "截图", "entry": "替换入口"}], [{"name": "截图", "options": []}]]:
                with self.subTest(bad_tasks=tasks):
                    fails("preview_run", {"tasks": tasks}, "invalid_draft")
            for options in [{"": True}, {"x": None}, {"x": [1]}, {"x": [False]}, {"x": {}},
                            {"x": {"k": []}}, {"x": {"k": {}}}, {"x": {"k": False}},
                            {"x": 2**53}, {"__proto__": True}, {"x": {"constructor": "a"}},
                            {"pipeline_override": "foo"}, {"pipeline": {}}, {"x": "A\x00B"}]:
                with self.subTest(bad_options=options):
                    fails("preview_run", {"tasks": [{"name": "截图", "options": options}]}, "invalid_draft")
            fails("preview_run", {"confirmed": True}, "invalid_arguments")
            fails("preview_run", {"tasks": [{"name": "截图"}] * 101}, "draft_too_large")
            call.assert_not_called()

    def test_temporary_plan_uses_ordered_tasks_without_changing_selections(self):
        tasks = [
            {"name": "截图"}, {"name": "每日1石"},
            {"name": "芥雏子学姐连续代打", "options": {"原生自动战斗次数": {"battle_count": 50},
              "吃苹果": "彩苹果", "满羁绊自动喂梦火": True, "喂梦火号位": ["slot1", "slot4"],
              "原生自动战斗是否使用茶壶": "Yes", "原生自动战斗星图等级": 2}},
            {"name": "截图"}, {"name": "__MXU_NOTIFY__", "options": {
                "__MXU_NOTIFY_OPTION__": {"title": "完成", "body": "已完成\n请核对结果"}}},
        ]
        summaries = [{"name": t["name"], "risks": risk} for t, risk in zip(
            tasks, [[], ["paidQuartz"], ["ap", "quartz", "flame", "teapot"], [], []])]
        data = {"planId": "p", "temporary": True, "canStart": True, "summaries": summaries}
        with patch.object(mcp, "_call", return_value=(data, None)) as call:
            result = run(READY + rpc("tools/call", 1, name="preview_run",
                                     arguments={"instance_id": "tab", "tasks": tasks}))[-1]["result"]
            call.assert_called_once()
            self.assertEqual(call.call_args.args[:2], ("preview", {"instanceId": "tab", "tasks": tasks}))
        preview = result["structuredContent"]
        self.assertIn("临时标签", preview["message"])
        self.assertEqual(preview["planId"], "p")
        self.assertEqual([s["name"] for s in preview["summaries"]], [t["name"] for t in tasks])
        self.assertIn("付费圣晶石", preview["summaries"][1]["riskLabels"][0])
        for risk in ("彩苹果", "梦火", "茶壶"):
            self.assertIn(risk, str(preview["summaries"][2]["riskLabels"]))
        self.assertEqual(preview, json.loads(result["content"][0]["text"]))
        self.assertNotIn("已完成", str(result))

    def test_error_fields_are_restricted_to_argument_names_not_values_or_paths(self):
        tasks = [{"name": "截图", "options": {"战斗次数": "secret-input"}}]
        stream = READY + rpc("tools/call", 1, name="preview_run", arguments={"instance_id": "tab", "tasks": tasks})
        for field in ("战斗次数", "secret-input", "C:\\private", TOKEN, {}, None):
            def reject(pid, payload, cancelled):
                return {"version": 1, "requestId": json.loads(payload)["requestId"], "ok": False,
                        "error": {"code": "invalid_value", "field": field, "secret": TOKEN}}

            with self.subTest(field=field), patch.dict(os.environ, PAIR), \
                    patch.object(mcp.sys, "platform", "win32"), patch.object(mcp, "_exchange", side_effect=reject):
                error = run(stream)[-1]["result"]
                self.assertTrue(error["isError"])
                self.assertEqual(error["structuredContent"]["code"], "invalid_value")
                self.assertEqual(error["structuredContent"].get("field"), "战斗次数" if field == "战斗次数" else None)
                self.assertNotIn(TOKEN, str(error))
                self.assertNotIn("secret-input", str(error))
                self.assertNotIn("private", str(error))

    def test_utf8_bytes_limit_includes_the_full_pipe_envelope(self):
        tasks = [{"name": "测试", "options": {"text": "测" * 175000}}]
        stream = READY + rpc("tools/call", 1, name="preview_run", arguments={"instance_id": "tab", "tasks": tasks})
        self.assertLess(len(stream), mcp.MAX_LINE)
        with patch.dict(os.environ, PAIR), patch.object(mcp.sys, "platform", "win32"), \
                patch.object(mcp, "_exchange") as exchange:
            error = run(stream)[-1]["result"]
            self.assertEqual(error["structuredContent"]["code"], "draft_too_large")
            exchange.assert_not_called()

    def test_cancellation_drops_pending_response_without_stopping_tasks(self):
        def pending(command, fields, cancelled):
            self.assertTrue(cancelled.wait(2))
            return {"status": "running"}, None

        with patch.object(mcp, "_call", side_effect=pending) as call:
            results = run(READY + rpc("tools/call", "s", name="get_run", arguments={"run_id": "r"})
                          + rpc("notifications/cancelled", requestId="s") + rpc("ping", 2))
        self.assertEqual([r["id"] for r in results], [0, 2])
        call.assert_called_once()
        self.assertEqual(call.call_args.args[0], "get_run")

    def test_all_commands_send_exact_fields_and_structured_content(self):
        def paired(pid, payload, cancelled):
            self.assertEqual(pid, os.getpid())
            self.assertTrue(payload.endswith(b"\n"))
            self.request = json.loads(payload)
            return {"version": 1, "requestId": self.request["requestId"], "ok": True,
                    "data": {"name": "日服", "runId": "r", "status": "awaiting_confirmation"}}

        with patch.dict(os.environ, PAIR), patch.object(mcp.sys, "platform", "win32"), \
                patch.object(mcp, "_exchange", side_effect=paired):
            for name, args, command, targets in [
                ("get_context", {}, "context", {}),
                ("inspect_mxu_task", {"instance_id": "abc"}, "inspect", {"instanceId": "abc", "catalog": {}}),
                ("inspect_mxu_task", {"instance_id": "abc", "task": "日常战斗", "option": "吃苹果",
                                      "query": "金", "page": 2, "page_size": 50}, "inspect",
                 {"instanceId": "abc", "catalog": {"task": "日常战斗", "option": "吃苹果",
                                                   "query": "金", "page": 2, "pageSize": 50}}),
                ("preview_run", {"instance_id": "abc"}, "preview", {"instanceId": "abc"}),
                ("preview_run", {"instance_id": "abc", "tasks": [{"name": "截图"}]}, "preview",
                 {"instanceId": "abc", "tasks": [{"name": "截图"}]}),
                ("start_run", {"plan_id": "p", "request_id": "once"}, "start", {"planId": "p"}),
                ("get_run", {"run_id": "r"}, "get_run", {"runId": "r"}),
                ("stop_run", {"run_id": "r"}, "stop", {"runId": "r"}),
            ]:
                with self.subTest(name=name):
                    tool = rpc("tools/call", "rpc", name=name, arguments=args, **MODERN)
                    result = run(tool)[0]["result"]
                    self.assertFalse(result["isError"])
                    request_id = self.request["requestId"]
                    self.assertNotEqual(request_id, "rpc")
                    if command == "start":
                        self.assertEqual(request_id, "once")
                    self.assertEqual(self.request, {"version": 1, "command": command, "token": TOKEN,
                                                    "requestId": request_id, **targets})
                    self.assertNotIn(TOKEN, str(result))
                    self.assertEqual(result["structuredContent"], json.loads(result["content"][0]["text"]))
                    self.assertIn("允许本次运行", result["structuredContent"]["message"])

    def test_bad_credentials_never_connect(self):
        with patch.object(mcp, "_exchange") as exchange:
            for pid, token in [("1", ""), ("0", TOKEN), ("../", TOKEN), ("1", "A" * 64), ("4294967296", TOKEN)]:
                with patch.dict(os.environ, MAAFGO_MCP_PID=pid, MAAFGO_MCP_TOKEN=token):
                    result = run(READY + rpc("tools/call", 1, name="get_context"))[-1]
                    self.assertEqual(result["result"]["structuredContent"]["code"], "unpaired")
            exchange.assert_not_called()

    def test_preview_and_terminal_reasons_are_explained_without_changing_status(self):
        for reason, phrase in [("blocked", "重新预览"), ("queue_not_allowed", "前置动作"),
                               ("declined", "未获玩家同意"), ("confirmation_expired", "确认超时"),
                               ("cancelled", "取消"), ("plan_changed", "重新预览")]:
            data = {"reason": reason, "canStart": False}
            result = mcp._tool_result(mcp.MODERN, data)["result"]
            self.assertFalse(result["isError"])
            self.assertIn(phrase, result["structuredContent"]["message"])
            self.assertEqual(result["structuredContent"]["reason"], reason)
            self.assertNotIn("planId", result["structuredContent"])
        limited = mcp._tool_result(mcp.MODERN, code="preview_limit")["result"]
        self.assertTrue(limited["isError"])
        self.assertIn("等待两分钟", limited["structuredContent"]["message"])
        context = {"lastRun": {"status": "stopped", "reason": "declined"}}
        last = mcp._tool_result(mcp.MODERN, context)["result"]["structuredContent"]["lastRun"]
        self.assertEqual(last["status"], "stopped")
        self.assertIn("未获玩家同意", last["message"])

    def test_preview_discloses_cost_and_screenshot_scope(self):
        for kind, phrase in [("battle", "消耗 AP"), ("screenshot", "仅保存在本机")]:
            data = {"details": {"kind": kind}, "planId": "plan", "canStart": True}
            result = mcp._tool_result(mcp.MODERN, data)["result"]["structuredContent"]
            self.assertIn(phrase, result["message"])
            self.assertEqual(result["planId"], "plan")

    def test_timeout_and_stale_or_sensitive_replies_do_not_retry_or_leak(self):
        request = READY + rpc("tools/call", 1, name="start_run", arguments={"plan_id": "p", "request_id": "req"})
        base = {"version": 1, "requestId": "req", "ok": True, "data": {}}
        for reply, expected in [
            (TimeoutError(TOKEN), "invalid_reply"), (FileNotFoundError(TOKEN), "offline"),
            (dict(base, version=True), "invalid_reply"), (dict(base, requestId="stale"), "invalid_reply"),
            (dict(base, data={"nested": [TOKEN]}), "invalid_reply"),
            (dict(base, ok=False, error={"code": TOKEN}), "mxu_error"),
            (dict(base, ok=False, error={"code": "not_authorized"}), "not_authorized"),
        ]:
            with self.subTest(reply=reply), patch.dict(os.environ, PAIR), \
                    patch.object(mcp.sys, "platform", "win32"), \
                    patch.object(mcp, "_exchange", side_effect=[reply]) as exchange:
                result = run(request)[-1]["result"]
                self.assertTrue(result["isError"])
                self.assertNotIn(TOKEN, str(result))
                self.assertEqual(result["structuredContent"]["code"], expected)
                exchange.assert_called_once()


class ReferenceTests(unittest.TestCase):
    def call(self, name="search_maafgo_guide", **args):
        with patch.dict(os.environ, PAIR), patch.object(mcp, "_exchange") as exchange:
            result = run(READY + rpc("tools/call", 5, name=name, arguments=args))[-1]["result"]
            exchange.assert_not_called()
        self.assertNotIn(TOKEN, str(result))
        self.assertNotIn("planId", result["structuredContent"])
        return result["structuredContent"]

    def test_discover_public_tools_and_reject_bad_arguments_before_reading(self):
        tools = {t["name"]: t for t in run(rpc("tools/list", 1, **MODERN))[0]["result"]["tools"]}
        for name in ("search_maafgo_guide", "lookup_fgo"):
            self.assertTrue(tools[name]["annotations"]["readOnlyHint"])
            self.assertFalse(tools[name]["inputSchema"]["additionalProperties"])
        self.assertEqual(tools["lookup_fgo"]["inputSchema"]["required"], ["kind"])
        with patch.object(mcp, "_reader") as load:
            for args in ({"query": "x" * 129}, {"task": ""}, {"page": True}, {"page_size": 11},
                         {"page": -1}, {"path": "../config"}, {"instance_id": "tab"}):
                self.assertEqual(self.call(**args)["code"], "invalid_knowledge_query")
            for args in ({}, {"kind": "inventory"}, {"kind": "quest", "section": "skills", "query": "abc"},
                         {"kind": "servant", "section": "np"}, {"kind": "equip", "section": ["effects"]}):
                self.assertEqual(self.call("lookup_fgo", **args)["code"], "invalid_knowledge_query")
            load.assert_not_called()

    def test_guide_index_names_examples_and_sources_do_not_drift(self):
        tasks, _ = mcp._public_catalog()
        rows = mcp._reader("guide")._cards()
        self.assertGreaterEqual(len(rows), 15)
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        self.assertEqual(set(tasks), {task for row in rows for task in row["tasks"]})
        for row in rows:
            with self.subTest(guide=row["id"]):
                self.assertRegex(row["id"], r"^[a-z0-9-]+$")
                for field in ("summary", "title", "keywords", "steps", "sources"):
                    self.assertTrue(row[field])
                self.assertLessEqual(set(row["tasks"]), tasks.keys())
                for path in row["sources"]:
                    source = (SCRIPT.parents[1] / path).resolve()
                    self.assertTrue(source.is_relative_to(SCRIPT.parents[1]) and source.is_file(), path)
                if "example" in row:
                    args = {"instance_id": "offline", "tasks": row["example"]}
                    fields, code = mcp._arguments("preview", ("instance_id",), args)
                    self.assertIsNone(code)
                    result, code = mcp._offline("preview", fields, "")
                    self.assertIsNone(code)
                    self.assertFalse(result["canStart"])

    def test_search_by_keyword_task_alias_and_id(self):
        first = self.call(page_size=2)
        self.assertEqual(len(first["items"]), 2)
        self.assertNotIn("steps", first["items"][0])
        self.assertNotEqual(first["items"], self.call(page_size=2, page=2)["items"])
        self.assertEqual(self.call(query="mcp-format")["items"][0]["example"][1]["name"], "截图")
        self.assertEqual(self.call(query="无此主题xyz987")["total"], 0)
        for query, expected in (("90++", "event"), ("梦火要多少 QP", "bond-flame"),
                                ("Chaldea", "chaldea"), ("蓝苹果", "daily"), ("羁绊", "bond-optimize")):
            with self.subTest(query=query):
                self.assertEqual(self.call(query=query)["items"][0]["id"], expected)
        ids = {row["id"] for row in self.call(query="今天的 90++，多带加成礼装，顺便最大化羁绊")["items"]}
        self.assertTrue({"event", "support-ce", "bond-optimize"} <= ids)
        rows = self.call(task="芥学姐连续代打", page_size=10)["items"]
        self.assertTrue(any("助战、编队或战斗界面" in row["summary"] for row in rows))
        self.assertTrue(all("芥雏子学姐连续代打" in row["tasks"] for row in rows))
        self.assertNotIn("127.0.0.1", str(rows))
        self.assertNotIn(".cmd", str(rows))

    def test_offline_catalog_links_to_guides_even_without_a_task_description(self):
        result, code = mcp._offline("inspect", {"catalog": {"pageSize": 50}}, "")
        self.assertIsNone(code)
        rows = {row["name"]: row for row in result["items"]}
        self.assertIn("login", rows["登录"]["guideIds"])
        for guide_id in rows["芥雏子学姐连续代打"]["guideIds"]:
            result = self.call(query=guide_id)
            self.assertEqual(result["total"], 1)
            self.assertIn("芥雏子学姐连续代打", result["items"][0]["tasks"])

    def test_mxu_description_does_not_extend_live_task_list_or_override_options(self):
        def answer(pid, payload, cancelled):
            request = json.loads(payload)
            data = {"task": "芥雏子学姐连续代打", "items": [{"key": "满羁绊自动喂梦火", "default": False}]}
            return {"version": 1, "requestId": request["requestId"], "ok": True, "data": data}

        with patch.dict(os.environ, PAIR), patch.object(mcp.sys, "platform", "win32"), \
                patch.object(mcp, "_exchange", side_effect=answer):
            args = {"instance_id": "tab", "task": "芥学姐连续代打"}
            data = run(READY + rpc("tools/call", 1, name="inspect_mxu_task", arguments=args))[-1]["result"]
            data = data["structuredContent"]
            self.assertIn("助战、编队或战斗界面", data["description"])
            self.assertIn("bond-flame", data["guideIds"])
            self.assertEqual(len(data["items"]), 1)
            self.assertFalse(data["items"][0]["default"])
            self.assertIn("梦火和 QP", data["items"][0]["description"])
            self.assertNotIn("http", str(data))

    def test_public_reference_never_echoes_errors_or_pairing_secrets(self):
        with patch.object(mcp, "_reader", side_effect=FileNotFoundError("PRIVATE/" + TOKEN)):
            self.assertEqual(self.call(query="截图")["code"], "knowledge_unavailable")
        with patch.object(mcp, "_reader") as load:
            load.return_value.search.return_value = {"items": [TOKEN]}
            self.assertEqual(self.call()["code"], "knowledge_unavailable")
            load.return_value.search.return_value = {"items": ["长" * 25000]}
            self.assertEqual(self.call()["code"], "knowledge_too_large")


class OfflineTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="MCP 离线 "))).resolve()
        self.enterContext(patch.object(mcp, "EXE", root / "MaaFgo.exe"))
        self.enterContext(patch.dict(os.environ, MAAFGO_MCP_TOKEN="", MAAFGO_MCP_PID=""))
        self.pi = root / "interface.json"
        self.pi.write_text(json.dumps({"name": "MaaFgo", "import": ["tasks/example.json"]}), "utf-8")
        (root / "tasks").mkdir()
        (root / "tasks/example.json").write_text(json.dumps({
            "task": [{"name": "代打", "option": ["吃苹果", "密码", "存档"], "entry": "PRIVATE"},
                     {"name": "截图"}, {"name": "__MXU_POWER__"}],
            "option": {
                "吃苹果": {"cases": [{"name": "gold", "label": "金苹果", "option": ["场次"]},
                                   {"name": "none", "label": "不食用"}]},
                "场次": {"type": "input", "inputs": [{"pipeline_type": "int", "default": "PRIVATE"}]},
                "密码": {"type": "input", "inputs": [{"pipeline_type": "int", "password": True,
                                                     "default": "PRIVATE"}]},
                "存档": {"type": "scan_select", "cases": [{"name": "PRIVATE"}]},
            },
        }), "utf-8")

    def call(self, name="inspect_mxu_task", **args):
        params = {"instance_id": "offline", **args}
        result = run(READY + rpc("tools/call", 1, name=name, arguments=params))[-1]["result"]
        self.assertNotIn("PRIVATE", str(result))
        self.assertNotIn(TOKEN, str(result))
        return result["structuredContent"]

    def test_explicit_offline_catalog_and_unexecutable_draft(self):
        with patch.object(mcp, "_exchange") as exchange:
            self.assertEqual(self.call(instance_id="real")["code"], "unpaired")
            listing = self.call(page_size=1, page=2)
            self.assertEqual(listing["total"], 2)
            self.assertEqual(listing["items"][0]["name"], "截图")
            self.assertEqual(self.call(task="代打", option="吃苹果", query="金")["items"][0]["name"], "gold")
            self.assertEqual(self.call(task="代打", option="存档")["items"], [])
            self.assertEqual(self.call(task="代打")["total"], 4)
            tasks = [{"name": "代打", "options": {"吃苹果": "gold", "场次": 10}}, {"name": "截图"}]
            preview = self.call("preview_run", tasks=tasks)
            self.assertEqual(preview["draft"], tasks)
            self.assertEqual(preview["mode"], "offline")
            self.assertFalse(preview["connected"] or preview["canStart"])
            self.assertFalse({"planId", "runId", "instanceId"} & preview.keys())
            self.assertIn("复制 MXU 导入文本", preview["guide"])
            self.assertEqual(self.call("preview_run")["code"], "offline_tasks_required")
            self.assertEqual(self.call("start_run")["code"], "invalid_arguments")
            exchange.assert_not_called()

    def test_private_or_unrecognized_options_and_non_public_imports_are_rejected(self):
        for key, value, code in [("密码", 123, "offline_local_only"), ("存档", "PRIVATE", "offline_local_only"),
                                 ("吃苹果", "PRIVATE", "invalid_value"), ("不存在", 1, "unknown_option")]:
            value = self.call("preview_run", tasks=[{"name": "代打", "options": {key: value}}])
            self.assertEqual(value["code"], code)
        self.assertEqual(self.call(task="__MXU_POWER__")["code"], "unknown_task")
        (self.pi.parent / "config.json").write_text('{"task":[{"name":"PRIVATE"}]}', "utf-8")
        for file in ("config.json", "tasks/../config.json", "../other.json", "tasks/..\\config.json"):
            self.pi.write_text(json.dumps({"name": "MaaFgo", "import": [file]}), "utf-8")
            self.assertEqual(self.call()["code"], "invalid_catalog")

    def test_only_an_absent_pipe_allows_explicit_fallback_with_credentials(self):
        with patch.dict(os.environ, PAIR), patch.object(mcp.sys, "platform", "win32"):
            with patch.object(mcp, "_exchange", side_effect=FileNotFoundError):
                self.assertEqual(self.call()["mode"], "offline")
                self.assertEqual(self.call(instance_id="tab")["code"], "offline")
            with patch.object(mcp, "_public_catalog") as read:
                for reason in ("not_authorized", "not_found", "offline", "online"):
                    def answer(pid, payload, cancelled):
                        request = json.loads(payload)
                        self.assertEqual(request["command"], "context")
                        self.assertNotIn("tasks", request)
                        return {"version": 1, "requestId": request["requestId"], "ok": reason == "online",
                                "data": {"instances": ["PRIVATE"]}, "error": {"code": reason}}

                    with patch.object(mcp, "_exchange", side_effect=answer):
                        self.assertEqual(self.call("preview_run", tasks=[{"name": "截图"}])["code"], reason)
                with patch.dict(os.environ, MAAFGO_MCP_TOKEN="bad"):
                    self.assertEqual(self.call()["code"], "unpaired")
                with patch.object(mcp, "_exchange", side_effect=PermissionError):
                    self.assertEqual(self.call()["code"], "wrong_process")
                read.assert_not_called()


@unittest.skipUnless(sys.platform == "win32", "Windows named pipes")
class PipeTests(unittest.TestCase):
    def setUp(self):
        # Single random pipe owned by this test process, with no MXU discovery.
        name = rf"\\.\pipe\maafgo-test-{uuid.uuid4()}"
        self.pipe = win.CreateNamedPipe(
            name, win.PIPE_ACCESS_DUPLEX | win.FILE_FLAG_OVERLAPPED | win.FILE_FLAG_FIRST_PIPE_INSTANCE,
            8, 1, 65536, 16384, 1000, 0,
        )
        self.addCleanup(win.CloseHandle, self.pipe)
        create = win.CreateFile
        self.enterContext(patch.object(win, "CreateFile", side_effect=lambda _, *a: create(name, *a)))
        self.enterContext(patch.object(mcp, "EXE", Path(sys.executable)))
        self.enterContext(patch.dict(os.environ, PAIR))
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.deadline = time.monotonic() + 4
        self.cancelled = mcp.Event()

    def start(self, command="context", fields=None):
        connect = win.ConnectNamedPipe(self.pipe, overlapped=True)
        self.result = self.pool.submit(mcp._call, command, fields or {}, self.cancelled)
        self.finish((connect, win.ERROR_IO_PENDING))

    def finish(self, io):
        return mcp._finish(io, self.deadline, self.cancelled)

    def test_fragmented_unicode_response(self):
        self.start()
        read = win.ReadFile(self.pipe, 16384, overlapped=True)
        self.finish(read)
        request = json.loads(read[0].getbuffer().decode())
        self.assertEqual(request["token"], TOKEN)
        data = {"name": "日常" * 2500}
        response = {"version": 1, "ok": True, "requestId": request["requestId"], "data": data}
        payload = (mcp._json(response) + "\n").encode()
        for part in (payload[:50], payload[50:]):
            self.finish(win.WriteFile(self.pipe, part, overlapped=True))
        self.assertEqual(self.result.result(timeout=3), (data, None))

    def test_different_process_rejected_before_write(self):
        with patch.dict(os.environ, MAAFGO_MCP_PID=str(os.getpid() + 1)), patch.object(win, "WriteFile") as send:
            self.start()
            self.assertEqual(self.result.result(timeout=3), (None, "wrong_process"))
            send.assert_not_called()

    def test_multi_task_draft_larger_than_pipe_buffer_roundtrips(self):
        tasks = [{"name": "任务", "options": {"输入": "中\n文" * 4500}}, {"name": "截图"}]
        self.start("preview", {"instanceId": "tab", "tasks": tasks})
        raw = bytearray()
        while not raw.endswith(b"\n"):
            read = win.ReadFile(self.pipe, 4096, overlapped=True)
            self.assertGreater(self.finish(read), 0)
            raw.extend(read[0].getbuffer())
        self.assertGreater(len(raw), 16384)
        request = json.loads(raw)
        self.assertEqual(request["command"], "preview")
        self.assertEqual(request["tasks"], tasks)
        data = {"planId": "p", "temporary": True}
        response = {"version": 1, "ok": True, "requestId": request["requestId"], "data": data}
        self.finish(win.WriteFile(self.pipe, (mcp._json(response) + "\n").encode(), overlapped=True))
        self.assertEqual(self.result.result(timeout=3), (data, None))

    def test_different_executable_rejected_before_write(self):
        with patch.object(mcp, "EXE", SCRIPT), patch.object(win, "WriteFile") as send:
            self.start()
            self.assertEqual(self.result.result(timeout=3), (None, "wrong_process"))
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
