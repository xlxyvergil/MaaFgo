"""Authenticated editor routes for the AI team tab."""
from __future__ import annotations

from contextlib import closing
import json
import logging
from queue import Empty, Queue
import secrets
import re
import select
import socket
from urllib.parse import parse_qs

from ..storage import EditorError
from .chat import chat_events
from .plan import EMPTY_PLAN
from .quests import quest_by_key, search_quests
from .ranking import search_ranked
from .settings import load_settings
from .training import list_training, update_training


def _status(server):
    inventory = server.catalog()["inventory"]
    badges = {}
    for kind in ("servants", "equips"):
        scan = inventory[kind + "Status"]
        badges[kind] = {"available": scan["available"], "scanComplete": scan["scanComplete"],
                        "count": scan["recordCount"], "generatedAt": scan["generatedAt"]}
    return {"inventory": badges, "training": {"count": len(list_training(server.root))},
            "model": load_settings(server.root).status()}


def _connected(connection):
    if not select.select([connection], [], [], 0)[0]:
        return True
    try:
        return bool(connection.recv(1, socket.MSG_PEEK))
    except (ConnectionResetError, ConnectionAbortedError):
        return False


def _feedback(server, body):
    """Use the editor's normal save checks. Only diagnostics go into the tool history."""
    token = body.get("id")
    if not isinstance(token, str) or token not in server.team_checks:
        raise EditorError("ai_team_check", "该预览已结束或已完成检查。", 409)
    if not isinstance(body.get("data"), dict) or any(
        not isinstance(body.get(key), list) or not all(isinstance(item, str) for item in body[key])
        for key in ("failed", "warnings")
    ):
        raise EditorError("ai_team_check", "工坊预览检查参数无效。")
    report = server.validate(body["data"])
    result = {"failed": body["failed"], "errors": [], "warnings": body["warnings"]}
    for issue in report["issues"]:
        location = ""
        if "slot" in issue:
            location = f'编队第 {issue["slot"] + 1} 位：'
        elif "actionIndex" in issue:
            location = f'第 {issue["actionIndex"] + 1} 个动作：'
        messages = result["errors" if issue["severity"] == "error" else "warnings"]
        messages.append(location + issue["message"])
    pending = server.team_checks.pop(token, None)
    if pending is None:
        raise EditorError("ai_team_check", "该预览已结束或已完成检查。", 409)
    pending.put(result)
    return {"ok": True}


def _stream(handler, body):
    def write(event, payload):
        data = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        handler.wfile.write(f"event: {event}\ndata: {data}\n\n".encode("utf-8"))
        handler.wfile.flush()

    def check_preview(plan):
        # The browser owns the action compiler. Keep its dry run in this tool call
        # so the next model request can fix the draft before a final preview.
        server = handler.server
        token = secrets.token_hex(16)
        pending = server.team_checks[token] = Queue()
        try:
            write("check", {"id": token, "plan": plan})
            while not server._stopping.is_set() and _connected(handler.connection):
                try:
                    return pending.get(timeout=server.LIFECYCLE_POLL)
                except Empty:
                    continue  # Same disconnect and lifecycle checks as the editor host.
            return None
        finally:
            server.team_checks.pop(token, None)

    if body.keys() - {"conversationId", "message", "costLimit", "plan", "bondTeam", "thinking", "checkPreview", "stream", "resumePreview"} or not isinstance(body.get("message"), str) or not body["message"].strip():
        raise EditorError("ai_team_message", "请输入组队需求。")
    if type(body.get("resumePreview", True)) is not bool:
        raise EditorError("ai_team_message", "resumePreview 必须是布尔值。")
    events = chat_events(handler.server.root, body.get("conversationId"), body["message"],
                        connected=lambda: _connected(handler.connection), catalog=handler.server.catalog,
                        cost_limit=body.get("costLimit"), plan=body.get("plan", EMPTY_PLAN),
                        bond_team=body.get("bondTeam"), bond_planner=handler.server.optimize_bond,
                        team_import=handler.server.import_source,
                        thinking=body.get("thinking"), stream=body.get("stream") is True,
                        resume_preview=body.get("resumePreview", True),
                        check_preview=check_preview if body.get("checkPreview") is True else None)
    handler._headers(200, "text/event-stream; charset=utf-8", None)
    with closing(events):
        try:
            for event, data in events:
                write(event, data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            raise  # The host handles an aborted fetch; closing the generator saves its turn.
        except Exception as exc:
            # Headers have been sent; a second HTTP response would corrupt the stream.
            logging.getLogger(__name__).error("组队事件流中断 (%s)", type(exc).__name__)
            write("error", {"code": "ai_team_stream", "message": "组队请求处理失败，请查看本地编辑器记录。"})
            write("done", {})


def dispatch(handler, method, route, query, body):
    server = handler.server
    if method == "GET" and route == "status":
        data = _status(server)
    elif method == "GET" and route == "quests":
        try:
            values = parse_qs(query, keep_blank_values=True, max_num_fields=1)
        except ValueError:
            values = {}
        if set(values) != {"q"}:
            raise EditorError("ai_team_query", "请用一个 q 参数提供关卡名称。")
        data = {"quests": search_quests(values["q"][0], project_root=server.root)}
    elif method == "POST" and route == "search":
        key = body.get("questKey")
        if body.keys() - {"questKey", "constraints", "offset"} or not isinstance(key, str) or not key.strip():
            raise EditorError("ai_team_search", "请先选择一个关卡。")
        quest = quest_by_key(key, project_root=server.root)
        if quest is None:
            raise EditorError("ai_team_quest", "找不到这个关卡，请重新选择。", 404)
        data = search_ranked(quest, server.catalog(), list_training(server.root),
                             body.get("constraints"), offset=body.get("offset", 0))
    elif method == "GET" and route == "training":
        data = {"entries": list_training(server.root)}
    elif method == "PUT" and route.startswith("training/"):
        value = route.removeprefix("training/")
        try:
            if not re.fullmatch(r"[1-9][0-9]*", value):
                raise ValueError
            servant_id = int(value)
        except ValueError:
            raise EditorError("ai_team_servant", "请选择有效的从者。") from None
        data = update_training(server.root, servant_id, body)
    elif method == "POST" and route == "check":
        data = _feedback(server, body)
    elif method == "POST" and route == "chat":
        _stream(handler, body)
        return
    else:
        raise EditorError("not_found", "没有找到这个组队接口。", 404)
    handler._json(200, data)
