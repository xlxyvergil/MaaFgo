# MaaFGO MCP 知识库

从 MaaFGO MCP 1.3.0 开始，外部助手可以直接查本机的操作指南、任务选项和战斗工坊图鉴。玩家按[外部助手接入说明](AI组队使用说明.md#用外部助手编排和运行任务)配置一次，之后直接用自然语言提问即可。助手通过 MCP 的工具列表发现查询入口，无需预先读完本仓库。

## 从玩家意图找到资料

| 玩家想知道什么 | 助手先查什么 | 拿到结果后怎么办 |
| --- | --- | --- |
| 连续代打结束后再截一张图，怎么写？ | `search_maafgo_guide(query="mcp-format")` | 查看 `example` 里的有序任务数组，再用当前目录核对任务、选项和候选值。 |
| 不用茶壶可以选「不检测」吗？ | `search_maafgo_guide(query="茶壶")` | 「不检测」保留游戏开关。玩家明确要求不用时，查「不使用」对应的值及生效时机。 |
| 刷 90++，多带活动礼装，顺便最大化羁绊 | 分别查 `event`、`support-ce`、`bond-optimize` | 确认活动入口、地图点、助战礼装和必须保留的位置。先满足活动加成要求，再判断哪些位置能补羁绊。 |
| C 呆能充多少 NP？ | `lookup_fgo(kind="servant", query="C呆")` | 本地有术阶、狂阶两个候选。若玩家明确指术阶，再用 `query="504500", section="skills"` 查技能。注意区分全体和单体，以及技能等级。 |
| 谁能吃「来自NFF的爱」？ | `lookup_fgo(kind="servant", query="兽科", section="bond")` | 按页返回从者和生效灵基、灵衣。只在特定形态生效的加成需注明条件。 |
| 宝石翁没满破能满 NP 吗？ | `lookup_fgo(kind="equip", query="宝石翁", section="effects")` | 匹配「万华镜」，对照普通初始 NP 80% 和满破初始 NP 100%。账号还有哪些充能来源需另行确认。 |

## 操作指南

`search_maafgo_guide` 不传参数时列出目录摘要。用 `query` 传关键词、自然语言短句或下表中的编号，传完整编号只返回该条。用 `task` 按项目任务全名或界面名称筛选。两者同时给出时，只在关联指南中搜索。关键词检索按标题、别名、关联任务和正文匹配，长问题可以拆成几次查询。

| 主题 | 指南编号 |
| --- | --- |
| 首次截图、任务参数、确认与停止、图鉴查询 | `mcp-start`、`mcp-format`、`mcp-confirm`、`fgo-lookup` |
| 登录、日常和召唤 | `login`、`daily`、`summon` |
| 周回入口、活动、体力和茶壶 | `farm`、`event`、`ap`、`teapot` |
| 编队、借助战、礼装筛选和战斗策略 | `chaldea`、`support`、`support-ce`、`battle-strategy` |
| 羁绊补齐、满绊停止、喂梦火和换人 | `bond-optimize`、`bond-stop`、`bond-flame`、`bond-rotate` |
| 主线、幕间与强化本、日服试炼 | `story`、`interlude`、`jp-trial` |
| 养成、兑换和整理、搓丸子 | `training`、`event-rewards`、`ce-exp` |
| BBC 和进战故障排查 | `bbc`、`battle-troubleshooting` |

本次整理了 27 条指南，关联全部 37 个公开项目任务。另有 33 条从项目定义自动提取的任务说明，编号为 `task/内部任务名`。区服可用性和 MXU 内置任务由桌面当前目录决定。指南的 `sources` 用来追溯源码，安装包可能没有其中的开发文档。使用所需的步骤和注意事项会直接返回。

## FGO 图鉴

`lookup_fgo` 必须指定 `kind`。默认 `section="summary"` 返回基本资料，省略 `query` 可以浏览目录。查详情时用名称、昵称或候选项的 `id` 字符串。数字查询使用内部 ID，游戏图鉴编号在 `collectionNo` 字段。遇到 `ambiguous=true`，根据玩家描述核对候选人物和职阶，仍有歧义时先询问，不能直接选第一条。

| `kind` | 可查详情的 `section` | 本次核对的本地范围 |
| --- | --- | --- |
| `servant` | `skills` 技能与职阶被动、`np` 宝具、`bond` 常驻限定羁绊加成 | 478 名可选从者。部分效果保留游戏原文或未解析标记。 |
| `equip` | `effects` 普通与满破效果 | 2,737 张礼装，其中 1,182 张收录了效果。其余会提示效果未知。 |
| `mystic_code` | `skills` 御主技能 | 28 套御主礼装，可按「迦勒底战斗服」等名称查。 |
| `quest` | `restrictions` 职阶限制 | 105 条本地冠位战记录，例如「剑阶冠位战 100++」。不包含实时活动、敌方血量或通关进度。 |

两项知识工具均支持 `page` 和 `page_size`。页码从 1 开始，默认每页 5 条，最多 10 条，关键词最多 128 字。按 `total` 和 `pageSize` 判断是否需要继续翻页。查不到只表示本地资料未命中。数据版本与实际区服可能不同，公开资料也不能证明玩家持有或练度。

## 从资料到任务预览

1. 只问用法或游戏资料时，查完即可。两项知识工具只读本机公开文件，不请求 MXU 授权，不联网查活动，不读取标签页、库存、队伍或聊天。外部助手自身如何处理对话和工具结果取决于玩家使用的服务。
2. 玩家要编排时，用 `get_context` 找到授权标签，调用 `inspect_mxu_task`。任务的 `guideIds` 可以直接交给指南查询。任务和选项的 `description` 来自项目定义，本次 1,379 个选项中有 1,104 个有说明。未提供说明时，仍要核对类型、候选和生效条件。
3. 先取任务 `name`，再加 `task` 取选项 `key`，再加 `option` 查候选 `name` 和父项条件。沿用 MXU 返回的可用范围和默认值。只有公开说明时，不能假设某个任务在当前设备可执行。
4. 按[编排示例](MaaFGO玩家版MCP方案.md#从一句话到运行)提交 `preview_run`，核对任务、消耗和风险。仅询问或仅预览时到此为止。启动仍需玩家提出要求并在 MXU 确认。离线草稿不能运行。

## 如何更新资料

- 通用接入和编排示例在 [mcp.json](../agent/maafgo_knowledge/mcp.json)，操作指南在 [guides.json](../agent/maafgo_knowledge/guides.json)。新建指南时提供稳定的 `id`、标题、关键词、内部任务名、摘要、步骤、注意事项和出处。任务定义中的简短说明会自动提取，不用重复抄写。
- [图鉴查询](../agent/maafgo_knowledge/fgo.py)复用战斗工坊的名称索引、技能与宝具说明、礼装效果、羁绊条件和冠位战数据。更新工坊现有数据即可，MCP 无需另建一份图鉴。更新后重启 MCP 服务以刷新缓存。
- 在仓库根目录运行 `python -B tests/test_maafgo_mcp.py`、`python -B tests/test_mcp_fgo_knowledge.py`、`python -B tests/test_verify_mxu_mcp.py`。依次检查任务引用与示例、图鉴查询与访问范围、安装目录缺件和 stdio 握手。
