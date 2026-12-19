# 编队编辑器离线补充目录

`catalog.json` 由 `tools/build_battle_editor_catalog.py` 构建，提供本地识别目录中没有的五张面卡牌组、技能、宝具、完整礼装基本信息及御主礼装。日常打开网页或服务时不会联网更新。

维护时在工程根目录运行：

```powershell
python tools/build_battle_editor_catalog.py --refresh
```

导出缓存位于 `config/BattleEditor/catalog-build`，不需要打包；提交和打包本目录的 `catalog.json`、`sources.json`、`media/`。不带 `--refresh` 时只用缓存重新构建，不联网。`sources.json` 记录各导出文件的官方 URL、SHA-256、Atlas 数据版本，以及每张下载图片的来源与哈希。

若元数据已完整缓存，仅需补下载失败的图片，可运行 `python tools/build_battle_editor_catalog.py --download-images`，不会重新下载大型从者导出。

2026-10-25按准确ID增量加入No.483「タマモアリア」(`406000`)及No.2707羁绊礼装的轻量资料，原有从者、礼装及御主礼装事实保持；单条Atlas元数据来源及SHA-256见`sources.json.incrementalUpdates`。独立`np_cards.json`同步追加该从者的3种指令卡头像、Arts宝具`406001`及有效名称第0行绑定，国服元数据与名称图尚不可用。维护时不可直接用此前不含该从者的旧缓存全量覆盖；应先刷新所需Atlas元数据，或将已留存的单条元数据与旧缓存按精确ID合并、核对原记录后暂存重建。原图与增量证据位于工程`.workbuddy/resource-update-20261025/`，不随资源包发布。

2026-11-12增量加入No.484—486「卑弥呼＆壱与」「雑賀孫一」「松永久秀」（`2801400/406100/705500`）及No.2708—2718的11条礼装轻量资料。正式礼装清单只增加4张战斗礼装与3张羁绊礼装，2张EXP及2张纪念礼装不可识别；重要/常用仍48种。同步3张编队卡图、指令卡及日服宝具绑定，高杉晋作新增灵衣`204730`；松永久秀灵衣`705530`及其名称分支源图404，按用户确认保留缺项，不登记可用绑定。三位新从者国服资源尚不可用。`sources.json.incrementalUpdates`、UI manifest及NP来源记录具体URL/哈希；原图和报告在`.workbuddy/resource-update-20261112/`。离线重建时须合并本轮单条元数据和羁绊礼装触发技能`995526`，避免旧缓存覆盖新增资料；筛选索引、来源索引与运行清单SHA256须同步。

2026-11-16追加No.487「炸药利休／ダイナマイト利休」（`2501700`）及羁绊礼装No.2719（`9312650`）。新角色包含3套常规指令卡、灵衣`2501730`、默认及两套灵基宝具文字，另补齐松永久秀灵衣`705530`及其宝具名称分支`705510.png`，此前404缺项已解除。三份助战扩展候选、效果索引及来源、COST、羁绊分类和搓丸子派生资料同步；可识别礼装1166种，重要/常用仍48种。原图、元数据与回执在`.workbuddy/resource-update-20261116/`，正式来源及哈希追加于各manifest。两个从者CN元数据仍不可用；离线重建须合并本轮精确ID资料，保留已有增量及玛修形态配置，不以旧整包缓存覆盖。

维护下载遇到代理断连时，可为本次命令加 `--direct` 使用直连，或用 `--image-workers 1` 降低并发；不修改系统代理设置。图片写入前核验 PNG 完整块与 CRC，保存后记录 SHA-256。

若 Python 的 TLS 链路持续断开，可加 `--curl` 使用系统 curl 下载小图（仍校验证书与 PNG 完整性），例如 `python tools/build_battle_editor_catalog.py --download-images --direct --curl`；仅维护时需要此可选工具，玩家运行编辑器不依赖 curl。

从者头像复用`resource/base/image/servant_face`，概念礼装图片只复用本安装`resource/base/image/EquipFaces/team`，不补下载或从整包复制编辑器专用礼装图。轻量完整名称资料仍用于旧方案读取；礼装选择器只显示`equip_list.json`有记录且team模板实际存在的项目，`recognizable`同时表示这两个条件成立。“常用礼装”按运行清单 `important=1` 标记筛选，与“重要礼装”等同；`commonSources` 为 `["important"]`，与高价值标记分开维护。取消“常用礼装”仅浏览工程可识别范围。重要标记不代表具有助战识别模板，`supportRecognition` 仍独立校验实际 `lizhuang` 或扩展助战模板；修改清单后需重启编辑器服务。技能图标与御主礼装图片仍可独立补充，个人库存来自本安装实例的`config/Inventory`，不包含在随包数据中。

