"""DeepSeek-compatible streamed replies, without network access or saved user settings."""
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import Mock, patch

from agent.battle_editor.ai_team import chat
from agent.battle_editor.ai_team.openai_compat import OpenAICompatProvider
from test_ai_team_chat import CATALOG


def chunk(delta, finish=None, **extra):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}


def frames(*parts, done=True):
    data = b": keep-alive\r\n\r\n"
    for part in parts:
        data += b"data: " + json.dumps(part, ensure_ascii=False).encode() + b"\r\n\r\n"
    return data + (b"data: [DONE]\r\n\r\n" if done else b"")


def response(data, mime="text/event-stream"):
    stream = BytesIO(data)
    stream.headers = Message()
    stream.headers["Content-Type"] = mime + "; charset=utf-8"
    return stream


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.key = secrets.token_urlsafe()
        self.post = Mock()
        provider = OpenAICompatProvider("https://example.invalid", "fixture", self.key, thinking=True,
                                        timeout_s=60, urlopen=self.post)
        self.enterContext(patch.object(chat, "load_settings", return_value=Mock(
            model="fixture", thinking="low", problem=None, provider=Mock(return_value=provider))))

    def events(self, *streams, connected=lambda: True):
        self.post.side_effect = streams
        return chat.chat_events(self.root, None, "前辈的提问", connected=connected,
                                catalog=lambda: CATALOG, stream=True)

    def saved(self):
        file, = (self.root / "config/BattleEditor/ai-team/conversations").glob("*.json")
        return json.loads(file.read_bytes())["turns"][0]

    def test_first_text_before_eof_and_only_one_complete_reply_in_history(self):
        data = frames(chunk({"reasoning_content": "仅模型可见"}), chunk({"content": "前辈"}),
                      chunk({"content": "，你好♪"}), chunk({}, "stop", usage={"total_tokens": 27}))
        source = response(data)
        events = self.events(source)
        self.assertEqual(next(events)[0], "conversation")
        self.assertEqual(next(events), ("delta", {"text": "前辈"}))
        self.assertLess(source.tell(), len(data))
        self.assertNotIn("delta", str(self.saved()["events"]))
        rest = list(events)
        self.assertEqual([name for name, _ in rest], ["delta", "sent", "reply", "done"])
        self.assertEqual(dict(rest)["reply"]["text"], "前辈，你好♪")
        self.assertNotIn("仅模型可见", str(rest))
        body = json.loads(self.post.call_args.args[0].data)
        self.assertIs(body["stream"], True)
        self.assertTrue(body["stream_options"]["include_usage"])
        saved = self.saved()
        self.assertEqual(saved["calls"][0]["usage"], {"total_tokens": 27})
        self.assertEqual([row["event"] for row in saved["events"]], ["sent", "reply"])
        self.assertTrue(source.closed)

    def test_fragmented_tools_wait_for_completion_and_preserve_reasoning(self):
        def part(index, arguments, **fields):
            return {"index": index, "function": {"arguments": arguments, **fields.pop("function", {})}, **fields}

        starts = [part(i, '{"id":', id=f"tool-{i}", type="function", function={"name": "get_servant"})
                  for i in range(2)]
        first = response(frames(
            chunk({"reasoning_content": "查询"}), chunk({"reasoning_content": "资料"}),
            chunk({"tool_calls": starts}),
            chunk({"tool_calls": [part(1, '2,"part":"skills"}'), part(0, '1,"part":"skills"}')]}),
            chunk({}, "tool_calls"), {"choices": [], "usage": {"total_tokens": 14}}))
        second = response(frames(chunk({"content": "查到了"}), chunk({}, "stop")))
        with patch.object(chat.WorkshopTools, "execute", return_value=({"ok": True}, None)) as execute:
            events = list(self.events(first, second))
        self.assertEqual([data["text"] for event, data in events if event == "delta"], ["查到了"])
        self.assertEqual([c.args[1]["id"] for c in execute.call_args_list], [1, 2])
        self.assertEqual(self.saved()["calls"][0]["usage"]["total_tokens"], 14)
        assistant = json.loads(self.post.call_args.args[0].data)["messages"][-3]
        self.assertEqual(assistant["reasoning_content"], "查询资料")
        self.assertEqual([tool["id"] for tool in assistant["tool_calls"]], ["tool-0", "tool-1"])

    def test_credential_echo_spanning_chunks_never_reaches_browser_or_history(self):
        prefix = self.key[:8]
        events = list(self.events(response(frames(chunk({"content": "回答" + prefix}),
                                                  chunk({"content": self.key[8:]}), chunk({}, "stop")))))
        self.assertEqual([part["text"] for name, part in events if name == "delta"], ["回答"])
        self.assertIn("invalid_response", dict(events)["error"]["message"])
        self.assertNotIn(prefix, str(events) + str(self.saved()))

    def test_incomplete_or_invalid_stream_never_executes_a_tool_or_saves_a_reply(self):
        tool = {"index": 0, "id": "tool", "type": "function",
                "function": {"name": "write_plan", "arguments": "{}"}}
        with patch.object(chat.WorkshopTools, "execute") as execute:
            for data in (frames(chunk({"tool_calls": [tool]}), chunk({}, "tool_calls"), done=False),
                         frames(chunk({"tool_calls": [tool]})), frames(chunk({"content": "片段"}, "length")),
                         frames(chunk({"refusal": "拒绝"})), b"data: bad-json\n\n"):
                with self.subTest(size=len(data)):
                    events = dict(self.events(response(data)))
                    self.assertIn("error", events)
                    self.assertNotIn("reply", events)
                    self.assertNotIn("plan", events)
        execute.assert_not_called()

    def test_disconnect_closes_stream_during_thinking(self):
        source = response(frames(chunk({"reasoning_content": "思考"}), chunk({"content": "后续"}, "stop")))
        events = list(self.events(source, connected=lambda: source.tell() == 0))
        self.assertEqual([name for name, _ in events], ["conversation"])
        self.assertTrue(source.closed)
        self.assertEqual(self.saved()["status"], "interrupted")

    def test_single_json_reply_from_compatible_service_needs_no_second_request(self):
        data = json.dumps({"choices": [{"message": {"content": "一次返回"}}]}).encode()
        result = dict(self.events(response(data, "application/json")))
        self.assertEqual(result["reply"]["text"], "一次返回")
        self.assertNotIn("delta", result)
        self.assertEqual(self.post.call_count, 1)
