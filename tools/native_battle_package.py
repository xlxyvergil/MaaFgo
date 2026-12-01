"""Prepare the native battle backend for packages that cannot run BBchannel."""
import json
from pathlib import Path
import shutil

BBC_TASKS = {"启动bbc", "关闭bbc", "BBC 配置转 Chaldea 本地队伍"}
NATIVE_NEXT = [
    "[JumpBack]执行回主界面", "[JumpBack]执行队伍选择", "[JumpBack]执行章节导航",
    "[JumpBack]原生自动战斗_多次入口", "战斗完成信息",
]


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_interface(assets: Path) -> dict:
    """展开 PI imports：列表按声明顺序追加，映射后声明覆盖前声明。"""
    result = {}
    active = set()

    def merge(path):
        path = path.resolve()
        if not path.is_relative_to(assets.resolve()):
            raise ValueError(f"import 越出资源目录: {path}")
        if path in active:
            raise ValueError(f"循环 import: {path}")
        active.add(path)
        data = read_json(path)
        for key, value in data.items():
            if key == "import":
                continue
            if key in ("task", "preset", "group"):
                result.setdefault(key, []).extend(value)
            elif key == "option":
                result.setdefault(key, {}).update(value)
            else:
                result[key] = value
        for imported in data.get("import", []):
            merge(assets / imported)
        active.remove(path)

    merge(assets / "interface.json")
    return result


def option_refs(value):
    if isinstance(value, dict):
        refs = value.get("option", [])
        if isinstance(refs, list):
            yield from (ref for ref in refs if isinstance(ref, str))
        for key, child in value.items():
            # pipeline 的 attach / option 字段不属于 PI 选项依赖。
            if key not in ("pipeline_override", "option"):
                yield from option_refs(child)
    elif isinstance(value, list):
        for child in value:
            yield from option_refs(child)


def use_native_battle(data, *, platform_label, extra_removed_tasks=()):
    removed = BBC_TASKS.union(extra_removed_tasks)
    data["task"] = [t for t in data["task"] if t["name"] not in removed]
    for task in data["task"]:
        if task["name"] == "直接bbc战斗":
            # 保留内部任务名以兼容既有 pipeline / preset，仅用户文案不再提 BBC。
            task["description"] = "从助战、编队或战斗界面开始原生自动战斗。"
        elif "description" in task:
            for text in ("BBC 战斗或原生自动战斗", "BBC战斗或原生自动战斗", "BBC 或原生自动战斗"):
                task["description"] = task["description"].replace(text, "原生自动战斗")
    for preset in data.get("preset", []):
        preset["task"] = [t for t in preset["task"] if t["name"] not in removed]

    options = data["option"]
    # 按后端分支识别，避免新增独立任务后遗漏 BBC 依赖，扫描未打包的桌面配置。
    for option in options.values():
        cases = option.get("cases", [])
        if not {"bbc", "native"} <= {case["name"] for case in cases}:
            continue
        option["cases"] = [case for case in cases if case["name"] == "native"]
        option.pop("default", None)
        option["default_case"] = "native"
        option["description"] = f"{platform_label}使用原生自动战斗，可导入 Chaldea 队伍。"

    # 只保留可从任务、资源和全局选项到达的选项，去掉 BBC / 模拟器路径配置。
    pending = list(option_refs({key: value for key, value in data.items() if key != "option"}))
    pending.extend(data.get("global_option", []))
    used = set()
    while pending:
        name = pending.pop()
        if name in used:
            continue
        if name not in options:
            raise ValueError(f"缺少选项定义: {name}")
        used.add(name)
        pending.extend(option_refs(options[name]))
    data["option"] = {name: opt for name, opt in options.items() if name in used}


def copy_native_agent(source: Path, target: Path, *, include_editor: bool):
    def ignore(folder, names):
        patterns = ["__pycache__", "*.pyc", "*.pyo", ".pytest_cache"] if include_editor else ["__pycache__", "*.pyc"]
        directory = Path(folder)
        if directory == source / "custom":
            patterns.extend(("bbc*.py", "chaldea_import_action.py"))
            if not include_editor:
                patterns.append("battle_editor_action.py")
        if not include_editor:
            if directory == source:
                patterns.append("battle_editor")
            elif directory == source / "chaldea":
                patterns.append("bbc_servant_ids.json")
        return shutil.ignore_patterns(*patterns)(folder, names)

    # The desktop editor reads historical squad JSON without starting BBC.
    shutil.copytree(source, target, ignore=ignore)


def prepare_native_pipelines(resource: Path):
    # 即便某入口未带 battle_mode 选项，也不能落回桌面默认的 BBC 调度。
    daily = resource / "base/pipeline/日常战斗.json"
    pipeline = read_json(daily)
    pipeline["通用战斗调度"]["next"] = NATIVE_NEXT
    pipeline["执行bbc战斗"] = {"enabled": False}
    pipeline["执行战斗结束"] = {"enabled": False}
    write_json(daily, pipeline)
    for server in ("cn", "jp"):
        close = resource / server / "pipeline/关闭游戏.json"
        pipeline = read_json(close)
        pipeline.pop("关闭bbc", None)
        pipeline["关闭游戏"].pop("next", None)
        write_json(close, pipeline)
    for name in ("bbc战斗.json", "BBC配置转Chaldea本地队伍.json", "启动bbc.json"):
        (resource / "base/pipeline" / name).unlink(missing_ok=True)