技能 `target` 是从 Atlas 函数目标类别保守计算的 `ally`（需要我方单体目标）、`none`（已知自动或无需我方目标）、`unknown`（选择分支、候补目标等不确定情形），不根据技能名称猜测。`skills` 每个技能槽展示最新强化版本供参考；导入有 `skillIds` / `tdId` 时应从 `skillVariants` / `npVariants` 按 ID 匹配，不能把默认展示当作玩家实际灵基与强化状态。

战斗知识与编辑器共用 `catalog.json`。`skillVariants[].interaction` 保存技能交互及可核实的选项，`combatOnly` 保存当前未列入编辑器选择器的 Atlas 从者记录。首批从者的技能、宝具和职阶被动带 `effects`，`knowledge_coverage.json` 按 Atlas 函数及 Buff 类型统计未解析项。`knowledgeVersion` 保存输入导出和引用技能的哈希。

使用已有 Nice 导出可离线重编译。默认读取与编辑器相同的缓存目录，可用 `--jp-nice`、`--cn-nice` 指向已有导出，并重复传入 `--linked-skill` 读取缓存的 NiceSkill 引用。缺少引用的效果会保留原文与 `unparsed` 标记。

```powershell
.venv\Scripts\python.exe tools/build_battle_editor_catalog.py --knowledge-only
```

默认 `np` 优先从包含非空实际函数记录的 Nice 宝具中选择，再按 `priority/id` 排序；所有候选都没有函数时沿旧规则回退。`npVariants` 完整保留，明确指定的 `tdId` 仍优先准确匹配。仅离线修正默认项可运行 `python tools/build_battle_editor_catalog.py --np-defaults-only`，只读取 JP/CN Nice 缓存并更新 `catalog.json` 的默认字段，不改版本、variants、媒体和来源文件；无变化不重写。当前服务进程的内存目录需由维护者安排重启后重新读取，单独刷新网页不会清空服务缓存。

玛修始终只有 `svtId=800100` 一个从者身份。该记录的 `forms` 单独提供初期三星、第一部四星、奥特瑙斯初期／黑枪强化／修复后、帕拉丁五星六组配置，默认组为 `normal`。每组绑定真实的星级、COST、三个技能 ID 与宝具 ID；帕拉丁为五星、COST 16，其余组 COST 0。形态选择写入 Chaldea 已有的 `limitCount`、`skillIds`、`tdId`，不生成新的从者 ID；导入记录的明确 ID 继续原样保留。历史奥特瑙斯共享同一灵衣编号，依靠明确的技能及宝具 ID 区分强化阶段；只有修复后组作为缺省技能资料。

