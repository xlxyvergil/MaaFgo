"""Compile workshop requests against this installation's Project Interface.

Only local code builds MXU's tab-sharing/v1 wire format (src/utils/tabExportImport.ts).
Do not read saved tabs, controller settings, credentials or pre-actions.
"""
from __future__ import annotations

import base64
from itertools import chain
import json
import re
from urllib.parse import quote
import zlib

from ..storage import EditorError, within


IMPORT_GUIDE = "复制清单后，在 MXU 客户端新建空白标签页，选择「从剪贴板导入配置」。导入会替换该页任务，核对后再手动启动。"
_LEVEL_TASK = "强化从者"
_ALL_SERVANTS = "强化从者-全从者列表"
_LEVEL_OPTIONS = ("强化从者-经验加成", "强化从者-整理礼物盒循环")
# The PI default for 吃苹果 is gold. Do not opt a player into AP refills by omission.
_DEFAULTS = {"吃苹果": "none", "消耗完后吃其他苹果": "No"}
_NOTES = {
    _LEVEL_TASK: "会消耗狗粮、QP 和所需的突破素材，请确认目标等级。",
    "技能升级": "可导入，须在技能强化页手动选人，不能按名字切换从者。默认升满全部技能，也可分别指定等级。",
    "被动升级": "可导入，须在追加技能强化页手动选人，不能按名字切换从者。默认升满全部追加技能，指定等级可能解锁技能。",
    "每日1石": "会依次抽取所有每日 1 石卡池，消耗付费圣晶石。",
    "自动抽护符": "会在当前卡池消耗呼符，请确认卡池和抽取次数。",
    "搓丸子": "会消耗礼装和 QP，请确认素材范围。",
    "种树": "会消耗行动力和青铜树苗。",
}
_SUMMON_TITLES = {"每日1石": "圣晶石消耗提醒", "自动抽护符": "呼符消耗提醒"}


def _task_warning(name, values):
    """Use only active options encoded for MXU, including their resolved defaults."""
    if any(values.get(key, {}).get("c") == "colorful" for key in ("吃苹果", "apple_type")):
        return {"title": "圣晶石消耗提醒", "message": "已选择「彩苹果」。体力不足时会消耗圣晶石恢复体力。"}
    if name in _SUMMON_TITLES:
        return {"title": _SUMMON_TITLES[name], "message": _NOTES[name]}
    if name == "整理礼物盒":
        stars = [s for s in ("三星", "四星", "五星") if values.get(f"整理礼物盒-贩卖{s}", {}).get("v")]
    elif name == "搓丸子":
        if any(values.get(key, {}).get("c") == "on" for key in ("搓丸子-卖从者", "搓丸子-卖纹章")):
            return {"title": "贩卖提醒", "message": "友情从者和纹章贩卖尚未开放，任务会在操作前停止。"}
        stars = [s for s in ("四星", "五星") if values.get(f"搓丸子-卖{s}", {}).get("c") == "on"]
    else:
        return None
    if stars:
        return {"title": "贩卖提醒", "message": f"将贩卖{'、'.join(stars)}狗粮，请核对所选星级。"}
    return None


def _invalid(reason):
    return EditorError("ai_team_mxu_tasks", reason)


def _settings(options):
    values = {item["key"]: item["value"] for item in options}
    if len(values) != len(options):
        raise _invalid("同一任务的每个选项只能填写一次。")
    return values


def _share(project, title, tasks):
    raw = json.dumps({"t": tasks}, ensure_ascii=False, separators=(",", ":")).encode()
    packed = zlib.compress(raw, wbits=-15)
    code = base64.urlsafe_b64encode(packed).rstrip(b"=").decode("ascii")
    return f"[MXU] {project} · {title}\n{project}://tab-sharing/v1/{quote(title, safe='')}/{code}"


def _default(key, option):
    if key in _DEFAULTS:
        return _DEFAULTS[key]
    if option.get("type") == "input":
        return [field.get("default", "") for field in option["inputs"]]
    for field in ("default_case", "default"):
        if field in option:
            return option[field]
    if option.get("type") == "checkbox":
        return []
    return option["cases"][0]["name"] if option.get("cases") else None


def _input_fields(option):
    fields = option["inputs"]
    if any(f.get("password") or f.get("pipeline_type") != "int" for f in fields):
        raise _invalid("此项需要自行填写文本或选择本地文件，请在 MXU 中配置。")
    return fields


