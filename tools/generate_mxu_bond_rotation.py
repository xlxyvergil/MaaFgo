"""生成 MXU 里同关周回的羁绊换人选项和三个可搜索的候选列表。"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = "assets/options/满羁绊自动换人.json"
ENTRY = "原生自动战斗_多次入口"
PICKERS = [f"换人候选{i}" for i in range(1, 4)]

sys.path.insert(0, str(ROOT / "agent/chaldea"))
from servant_aliases import selectable_servants


def servants(root):
    def read(filename):
        return json.loads((root / "agent" / filename).read_text(encoding="utf-8-sig"))

    catalog = read("custom/servant_list.json")
    aliases = defaultdict(set)
    for name, info in read("chaldea/bbc_servant_ids.json")["servants"].items():
        if not name.isdecimal():
            aliases[info["SN"]].add(name)
    for item in read("battle_editor/data/catalog.json")["servants"]:
        aliases[item["id"]].update(item.get("searchAliases", []))

    rows = []
    for servant in selectable_servants(catalog["servants"]):
        sid = int(servant["id"])
        name = servant["name"]
        names = aliases[sid] | set(servant.get("search_aliases", []))
        names.update(str(alias) for alias in servant.get("aliases", []))
        directory = "resource/base/image/servant_face"
        image = next((file for file in servant["images"]
                      if (root / "assets" / directory / file).is_file()), None)
        if not image:
            raise ValueError(f"缺少{name}（{sid}）的从者头像，请先更新从者资料。")
        rows.append({
            "id": sid, "no": servant["collection_no"], "name": name,
            "className": catalog["class_cn"][servant["class"]].split("(")[0],
            "icon": f"{directory}/{image}",
            "aliases": sorted(names - {name, ""}),
        })
    return sorted(rows, key=lambda row: row["no"])


def override(**values):
    return {ENTRY: {"attach": {f"bond_rotation_{key}": value for key, value in values.items()}}}


def case(name, label, *, options=None, **values):
    item = {"name": name, "label": label, "pipeline_override": override(**values)}
    if options:
        item["option"] = options
    return item


def picker(index, rows):
    field = f"candidate_{index}"
    cases = [case("none", "未选择", **{field: ""})]
    for row in rows:
        # MXU 搜索 label 和 name，实际传给任务的只有稳定的从者 ID。
        sid = str(row["id"])
        key = "|".join([sid, str(row["no"]), *row["aliases"]])
        # 下拉框较窄，先显示图鉴编号，避免同职阶的不同形态被截成相同的前缀。
        label = f"{row['no']} {row['className']}·{row['name']}"
        item = case(key, label, **{field: sid})
        item["icon"] = row["icon"]
        cases.append(item)
    return {"type": "select", "label": f"候选 {index}", "default_case": "none", "cases": cases}


def build_options(rows):
    slots = range(1, 7)
    return {
        "满羁绊自动换人": {
            "label": "满羁绊自动换人", "type": "select", "default_case": "inherit",
            "description": "默认沿用编队方案，未配置或候选为空时不换人。选「本任务设置」可直接使用当前队伍。同一号位按「喂梦火 → 换人 → 停止」依次判断，只选第一项符合条件的操作。若有号位触发停止，整队本轮不喂梦火、不换人。",
            "cases": [
                case("inherit", "沿用编队方案", mode="inherit"),
                case("custom", "本任务设置", mode="custom", max=False, nine=False,
                     options=["换人触发条件", "参与换人号位", "换人候选来源"],
                     **{f"slot_{i}": False for i in slots}),
                case("off", "本任务关闭", mode="off"),
            ],
        },
        "换人触发条件": {
            "type": "checkbox", "label": "触发条件", "default_case": [],
            "description": "至少选一项，满足任意一项即可。",
            "cases": [case("max", "满羁绊", max=True), case("nine", "羁绊 9", nine=True)],
        },
        "参与换人号位": {
            "type": "checkbox", "label": "参与号位",
            "description": "自动排除助战和空位。未勾选的号位不换人，仍按任务设置喂梦火或停止。",
            "default_case": [f"slot{i}" for i in slots],
            "cases": [case(f"slot{i}", f"{i} 号位", **{f"slot_{i}": True}) for i in slots],
        },
        "换人候选来源": {
            "type": "select", "label": "候选来源", "default_case": "manual",
            "description": "按顺序换入。可搜索名称、昵称、图鉴编号或 ID。",
            "cases": [
                case("manual", "直接选择", source="manual", options=[*PICKERS, "换人追加名单"]),
                case("plan", "沿用方案名单", source="plan"),
            ],
        },
        **{key: picker(i, rows) for i, key in enumerate(PICKERS, 1)},
        "换人追加名单": {
            "type": "input", "label": "追加名单",
            "description": "可粘贴从编队编辑器复制的 ID 列表，也可用逗号分隔填写。排在候选 1～3 之后。",
            "inputs": [{"name": "bond_rotation_extra", "label": "图鉴编号、ID 或完整姓名",
                        "default": "", "pipeline_type": "string"}],
            "pipeline_override": override(extra="{bond_rotation_extra}"),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查生成的文件是否需要更新")
    args = parser.parse_args()
    path = ROOT / OPTIONS
    content = json.dumps({"option": build_options(servants(ROOT))}, ensure_ascii=False, indent=2) + "\n"
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        print("换人选项已是最新。")
    elif args.check:
        raise SystemExit(f"请运行 python tools/generate_mxu_bond_rotation.py 更新：{OPTIONS}")
    else:
        path.write_text(content, encoding="utf-8", newline="\n")
        print(f"已更新：{OPTIONS}")


if __name__ == "__main__":
    main()
