import json
import secrets
from pathlib import Path
import shutil
import tempfile
import unittest
from mxu_test_support import password_option

from agent.battle_editor.ai_team.settings import load_settings, thinking_level
from agent.battle_editor.storage import EditorError


ASSETS = Path(__file__).resolve().parents[1] / "assets"
OPTIONS = Path("options/AI组队.json")


def input_value(name, value):
    return {"type": "input", "values": {name: value}}


class TeamSettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "options").mkdir()
        shutil.copyfile(ASSETS / OPTIONS, self.root / OPTIONS)
        (self.root / "interface.json").write_text('{"name":"Maa.Fgo"}', "utf-8")
        (self.root / "config").mkdir()
        self.config = self.root / "config/mxu-Maa_Fgo.json"
        self.key = secrets.token_urlsafe()

    def save(self, values):
        self.config.write_text(json.dumps({"globalOptionValues": values}), "utf-8")

    def test_missing_key_leaves_manual_search_available(self):
        settings = load_settings(self.root)
        self.assertEqual(settings.model, "deepseek-flash")
        self.assertEqual(settings.thinking, "low")
        self.assertFalse(settings.status()["configured"])
        self.assertEqual(settings.status()["problem"], "请在 MXU 设置 → AI 组队 填写 API 密钥")
        with self.assertRaises(EditorError):
            settings.provider()

    def test_shared_model_reload_and_planner_budgets(self):
        values = {"大模型-模型": input_value("model", "round-choice"),
                  "大模型-API 密钥": password_option("Maa.Fgo", self.key)}
        self.save(values)
        settings = load_settings(self.root)
        self.assertEqual(settings.status(), {"configured": True, "model": "round-choice",
                                             "thinking": "low", "problem": None})
        provider = settings.provider()
        self.assertEqual((provider._timeout_s, provider._model, provider._reasoning_effort), (60, "round-choice", "low"))
        values.update({"大模型-模型": input_value("model", "changed-choice"),
                       "大模型-组队思考强度": {"type": "select", "caseName": "max"}})
        self.save(values)
        settings = load_settings(self.root)
        provider = settings.provider()
        self.assertEqual((settings.model, provider._timeout_s, provider._thinking, provider._reasoning_effort),
                         ("changed-choice", 60, True, "max"))
        self.assertEqual(provider._thinking_fields(), {"thinking": {"type": "enabled"}, "reasoning_effort": "max"})
        override = settings.provider("disabled")
        self.assertEqual(override._thinking_fields(), {"thinking": {"type": "disabled"}})
        self.assertNotIn(self.key, repr(settings) + json.dumps(settings.status()))
        self.assertEqual(provider._endpoint, "https://api.deepseek.com/beta/chat/completions")

    def test_saved_empty_model_follows_even_after_custom_setting(self):
        self.save({"大模型-模型": input_value("model", "")})
        self.assertEqual(load_settings(self.root).model, "deepseek-flash")
        # The source checkout keeps the same option definitions under assets/.
        source = self.root / "source-checkout"
        assets = source / "assets"
        (assets / "options").mkdir(parents=True)
        shutil.copyfile(self.root / "interface.json", assets / "interface.json")
        opts = json.loads((self.root / OPTIONS).read_text("utf-8"))
        opts["option"]["大模型-模型"]["inputs"][0]["default"] = "installation-choice"
        (assets / OPTIONS).write_text(json.dumps(opts), "utf-8")
        self.assertEqual(load_settings(source).model, "installation-choice")

    def test_bad_setting_is_actionable_and_private(self):
        for value in ({"大模型-组队思考": {"type": "switch", "value": "false"}},
                      {"大模型-组队思考强度": {"type": "select", "caseName": "medium"}},
                      {"大模型-接口地址": input_value("base_url", "http://example.invalid")}):
            self.save({"大模型-API 密钥": password_option("Maa.Fgo", self.key), **value})
            status = load_settings(self.root).status()
            self.assertFalse(status["configured"])
            self.assertTrue(status["problem"])
            self.assertNotIn(self.key, json.dumps(status))

    def test_legacy_switch_maps_on_to_high_and_off_to_disabled(self):
        for value, level in ((True, "high"), (False, "disabled")):
            with self.subTest(value=value):
                self.save({"大模型-组队思考": {"type": "switch", "value": value}})
                self.assertEqual(load_settings(self.root).thinking, level)
        self.save({"大模型-组队思考": {"type": "switch", "value": True},
                   "大模型-组队思考强度": {"type": "select", "caseName": "low"}})
        self.assertEqual(load_settings(self.root).thinking, "low")

    def test_request_level_is_checked_against_the_four_levels(self):
        self.assertEqual([thinking_level(level) for level in ("disabled", "low", "high", "max")],
                         ["disabled", "low", "high", "max"])
        for level in ("medium", True, None, "HIGH"):
            with self.subTest(level=level), self.assertRaises(EditorError):
                thinking_level(level)

    def test_password_only_uses_encrypted_field_and_hides_decode_errors(self):
        for option in (input_value("api_key", self.key),
                       {"type": "input", "encryptedValues": {"api_key": "~~~"}},
                       {"type": "input", "encryptedValues": {"api_key": ""}}):
            with self.subTest(kind=list(option)):
                self.save({"大模型-API 密钥": option})
                status = load_settings(self.root).status()
                self.assertFalse(status["configured"])
                self.assertEqual(status["problem"], "请在 MXU 设置 → AI 组队 填写 API 密钥")

    def test_encrypted_unicode_value_matches_on_the_wire_and_stays_private(self):
        from agent.battle_editor.ai_team.mxu_secret import MxuOptions
        marker = "试" + self.key
        self.save({"大模型-API 密钥": password_option("Maa.Fgo", marker)})
        options = MxuOptions.read(self.root)
        self.assertTrue(options.api_key == marker)
        self.assertNotIn(marker, repr(options))
        self.assertNotIn(marker, self.config.read_text("utf-8"))