def _encode(option, key, value):
    """Return wire value, human-readable setting, and only the active children."""
    kind = option.get("type", "select")
    label = option.get("label", key)
    if kind == "input":
        fields = _input_fields(option)
        values = value if isinstance(value, list) else [value]
        if len(values) != len(fields):
            raise _invalid(f"{key} 需要按顺序填写 {len(fields)} 个数值。")
        result = {}
        for field, number in zip(fields, values):
            text = str(number)
            if not re.fullmatch(r"[0-9]+", text) or (field.get("verify") and not re.fullmatch(field["verify"], text)):
                raise _invalid(f"请核对 {key} 的{field.get('label', field['name'])}。")
            result[field["name"]] = text
        return {"t": "in", "v": result}, f"{label} · {' / '.join(result.values())}", []
    if kind not in ("select", "switch", "checkbox"):
        raise _invalid(f"{label} 需要在 MXU 客户端中配置。")
    if kind == "switch" and isinstance(value, bool):
        value = "Yes" if value else "No"
    if kind == "checkbox":
        if not isinstance(value, list) or len(set(value)) != len(value):
            raise _invalid(f"{key} 需要不重复的选项名数组。")
        names = value
        wire = {"t": "cb", "c": value}
    else:
        if not isinstance(value, str):
            raise _invalid(f"{key} 需要单个选项名。")
        names = [value]
        wire = {"t": "sw", "v": value == "Yes"} if kind == "switch" else {"t": "s", "c": value}
    cases = [case for case in option["cases"] if case["name"] in names]
    if len(cases) != len(names):
        raise _invalid(f"{key} 有无效选项，请用 inspect_mxu_task 核对。")
    display = "、".join(c.get("label", c["name"]) for c in cases) or "未选择"
    return wire, f"{label} · {display}", [child for case in cases for child in case.get("option", [])]


