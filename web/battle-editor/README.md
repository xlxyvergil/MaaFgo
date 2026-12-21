# MaaFGO 编队与战斗编辑器前端

玩家使用软件根目录的 CMD 或 MXU 启动任务，无需 Node.js 或联网。
本目录保存源码；发布静态产物位于 `assets/web/battle-editor/`。

第三方许可正文统一维护于 `public/THIRD_PARTY_NOTICES.md`。每次 Vite 构建
会自动把 `public/` 内容复制进发布目录，保证许可与页面一起打包分发。

```sh
npm ci
npm test
npm run build
```

开发服务器使用 `npm run dev`。修改 `vite.config.ts` 的本地代理端口以匹配
测试用编辑服务。生产部署的静态页面与 `/api`、`/media` 同源，不使用 CDN。

数据以完整 Chaldea JSON 树为主，编辑只更新明确字段。`model.ts` 提供回合
投影、当前阵容回放、换人索引配对、真实牌组索引选择及保真操作；自动草稿
与编辑器页面状态分开保存在服务端。

支持的字段与边界以仓库制作方案、服务端校验报告为准。未支持动作保留原数据，
可以下载保真副本；正式保存必须通过当前执行能力检查。

冠位编队的 COST 显示与羁绊规划均自动计入从者和普通礼装（`equip1`），
羁绊礼装（`equip2`）与报酬提升礼装（`equip3`）免费，助战整槽免费。
规则依据：[FGO 官方冠位编队说明](https://news.fate-go.jp/2025/grand_graph_system/)。
回归样本 `tests/fixtures/battle_editor/chaldea_94255.json` 的初始 COST 为40。

“满羁绊自动换人”随方案保存在顶层 `maaBondRotation` 中。每次打开弹窗时草稿总开关默认打开，
取消不改变原方案。关闭开关后点“应用设置”，需确认“仅保存配置”才会应用到草稿。
只有 `enabled` 为真且 `servantIds` 中有候选时才启用换人。名单缺省或为空时沿用任务原有的羁绊停止设置。
两个独立条件 `replaceMax`、`replaceNine` 初始都不勾选，启用换人时至少选一项。候选从者 ID 按勾选顺序
写入 `servantIds`，与“自动羁绊最大化”的排除名单相互独立。仅在换人生效时同步 `costLimit` 与编队 COST 上限。
“换人号位”以 `slots` 记录 1～6 的号位编号。新方案和没有此字段的旧方案默认全选。
点击号位可取消或重新选中，开启时至少选一个号位。助战始终跳过，未选中的号位即使符合换人条件也继续上场。

导入新草稿时，若 `delegate.actWeightSelections` 仅包含 `-1`，会移除这条
“跳过随机效果”的模拟记录；实际技能选择、宝具类型、换人及未知字段保持原样。
打开已有方案、恢复草稿或编辑原始 JSON 时不自动清理；外部源文件也不会改写。