class TeamInterfaceTests(unittest.TestCase):
    def test_workshop_is_independent_of_battle_tasks_and_mobile(self):
        from tools.prepare_android import adapt_interface, load_interface
        desktop = load_interface(ASSETS)
        group, = [s for s in desktop["setting"] if s["name"] == "AI 组队"]
        opts = json.loads((ASSETS / OPTIONS).read_bytes())["option"]
        self.assertEqual(set(group["option"]), set(opts))
        self.assertLessEqual(set(opts), set(desktop["global_option"]))
        self.assertNotIn("原生自动战斗大模型", desktop["option"])
        self.assertTrue(opts["大模型-API 密钥"]["inputs"][0]["password"])
        self.assertNotIn("pipeline_override", json.dumps(opts))
        self.assertEqual(opts["大模型-模型"]["inputs"][0]["model_source"],
                         {"type": "openai_models", "base_url": "大模型-接口地址", "api_key": "大模型-API 密钥"})
        mobile = adapt_interface(desktop, ASSETS)
        self.assertNotIn("AI 组队", [s["name"] for s in mobile.get("setting", [])])
        self.assertTrue(set(opts).isdisjoint(mobile.get("global_option", [])))
        self.assertTrue(set(opts).isdisjoint(mobile["option"]))

    def test_chat_uses_only_the_password_header_and_rejects_echoes(self):
        from io import BytesIO
        from unittest.mock import Mock
        from agent.battle_editor.ai_team.openai_compat import OpenAICompatProvider, ProviderError
        key = secrets.token_urlsafe()
        send = Mock()
        provider = OpenAICompatProvider("https://example.invalid", "model", key, thinking=False,
                                        timeout_s=22, urlopen=send)

        def response(message):
            return BytesIO(json.dumps({"choices": [{"message": message}]}).encode())

        send.return_value = response({"content": "收到"})
        self.assertEqual(provider.chat([], []).message["content"], "收到")
        request = send.call_args.args[0]
        self.assertTrue(request.get_header("Authorization") == "Bearer " + key)
        self.assertFalse(key.encode() in request.data)
        encoded = "".join(f"\\u{ord(letter):04x}" for letter in key)
        for message in ({"content": key}, {"content": "收到", "reasoning_content": key},
                        {"tool_calls": [{"id": "q", "type": "function", "function": {
                            "name": "search", "arguments": '{"query":"' + encoded + '"}'}}]}):
            send.return_value = response(message)
            with self.assertRaises(ProviderError) as error:
                provider.chat([], [])
            self.assertEqual(error.exception.reason, "invalid_response")
            self.assertNotIn(key, str(error.exception))