class TaskCatalog:
    def __init__(self, root):
        assets = root if (root / "interface.json").is_file() else root / "assets"

        def read(filename):
            return json.loads(within(assets / filename, assets).read_text("utf-8-sig"))

        try:
            pi = read("interface.json")
            self.project = pi["name"]
            self.tasks, self.options = {}, {}
            for part in chain([pi], map(read, pi.get("import", []))):
                self.tasks.update((t["name"], t) for t in part.get("task", []) if not t["name"].startswith("__"))
                self.options.update(part.get("option", {}))
        except (OSError, ValueError, KeyError) as exc:
            raise _invalid("无法读取本地 MXU 任务目录，请检查 interface.json 及其导入文件。") from exc

    def _task(self, name):
        if name not in self.tasks:
            raise _invalid("没有这个项目任务，请通过 inspect_mxu_task 查询本机支持的任务。")
        return self.tasks[name]

    def capabilities(self):
        """Keep the catalogue visible even when older inspection results leave the context."""
        return {
            "noOptions": [name for name, task in self.tasks.items() if not task.get("option")],
            "withOptions": [name for name, task in self.tasks.items() if task.get("option")],
            "notes": {name: note for name, note in _NOTES.items() if name in self.tasks},
        }

    def _option(self, key):
        if key not in self.options:
            raise _invalid(f"本地任务缺少选项 {key}，请检查资源版本。")
        return self.options[key]

    def _reachable(self, keys, target):
        todo, seen = list(keys), set()
        while todo:
            key = todo.pop()
            if key == target:
                return True
            if key not in seen:
                seen.add(key)
                for case in self._option(key).get("cases", []):
                    todo.extend(case.get("option", []))
        return False

    def inspect(self, task, option, query, page, page_size):
        if task is None:
            return {"tasks": list(self.tasks)}
        definition = self._task(task)
        keys = _LEVEL_OPTIONS if task == _LEVEL_TASK else definition.get("option", [])
        if option is not None:
            if not self._reachable(keys, option):
                raise _invalid(f"{task} 不包含该选项。")
            keys = [option]
        result = {"task": task, "note": _NOTES.get(task, ""), "resources": definition.get("resource", []),
                  "description": definition.get("description", "").partition("\n")[0],
                  "options": []}
        for key in keys:
            spec = self._option(key)
            kind = spec.get("type", "select")
            item = {"key": key, "label": spec.get("label", key), "type": kind}
            if "resource" in spec:
                item["resources"] = spec["resource"]
            if kind == "input":
                item["fields"] = [f.get("label", f["name"]) for f in _input_fields(spec)]
            elif kind in ("select", "switch", "checkbox"):
                cases = [c for c in spec["cases"] if not query or query in c["name"] or query in c.get("label", "")]
                start = (page - 1) * page_size
                item["cases"] = [{k: c[k] for k in ("name", "label", "option") if k in c}
                                 for c in cases[start:start + page_size]]
                if start + page_size < len(cases):
                    item["nextPage"] = page + 1
            else:
                raise _invalid(f"{key} 需要在 MXU 客户端中配置。")
            item["default"] = _default(key, spec)
            result["options"].append(item)
        return result

    def _target(self, names, servant, level):
        if servant is None or level is None:
            raise _invalid("请先确认要强化的从者和各自的目标等级。")
        if not 1 <= level <= 120:
            raise _invalid("强化从者的目标等级必须在 1–120 之间。")
        if isinstance(servant, str):
            identity, issue = names.resolve("servants", servant, prefer_roster=False)
            if issue:
                raise _invalid(issue["message"])
        else:
            identity = names.canonical_id(servant)
        target = f"强化从者-目标-{identity}"
        for case in self._option(_ALL_SERVANTS)["cases"]:
            if target in case.get("option", []):
                label = case["name"].removesuffix(f"({identity})")
                return {"强化从者-选择方式": "all", _ALL_SERVANTS: case["name"], target: level}, f"{label} → Lv.{level}"
        raise _invalid("本地强化任务列表没有这个从者，请核对名称与资源版本。")

    def revise(self, draft, expected, changes, names):
        """Apply the whole turn on a copy. IDs survive moves and are never recycled."""
        tasks, next_id = list(draft["tasks"]), draft["nextId"]
        for change in changes:
            op = change["op"]
            if op == "add":
                tasks.append({"id": next_id, **change["step"]})
                next_id += 1
                continue
            identifier = change["id"]
            index = next((i for i, task in enumerate(tasks) if task["id"] == identifier), None)
            if index is None:
                raise _invalid(f"草稿中没有 id 为 {identifier} 的任务，请核对 mxuDraft。")
            if op == "remove":
                tasks.pop(index)
            elif op == "move":
                position = change["position"]
                if not 1 <= position <= len(tasks):
                    raise _invalid(f"目标位置须在 1–{len(tasks)} 之间。")
                tasks.insert(position - 1, tasks.pop(index))
            elif op == "set":
                step = tasks[index].copy()
                for field in ("servant", "level"):
                    if change[field] is not None:
                        step[field] = change[field]
                settings = _settings(step["options"]) | _settings(change["options"])
                step["options"] = [{"key": k, "value": v} for k, v in settings.items() if v is not None]
                tasks[index] = step
            else:
                raise _invalid("未知的任务编辑操作。")
        actual = [step["task"] for step in tasks]
        if actual != expected:
            raise _invalid(f"操作后的任务顺序为 {actual}，与预期 {expected} 不一致。本次未修改，请逐项核对后重提。")
        plan = self.compile(tasks, names)
        return {"tasks": tasks, "nextId": next_id}, plan

    def compile(self, tasks, names):
        if not tasks:
            raise _invalid("请至少安排一项 MXU 任务。")
        rows, wire = [], []
        for index, step in enumerate(tasks, 1):
            name = step["task"]
            definition = self._task(name)
            supplied, fixed = _settings(step["options"]), {}
            title = name
            if name == _LEVEL_TASK:
                fixed, title = self._target(names, step["servant"], step["level"])
                if fixed.keys() & supplied.keys():
                    raise _invalid("请只通过 servant 和 level 指定强化对象和等级。")
                supplied.update(fixed)
            elif step["servant"] is not None or step["level"] is not None:
                raise _invalid(f"{name} 不支持按从者指定升级。{_NOTES.get(name, '请核对任务。')}")

            values, lines = {}, []
            resources = definition.get("resource", [])
            pending = list(definition.get("option", []))
            for key in pending:
                if key in values:
                    continue
                spec = self._option(key)
                if spec.get("resource"):
                    resources = [r for r in spec["resource"] if not resources or r in resources]
                    if not resources:
                        raise _invalid(f"第 {index} 项「{name}」的选项适用资源不一致。")
                value = supplied.pop(key, _default(key, spec))
                values[key], label, children = _encode(spec, key, value)
                pending.extend(children)
                if key not in fixed:
                    lines.append(label)
            if supplied:
                raise _invalid(f"第 {index} 项「{name}」含无效或未启用的选项，请核对上级选项。")
            identifier = step.get("id", index)
            task = {"i": str(identifier), "tn": name, "e": True, "ov": values}
            if title != name:
                task["cn"] = f"{name} · {title}"
            wire.append(task)
            row = {"id": identifier, "task": name, "title": title, "settings": lines, "resources": resources}
            if warning := _task_warning(name, values):
                row["warning"] = warning
            rows.append(row)
        title = tasks[0]["task"] if len(tasks) == 1 else f"任务编排 · {len(tasks)} 项"
        if len(tasks) > 1 and all(t["task"] == _LEVEL_TASK for t in tasks):
            title = f"强化从者 · {len(tasks)} 位"
        notes = list(dict.fromkeys(_NOTES[row["task"]] for row in rows
                                   if row["task"] in _NOTES and row["task"] not in _SUMMON_TITLES))
        return {"title": title, "tasks": rows, "notes": notes, "text": _share(self.project, title, wire),
                "guide": IMPORT_GUIDE}
