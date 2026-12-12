"""Read one installation's saved MXU options. Passwords stay out of task parameters."""
from base64 import b64decode
from dataclasses import dataclass, field
from functools import cached_property
import json
from pathlib import Path
import re


KEY_HINT = "请在 MXU 设置 → AI 组队 填写 API 密钥"
PASSWORD_OPTION = "大模型-API 密钥"
DEFAULT_MODEL = "deepseek-flash"


@dataclass(frozen=True)
class MxuOptions:
    project: str
    values: dict = field(repr=False)
    assets: Path

    @classmethod
    def read(cls, root: Path) -> "MxuOptions":
        root = root.resolve()
        assets = root if (root / "interface.json").is_file() else root / "assets"
        try:
            project = json.loads((assets / "interface.json").read_text("utf-8-sig"))["name"]
            if not isinstance(project, str) or not project:
                raise ValueError
            # Match make_config_filename in MXU's app_config.rs, including project renames.
            filename = "mxu-" + re.sub(r"[/\\.:]", "_", project) + ".json"
            path = (root / "config" / filename).resolve()
            if not path.is_relative_to(root):
                raise ValueError
            try:
                document = json.loads(path.read_text("utf-8-sig"))
            except FileNotFoundError:
                document = {}
            values = document.get("globalOptionValues", {})
            if not isinstance(values, dict):
                raise ValueError
        except (OSError, KeyError, AttributeError, ValueError, TypeError):
            raise ValueError(KEY_HINT) from None
        return cls(project, values, assets)

    @cached_property
    def definitions(self) -> dict:
        return json.loads((self.assets / "options/AI组队.json").read_text("utf-8-sig"))["option"]

    def provider_config(self) -> dict:
        """Public connection fields shared by the workshop and evaluation tools."""
        def text(option_name):
            definition, = self.definitions[option_name]["inputs"]
            item = self.values.get(option_name, {"type": "input", "values": {}})
            if item["type"] != "input":
                raise ValueError(option_name)
            value = item["values"].get(definition["name"], definition["default"])
            if not isinstance(value, str):
                raise ValueError(option_name)
            return value.strip()

        try:
            return {"provider": "openai_compat", "base_url": text("大模型-接口地址"),
                    "model": text("大模型-模型") or DEFAULT_MODEL}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise ValueError("无法读取本项目的 MXU 的 AI 组队设置，请检查设置并重新保存。") from None

    @cached_property
    def api_key(self) -> str:
        # MXU v2.13.2 / v2.13.6: src/utils/passwordOptionValues.ts and secretCrypto.ts.
        material = f"MXU-INPUT-{self.project}-{PASSWORD_OPTION}-api_key".encode("utf-8")
        try:
            option = self.values[PASSWORD_OPTION]
            if option["type"] != "input":
                raise ValueError
            encoded = b64decode(option["encryptedValues"]["api_key"], validate=True)
            key = bytes(byte ^ material[i % len(material)] for i, byte in enumerate(encoded))
            value = key.decode("utf-8").strip()
        except (KeyError, TypeError, ValueError):
            raise ValueError(KEY_HINT) from None
        if not value:
            raise ValueError(KEY_HINT)
        return value