帕拉丁的回合预览按已安排的 `800107` 盾宝具成功释放计算「圣剑装填」状态：持续 3 个前排回合，期间显示 `800108` 剑宝具及其 Buster 图标；若第 1 回合用盾，第 2、3 回合用剑，第 4 回合恢复盾。剑宝具不会刷新或消耗该状态，换到候补暂停倒计时，状态按编队成员实例跟随换人；同名占位变体 `800197` 不触发装填。基础 `tdId` 和攻击动作仍按原 Chaldea 结构保存，不写入预览状态或交互换色队列；明确导入 `tdId=800108` 时也不推测初始 buff 时限。逻辑对照 [Chaldea 当前宝具状态读取](https://github.com/chaldea-center/chaldea/blob/449c6d6318e0ecb1097217681cfa76c0e75d008c/lib/app/battle/models/svt_entity.dart#L1703) 及 Atlas 的函数 `22584`／buff `5825`；图层与识别模板复用已有国、日服 `card_servant_np4.png`、`card_servant_np5.png`。

形态分组对应 Chaldea 的 `svtLimitHides`，兼容旧文件中的小号灵衣编号和选择界面使用的 `battleCharaId`；普通初期为 `limitCount=0/1/2`，第一部完成使用 `4`，奥特瑙斯代表值 `800140`，帕拉丁代表值 `800190`。帕拉丁同时识别隐藏外观和常夏水着 Ver.03（`800200/800210`）；后者的五星、COST 16 与宝具所属组由 Atlas 的重写资料及宝具释放条件核对。来源版本及哈希记录于 `sources.json.incrementalUpdates`。形态头像只复用工程现有的识别头像；全身图从 UI manifest 的 `servants["800100"].formPortraits` 按形态键精确解析，必须先登记到 UI 媒体白名单。没有对应全身展示图时使用该形态头像，不借用其他形态的全身图；图名不写入源目录 `forms`，避免资料增量重建覆盖 UI 媒体维护结果。

仅更新形态资料可运行 `python tools/build_battle_editor_catalog.py --mash-forms-only`。命令只读既有 JP Nice 缓存，只修改已有玛修行的 `forms/defaultFormKey`，保留其他角色、礼装、技能、宝具与版本字段；缺少所需真实资料时会报错，不填造数据，无变化不重写。全量离线构建也会生成同一组形态资料。

未知牌组返回空数组；缺图返回 `null`；不使用虚构索引、远程热链或代用人物图。Atlas 的 CardType 为 Arts=1、Buster=2、Quick=3，与 Chaldea 正式整数保持一致。

从者高级筛选另从既有 `agent/custom/servant_list.json` 投影 `bond` 和 `npFilter`，不覆盖这里的 Atlas `np/npVariants`。这些羁绊、宝具类型与色卡记录已和用户 `servant_list.csv` 核对，运行时不依赖外部 CSV；更新资料前先比较精确 ID 和原始字段。类型与色卡须由同一条宝具记录满足，灵基/灵衣条件独立保留，不做无依据的全局并集。具体规则、来源哈希及维护回归见 `docs/HTML编队与战斗编辑器维护说明.md`。

数据来源：[Atlas Academy API](https://api.atlasacademy.io/docs)。图片为 Fate/Grand Order 游戏资产，沿用工程现有游戏资源使用方式；Atlas 的公开数据接口不意味着游戏图片版权归本工程所有。


礼装筛选另使用 `equip_filters.json`（基础/满破效果、条件、类型/来源、属性与羁绊持有者）及 `equip_filters_sources.json`（官方来源版本与哈希）。维护运行 `python tools/build_battle_editor_equip_filters.py` 离线重建，`--refresh` 更新官方缓存；仅处理运行清单既有的礼装，不下载图片。原始整包缓存不随包发布，用户运行完全离线。470条旧羁绊分类的两字段修正通过 `agent/custom/equip_categories.json` 精确映射维护，源 CSV/Excel 本次未修改；完整规则见编辑器维护说明。

修改 `agent/custom/equip_list.json` 的任何字段（包括仅用于显示分类的 `important`）后，都须运行上述离线命令，同步提交两个筛选索引；它们记录的是整个清单文件的 SHA256。提交前运行 `python -m unittest tests.test_battle_editor_equip_filters`，同时核对源清单、索引和来源清单的哈希链。

## 缺失编队卡图的增量补齐

`tools/build_battle_editor_missing_portraits.py` 仅处理实际可编辑且已登记、缺少完整卡图的从者，保留其他卡图、玛修形态、技能和来源记录；不联网、不修改原图。原始整包使用 `--source-kind fgo-dump`，按 Atlas 声明的 `@1/@2` 选择纹理左右半张；Atlas 原图缓存使用 `--source-kind atlas-cache`，目录为 `从者立绘/CharaGraph/<ID>/<ID>b@1.png` 等准确声明的文件名，内容必须为原始 512×724 单卡。禁止把小头像放大或将现有 WebP 当作原图。

```powershell
python tools/build_battle_editor_missing_portraits.py --source-root <原始图片缓存目录> --source-kind atlas-cache --servant-ids 205600 405900 506000 705300 705400 2301200 2801300
python tools/build_battle_editor_missing_portraits.py --source-root <FGO整包目录> --source-kind fgo-dump --servant-ids 9935530
python -m unittest tests.test_battle_editor_missing_portraits tests.test_battle_editor_ui_assets tests.test_battle_editor_mash_portraits
```

冠位术所罗门（`1700100`）已从编队候选中移除。保留已有卡图，增量补图时请勿将该 ID 传入 `--servant-ids`，否则工具会拒绝整批请求。

2026-11-09 补齐莉莉丝（骑）、红阎魔（狂）、Kingprotea（月）、比肖内（术）、小野小町（弓）、哈贝特洛特（伪）、代达罗斯（狂）七位从者，并补充两条所罗门敌方资料明确声明的灵基 0 单卡。统一沿用 358×507、不透明 RGB、LANCZOS、WebP Q90/method6；源图哈希、URL、裁区和编码配方记录于 UI manifest。无图鉴编号且被实际目录排除的 `1002100` 不补图。提交 `ui/manifest.json` 和新增 `ui/media/formation_*.webp`；原始下载缓存不随包发布，无需新增玩家运行依赖。后续若全量重建 UI，须重新应用增量卡图及玛修形态卡图，避免丢失已有映射。
