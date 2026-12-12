"""Resolve the current installation's MXU team settings for each editor request."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..storage import EditorError

from .mxu_secret import DEFAULT_MODEL, MxuOptions
from .openai_compat import REASONING_EFFORTS, OpenAICompatProvider


THINKING_LEVELS = ("disabled", *REASONING_EFFORTS)
THINKING_OPTION = "大模型-组队思考强度"
# Configurations saved before the level select hold this on/off switch.
_LEGACY_SWITCH = "大模型-组队思考"


def thinking_level(value):
    if value not in THINKING_LEVELS:
        raise EditorError("ai_team_thinking", "思考强度只能是关闭、低、高或最高。")
    return value


@dataclass(frozen=True)
class TeamSettings:
    root: Path
    model: str = DEFAULT_MODEL
    thinking: str = "low"
    base_url: str = field(default="", repr=False)
    mxu: MxuOptions | None = field(default=None, repr=False)
    problem: str | None = None

    def provider(self, thinking=None):
        if self.problem:
            raise EditorError("ai_team_model", self.problem, 422)
        level = self.thinking if thinking is None else thinking
        enabled = level != "disabled"
        try:
            url = urlsplit(self.base_url)
        except ValueError:
            raise EditorError("ai_team_model", "请在 MXU 设置 → AI 组队检查接口地址。", 422) from None
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise EditorError("ai_team_model", "请填写不含账号、查询参数和片段的 HTTPS 接口地址。", 422)
        if url.hostname == "api.deepseek.com" and url.path.rstrip("/") != "/beta":
            raise EditorError("ai_team_model", "DeepSeek 工具调用需要 https://api.deepseek.com/beta。", 422)
        # The measured planner calls peaked at 21.825 s without thinking and 59.658 s with it.
        return OpenAICompatProvider(self.base_url, self.model, self.mxu.api_key, thinking=enabled,
                                    timeout_s=60 if enabled else 22, reasoning_effort=level if enabled else None)

    def status(self) -> dict:
        problem = self.problem
        if not problem:
            try:
                self.provider()  # Checks the same transport as chat, without a request.
            except EditorError as exc:
                problem = exc.message
        return {"configured": problem is None, "model": self.model, "thinking": self.thinking, "problem": problem}


def load_settings(root: Path) -> TeamSettings:
    root = Path(root)
    try:
        mxu = MxuOptions.read(root)
    except ValueError as exc:
        return TeamSettings(root, problem=str(exc))
    try:
        connection = mxu.provider_config()
        thinking = _saved_level(mxu)
        model, base_url = connection["model"], connection["base_url"]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return TeamSettings(root, problem="无法读取本项目的 MXU 的 AI 组队设置，请检查设置并重新保存。")

    try:
        mxu.api_key
    except ValueError as exc:
        return TeamSettings(root, model, thinking, problem=str(exc))
    return TeamSettings(root, model, thinking, base_url, mxu)


def _saved_level(mxu):
    saved = mxu.values.get(THINKING_OPTION)
    if saved is None and isinstance(legacy := mxu.values.get(_LEGACY_SWITCH), dict):
        if legacy.get("type") != "switch" or type(legacy.get("value")) is not bool:
            raise ValueError(_LEGACY_SWITCH)
        return "high" if legacy["value"] else "disabled"
    if saved is None:
        return mxu.definitions[THINKING_OPTION]["default_case"]
    if not isinstance(saved, dict) or saved.get("type") != "select" or saved.get("caseName") not in THINKING_LEVELS:
        raise ValueError(THINKING_OPTION)
    return saved["caseName"]
