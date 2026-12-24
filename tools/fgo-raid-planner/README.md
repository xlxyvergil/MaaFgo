# FGO 刷柱指南 · Skill + MCP

离线规划器。包含八柱的掉落样本、三个虚构算例、命令行和本机 MCP 服务。工具不包含个人库存或游戏资源。部署后无需访问网络。

## 安装

用 Git 仅检出工具目录。已有工程可直接进入 tools/fgo-raid-planner。

```sh
git clone --depth 1 -b feat/fgo-raid-planner --filter=blob:none --sparse https://github.com/xlxyvergil/MaaFgo.git raid-guide
cd raid-guide
git sparse-checkout set tools/fgo-raid-planner
cd tools/fgo-raid-planner
```

建议 Python 3.12。在已激活的独立虚拟环境内安装并验证。

```sh
python -m pip install -r requirements.txt
python scripts/planner.py --example 入坑
python scripts/planner.py --input example.json
python -m unittest discover -s scripts -p 'test_*.py'
```

使用 Codex Skill 时，把整个 fgo-raid-planner 目录放进目标项目的 .agents/skills/，或使用技能安装器按仓库和分支安装。脚本按当前解释器查找依赖。启用 MCP 是可选的，在客户端添加 stdio 配置，替换两个绝对路径。

```json
{
  "mcpServers": {
    "fgo-raid-planner": {
      "command": "/absolute/path/to/venv/bin/python",
      "args": ["/absolute/path/to/fgo-raid-planner/scripts/server.py"]
    }
  }
}
```

Windows 可用正斜杠路径指向虚拟环境的 Scripts/python.exe。先调用 raid_reference 看素材名和案例，再调用 raid_plan。下面是一次完整的工具参数。

```json
{"plan":{"materials":{"悠久果实":{"stock":100,"floor":50,"board":80}},"runs":100,"available":{"弓":100}}}
```

预计安排 55 场弓柱，剩余 45 场不强制分配。按均值补齐 30 个果实，实际可能提前或延后。更多例子见 [SKILL.md](SKILL.md)。

## 读懂分数

每批最多 batch 场（默认 10）。先按每个素材计算目标，再把平均掉落截到剩余缺口，按场数或实测时间换算。默认偏好可改，五项非负整数相加等于 100。

| 权重 | 项目 | 计算 |
|---:|---|---|
| 50 | 有效件数 | 本批可用于目标的件数 |
| 15 | 近期保底 | 先填保底与近期消耗的部分 |
| 20 | 星图 | 超出前一层后用于星图的部分 |
| 10 | 补给难度 | 有效件数乘未来补给无法覆盖的总缺口比例 |
| 5 | 长期培养 | 余下可用于长期培养的部分 |

目标为近期消耗、保底、星图三项之和，再加 max(0, 长期需求 − 未来补给)。未来补给不会提前入库。多个偏好可给同一件素材加权，库存只增长一次。按最高分选择并更新，末批向上取整。均值截断是近似值，接近达标时容易高估有效件数。启用小时模式时，建议用完整周回的实测均耗。相同分数由柱子名称降序打破平局。分数为零就停。结果不保证全局最优，未模拟掉落分布、实际关服时间、羁绊或伤害。

## 数据口径

[Atlas Academy](https://api.atlasacademy.io/docs) 日服终章 120★★★ 追忆战 α，40 AP。2026-12-24 提取。scripts/raids.json 记录各关 quest 编号、样本量 sample、每场件数 rates 和预计返还赤铜果实数 copper。可通过 https://api.atlasacademy.io/nice/JP/quest/4000806/1 核对狂柱，其他柱替换编号。按掉落条目的 dropExpected 乘 num 并汇总，中文名来自 CN nice_item。仅列常规强化素材和铜果，不含棋像、技能石等。返还铜果每个按 10 AP 计。请按国服实际开放情况选择候选关卡，不把日服记录当国服实测。
