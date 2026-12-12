"""OpenAI-compatible strict tool calls.

Protocol: https://api-docs.deepseek.com/guides/tool_calls/
"""
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import json
import time
import urllib.error
import urllib.request

# Same 1 MiB response budget as the existing client, including tool metadata.
_MAX_RESPONSE_BYTES = 1024 * 1024


class ProviderError(Exception):
    """Only a sanitized reason may reach the conversation history."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ChatResult:
    message: dict[str, object]
    elapsed_ms: float
    usage: dict[str, int]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the Authorization header at the configured endpoint.
        return None


# DeepSeek thinking mode: reasoning_effort selects low, high or max when thinking is enabled.
# https://api-docs.deepseek.com/zh-cn/guides/thinking_mode
REASONING_EFFORTS = ("low", "high", "max")


class OpenAICompatProvider:
    def __init__(self, base_url: str, model: str, api_key: str, *, thinking: bool,
                 timeout_s: float, urlopen=None,
                 reasoning_effort: str | None = None) -> None:
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._thinking = thinking
        self._reasoning_effort = reasoning_effort
        self._timeout_s = timeout_s
        self._urlopen = urlopen if urlopen is not None else urllib.request.build_opener(_NoRedirect).open

    def _payload(self, messages: list[dict], tools: list[dict]) -> dict:
        return {
            "model": self._model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            **self._thinking_fields(),
        }

    def chat(self, messages: list[dict], tools: list[dict]) -> ChatResult:
        started = time.monotonic()
        with self._request(self._payload(messages, tools)) as response:
            data = _read_json(response)
        return self._result(data, started)

    def stream_chat(self, messages: list[dict], tools: list[dict]) -> Generator[str, None, ChatResult]:
        """Only visible content is streamed. The caller gets one validated message at EOF."""
        payload = self._payload(messages, tools)
        payload.update(stream=True, stream_options={"include_usage": True})
        started = time.monotonic()
        with self._request(payload) as response:
            if response.headers.get_content_type() == "application/json":
                # Some compatible endpoints answer a streaming request with one JSON object.
                data = _read_json(response)
            else:
                data = yield from _read_stream(response, self._api_key)
        return self._result(data, started)

    def _result(self, data, started):
        message = _chat_message(data, self._api_key)
        return ChatResult(message, (time.monotonic() - started) * 1000, _usage(data))

    def _thinking_fields(self) -> dict:
        fields = {"thinking": {"type": "enabled" if self._thinking else "disabled"}}
        if self._thinking and self._reasoning_effort is not None:
            fields["reasoning_effort"] = self._reasoning_effort
        return fields

    @contextmanager
    def _request(self, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            request = urllib.request.Request(
                self._endpoint, method="POST", data=body,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {self._api_key}"},
            )
            with self._urlopen(request, timeout=self._timeout_s) as response:
                yield response
        except urllib.error.HTTPError as exc:
            exc.close()
            raise ProviderError(f"http_{exc.code}") from None
        except urllib.error.URLError as exc:
            reason = "timeout" if isinstance(exc.reason, TimeoutError) else "network_error"
            raise ProviderError(reason) from None
        except TimeoutError:
            raise ProviderError("timeout") from None
        except ValueError:
            # http.client.putheader can include a rejected Authorization value.
            raise ProviderError("invalid_request") from None
        except (OSError, http.client.HTTPException):
            raise ProviderError("network_error") from None


def _object(data: bytes) -> dict:
    try:
        result = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
        raise ProviderError("invalid_response") from None
    if not isinstance(result, dict):
        raise ProviderError("invalid_response")
    return result


def _read_json(response):
    data = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(data) > _MAX_RESPONSE_BYTES:
        raise ProviderError("response_too_large")
    return _object(data)


def _chunks(response):
    # The wire budget includes SSE metadata and keepalives. Do not wait for a full
    # response or read an unbounded line before enforcing it.
    remaining = _MAX_RESPONSE_BYTES
    lines = []
    while True:
        line = response.readline(remaining + 1)
        if not line:
            raise ProviderError("incomplete_stream")
        remaining -= len(line)
        if remaining < 0:
            raise ProviderError("response_too_large")
        line = line.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            lines.append(line[5:].lstrip(b" "))
        elif not line and lines:
            data = b"\n".join(lines)
            lines.clear()
            if data == b"[DONE]":
                return
            yield _object(data)


def _merge_tool(calls, part):
    if not isinstance(part, dict) or type(part.get("index")) is not int or part["index"] < 0:
        raise ProviderError("invalid_tool_call")
    call = calls.setdefault(part["index"], {"function": {}})
    for key in ("id", "type"):
        if key in part:
            call[key] = part[key]
    function = part.get("function", {})
    if not isinstance(function, dict):
        raise ProviderError("invalid_tool_call")
    for key in ("name", "arguments"):
        if key in function:
            if not isinstance(function[key], str):
                raise ProviderError("invalid_tool_call")
            call["function"][key] = call["function"].get(key, "") + function[key]


def _read_stream(response, key):
    """Reassemble one OpenAI/DeepSeek choice, including interleaved tool calls."""
    message, calls, usage = {}, {}, {}
    pending, finish = "", None
    for chunk in _chunks(response):
        usage.update(_usage(chunk))
        choices = chunk.get("choices")
        if choices == [] and chunk.get("usage") is not None:
            continue  # OpenAI may put the usage in its own last chunk.
        if (not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
                or finish is not None):
            raise ProviderError("invalid_response")
        choice = choices[0]
        finish = choice.get("finish_reason")
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            raise ProviderError("invalid_response")
        if delta.get("refusal") or finish == "content_filter":
            raise ProviderError("refused")
        if finish == "length":
            raise ProviderError("length")
        for field in ("reasoning_content", "content"):
            value = delta.get(field)
            if value is not None:
                if not isinstance(value, str):
                    raise ProviderError("invalid_response")
                message[field] = message.get(field, "") + value
        parts = delta.get("tool_calls")
        if parts is not None:
            if not isinstance(parts, list):
                raise ProviderError("invalid_tool_call")
            for part in parts:
                _merge_tool(calls, part)
        # Hold only a potential key prefix. A credential split across chunks must
        # never reach the browser, even before the final message check.
        if not calls and delta.get("content"):
            pending += delta["content"]
            if key in pending:
                raise ProviderError("invalid_response")
            keep = min(len(key) - 1, len(pending))
            while keep and not pending.endswith(key[:keep]):
                keep -= 1
            visible, pending = pending[:len(pending) - keep], pending[len(pending) - keep:]
            yield visible
        else:
            yield ""  # Let the caller check for a disconnect during reasoning or tool assembly.
    if finish != ("tool_calls" if calls else "stop"):
        raise ProviderError("incomplete_stream")
    if calls:
        if sorted(calls) != list(range(len(calls))):
            raise ProviderError("invalid_tool_call")
        message["tool_calls"] = [calls[i] for i in range(len(calls))]
    # Any withheld suffix is already included in the final validated reply.
    return {"choices": [{"finish_reason": finish, "message": message}], "usage": usage}


def _choice_message(data: dict) -> dict:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderError("invalid_response")
    choice = choices[0]
    finish = choice.get("finish_reason")
    if finish == "length":
        raise ProviderError("length")
    message = choice.get("message")
    if finish == "content_filter" or (isinstance(message, dict) and message.get("refusal")):
        raise ProviderError("refused")
    if not isinstance(message, dict):
        raise ProviderError("invalid_response")
    return message


def _usage(data: dict) -> dict[str, int]:
    usage = data.get("usage")
    return ({name: count for name, count in usage.items() if type(count) is int}
            if isinstance(usage, dict) else {})


def _decode_arguments(content: str):
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        return None  # The tool's parameter parser owns syntax errors.
    except RecursionError:
        raise ProviderError("invalid_response") from None


def _chat_message(data: dict, key: str) -> dict:
    message = _choice_message(data)
    content, reasoning = message.get("content"), message.get("reasoning_content")
    calls = message.get("tool_calls")
    if ((content is not None and not isinstance(content, str))
            or (reasoning is not None and not isinstance(reasoning, str))
            or (calls is not None and not isinstance(calls, list))):
        raise ProviderError("invalid_response")
    assistant = {"role": "assistant", "content": content}
    if reasoning is not None:
        assistant["reasoning_content"] = reasoning
    decoded = []
    if calls:
        seen = set()
        assistant["tool_calls"] = []
        for call in calls:
            if not isinstance(call, dict) or call.get("type") != "function":
                raise ProviderError("invalid_tool_call")
            identifier, function = call.get("id"), call.get("function")
            if (not isinstance(identifier, str) or not identifier or identifier in seen
                    or not isinstance(function, dict) or not isinstance(function.get("name"), str)
                    or not isinstance(function.get("arguments"), str)):
                raise ProviderError("invalid_tool_call")
            seen.add(identifier)
            arguments = function["arguments"]
            decoded.append(_decode_arguments(arguments))
            assistant["tool_calls"].append({"id": identifier, "type": "function",
                                            "function": {"name": function["name"], "arguments": arguments}})
    elif not content or not content.strip():
        raise ProviderError("empty_content")
    if _contains_key([assistant, decoded, _usage(data)], key):
        raise ProviderError("invalid_response")
    return assistant


def _contains_key(value, key: str) -> bool:
    pending = [value]
    while pending:
        current = pending.pop()
        if isinstance(current, str) and key in current:
            return True
        if isinstance(current, dict):
            pending.extend(current)
            pending.extend(current.values())
        elif isinstance(current, list):
            pending.extend(current)
    return False
