# MaaFGO 玩家版 MCP 方案

实施方案 · Windows MXU · 2026-12-26

**第五阶段已在本地接入只读知识库，尚未正式发布。** Windows MXU 管理授权、目录、任务编排和设备控制。[随包 Python 入口](../agent/maafgo_mcp.py) 用标准库提供 MCP stdio。助手可以先查询[任务指南和工坊资料](MCP知识库.md)，再按玩家要求编排临时队列或预览并申请运行原队列。详见[玩家接入说明](AI组队使用说明.md#用外部助手编排和运行任务)。

## 从一句话到运行

1. 玩家在「设置 → AI 助手」授权一个选好设备和区服的标签页。默认只读，可勾选「允许请求运行」。把客户端生成的 Codex TOML 或 Claude JSON 配到本机 MCP 客户端。密钥和 PID 通过环境变量传递，配置和剪贴板可能留有密钥，请勿粘贴到聊天或提交到仓库。
2. 玩家说「芥学姐连续代打 10 场，体力不足时吃金苹果，不用茶壶，不自动喂梦火，结束后截图。先给我看预览」。助手查询当前版本、控制器和区服的目录，解析任务与选项，按原顺序提交草稿。玩家只要求编排时到此为止。
3. 玩家明确要求运行后，助手提交预览得到的计划。也可以在一句话中要求编排并申请运行。MXU 展示目标、顺序、实际选项和消耗提示，只有玩家在桌面点击「允许本次运行」才会创建临时标签并调度。拒绝、超时或撤销不会执行待确认的任务。
4. 玩家可以问进度或要求停止。助手使用本次运行 ID 查询或停止，切换标签页不改变目标。原标签的队列与计划保持不变。临时页不写入启动配置，运行历史按实际执行标签记录。

| 工具 | 调用和返回 |
| --- | --- |
| `search_maafgo_guide(query?, task?, page?, page_size?)` | 查本地任务用法、前提、风险及编排示例。可按指南 ID 精确查找。无需配对。 |
| `lookup_fgo(kind, query?, section?, page?, page_size?)` | 查工坊从者、概念礼装、御主礼装和本地冠位战资料。无需配对。 |
| `get_context()` | 获取已授权的标签 ID、区服、连接、忙闲、权限及最近一次受理的运行。`canStart` 仅描述原队列，原页为空也能编排。 |
| `inspect_mxu_task(instance_id, task?, option?, query?, page?, page_size?)` | 逐层查询任务、选项、父选项条件及候选。有资料时附带说明和任务的 `guideIds`。支持关键词和分页，从第 1 页开始，默认 20 项，最多 50 项。 |
| `preview_run(instance_id, tasks?)` | 省略 `tasks` 时预览原页勾选及仅运行一次的任务。传入完整有序列表时预览临时队列。只读可看摘要，通过运行检查并有权限才签发 120 秒有效的 `planId`。 |
| `start_run(plan_id, request_id)` | 提交一次性计划，返回 `runId` 和 `awaiting_confirmation`。确认最多等待 60 秒，且不超过计划期限。同一次启动重试必须复用请求 ID。 |
| `get_run(run_id)` | 区分待确认、准备、执行、停止中和终态。返回任务序号、名称及可用进度。`instanceId` 是授权页，临时运行另有 `executionInstanceId`。 |
| `stop_run(run_id)` | 只取消或停止本次授权内的对应运行。收到 `stopping` 后继续查询，重复停止终态运行不影响其他任务。 |

上例对应的 `preview_run` 参数如下。用 `get_context` 返回的真实 ID 替换占位值。

```json
{
  "instance_id": "authorized-tab-id",
  "tasks": [
    {
      "name": "芥雏子学姐连续代打",
      "options": {
        "原生自动战斗次数": 10,
        "吃苹果": "gold",
        "原生自动战斗是否使用茶壶": "No",
        "满羁绊自动喂梦火": false
      }
    },
    { "name": "截图" }
  ]
}
```

每次传入完整队列，允许同一任务多次出现。单选传候选名，开关传布尔值，多选传候选名数组，单输入传字符串或数值，多输入传输入名与值的映射。省略的选项沿用 MXU 默认值。场数按游戏任务的有效范围处理，预览会指出调整。选择「不使用」与[「不检测」](../assets/options/原生自动战斗是否使用茶壶.json#L19)有不同含义，助手须按玩家原意填写。

## 为什么无需先开发 CLI

| 已核对的实现 | 对 MaaFGO 的意义 |
| --- | --- |
| [MaaXYZ/MXU 的 Web UI 与启动参数](https://github.com/MaaXYZ/MXU/blob/v2.13.1/README.md#L23-L80) | 已能通过浏览器操作运行中的客户端，并有自动启动参数。 |
| [MaaFGO 发布流程](../.github/workflows/install.yml#L122) 与 [MXU 分支 v1.13.9](https://github.com/xlxyvergil/MXU-scan_select-/releases/tag/v1.13.9) | 发布流程下载该分支的 latest 并将可执行文件改名为 MaaFgo.exe。本文按这个发布标签核对源码，旧安装包应以实际能力为准。 |
| [重复启动处理](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src-tauri/src/main.rs#L11-L20) 与 [实例匹配](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/App.tsx#L1056-L1083) | Windows 默认单实例时，重复启动只唤醒原窗口。冷启动时 `--autostart --instance` 未匹配名称还可能回退到默认配置。不能据此保证操作了指定标签。 |
| [MXU HTTP 和 WebSocket 路由](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src-tauri/src/web_server.rs#L207-L291) 与 [启动请求结构](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src-tauri/src/web_server.rs#L1049-L1113) | 已能读状态、查历史、提交和停止任务。现有 `tasks/start` 需要编译后的任务，还能传入 Agent 配置、工作目录和环境变量。仅传标签 ID 无法重现界面上的「开始」。 |
| [MaaMCP](https://github.com/MaaXYZ/MaaMCP/blob/v1.3.1/README.md#L36-L110) 与 [MaaPiCli](https://github.com/MaaXYZ/MaaPiCli/blob/v6.0.0/README.md#L1-L21) | 前者面向设备和 Pipeline，后者独立加载项目与自己的配置。玩家版沿用 MXU 已管理的控制器，避免出现两个执行器操作同一模拟器。 |

### 值得借鉴的 Maa 项目

- [MaaPetit 的玩家版 MCP](https://github.com/architect9331/MaaPetit/blob/main/docs/zh-cn/manual/ai-assistant.md) 已提供随包 Python、复制接入配置、默认只读和任务参数校验。写入要求退出客户端，也明确排除了任务启停。可借鉴它的接入体验。
- [MFW 的本地命令协议](https://github.com/overflow65537/MFW-PyQt6/blob/v4.10.8/app/ipc/protocol.py#L11-L51) 和[调度器](https://github.com/overflow65537/MFW-PyQt6/blob/v4.10.8/app/core/service/app_command_dispatcher.py#L108-L182) 已区分运行、停止、查询、忙碌和已受理。最适合参考其统一分发请求的做法。
- [MFAAvalonia](https://github.com/MaaXYZ/MFAAvalonia/blob/v2.16.6/MFAAvalonia/AppRuntime.cs#L137-L222) 用命名管道把启动请求交给已有进程。[方舟 MAA 远程控制协议](https://github.com/MaaAssistantArknights/MaaAssistantArknights/blob/v6.23.5/docs/zh-cn/protocol/remote-control-schema.md#L70-L96) 用任务 ID 去重，并要求停止后确认结果。

## 两个仓库各做什么

```text
玩家的 Agent
  └─ MCP stdio → 随包 Python 进程
                   ├─ 校验 MCP 请求格式与服务端身份
                   ├─ 只读查询 → 项目任务说明、操作指南和战斗工坊公开资料
                   └─ 本机命名管道 → MXU Rust 后端 → 桌面端任务调度
                                                       └─ MaaFramework 与 MaaFGO Agent
```

**MaaFGO 仓库**提供独立入口 `agent/maafgo_mcp.py`。由 MCP 客户端用随包解释器启动，按入口文件定位安装目录，兼容任意工作目录。现有 [agent/main.py](../agent/main.py#L67) 要等 MXU 传入连接标识，继续专职执行自定义动作。

**轻量实现已选定。** MCP 通信和 Windows 管道客户端只用标准库。复用包内解释器和项目代码，不引入 `mcp`、FastMCP、pywin32、开发版 MaaMCP 或另一套 Python 环境。MXU 侧继续使用现有 Rust 和 TypeScript 技术栈。

- 通过 `sys.stdin.buffer`、`sys.stdout.buffer` 和 `json` 实现 [MCP stdio](https://modelcontextprotocol.io/specification/latest/basic/transports)。每行一个 UTF-8 JSON-RPC 消息，及时刷新，日志只写标准错误。支持初始化与版本协商、就绪通知、ping、工具枚举和调用，只声明已实现的能力。
- 用 `ctypes` 调用 Windows 管道 API，核验服务进程 PID 和可执行文件绝对路径。MXU 管道只接收限定命令。MCP 请求 ID、本机请求 ID、运行 ID 分别管理，取消一次工具调用不会自动停止已受理的游戏任务。
- 覆盖协议版本不兼容、非法参数、通知无需响应、断行与超长输入、断开重连、超时及重复请求。用随包解释器从任意工作目录做握手、工具枚举和往返测试。
- 以同一份资源和同样压缩参数对比启用前后两个 Windows ZIP，目标增量低于 1 MiB，包含 MXU 侧变化。实际数字以发布构建为准。仅供选型参考，本地 Python 3.12 下 `mcp==1.29.0` 连同默认依赖约增加 20.6 MiB 压缩体积，去掉字节码缓存约 14.9 MiB。

工坊的 [TaskCatalog](../agent/battle_editor/ai_team/mxu_tasks.py#L130) 继续管理手动导入。在线 MCP 直接使用 MXU 已加载的任务、设备、区服、内置任务及本机扫描候选，避免维护两份可执行目录。

**MXU 分支**提供小范围的本机命令，按安装目录、实际进程会话和标签 ID 定位。Windows 首选仅允许当前用户、本机访问的命名管道，通过 Tauri 将请求交给桌面主窗口处理并回传结果。避免依赖 Web 服务开关、[端口回退或局域网设置](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src-tauri/src/web_server.rs#L363-L403)。已有 HTTP 接口可用于开发期只读对照。未来 CLI 也可复用同一套命令。

- **预览**从实际标签的内存状态解析启用项、全局设置、资源、设备、前后置动作及消耗。现有[手动导入](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/components/TaskList.tsx#L140-L177)会跳过未知任务并补默认值。临时编排遇到未知名称、歧义、未激活的子选项或无效输入时拒绝该草稿。禁止直接改写运行中的配置文件。
- **启动**复用 [taskStartService](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/services/taskStartService.ts#L19-L27) 和 [Toolbar 的任务构建逻辑](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/components/Toolbar.tsx#L1021-L1167)，共用连接、资源加载、选项覆盖、Agent 环境和回调。指定设备不可用时停止，禁止自动换设备。
- **停止与结果**复用[前置阶段停止处理](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/components/Toolbar.tsx#L1392-L1414)、[停止结果确认](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/services/taskStopService.ts#L12-L79)和[运行历史](https://github.com/xlxyvergil/MXU-scan_select-/blob/v1.13.9/src/services/runHistoryService.ts#L36-L90)。在启动前分配运行 ID，关联后续任务 ID 与历史记录，覆盖连接失败、瞬间完成等情况。

## 任务范围与授权边界

- 可编排「添加任务」面板中与目标兼容的项目任务，以及等待、定时等待、通知、启动程序、结束进程、电源操作等内置任务。沿用界面已隐藏的旧版 Webhook 的可见性。新队列支持 1～100 项，管道请求上限 512 KiB。单次预览过大时要求拆分，不截断任务或风险提示。
- 不再以场数或消耗筛选可执行任务。彩苹果、付费抽取、呼符、贩卖、强化、喂梦火和外部程序等均可按玩家要求编排。助手不得擅自添加操作，遇到未明确授权的消耗、付费或系统操作需先问清。风险标签仅作辅助，玩家须核对完整队列、默认值及程序参数。客户端不判断玩家在对话中是否提出过某项要求，最终授权以本机确认为准。
- 本机接入默认关闭，重启或撤销后需重新配对。遵循 [MCP 工具确认建议](https://modelcontextprotocol.io/specification/latest/server/tools)，接口没有代替玩家确认的参数。撤销会取消待确认请求，已提交的任务仍可从 MXU 手动停止。
- 临时标签沿用选定设备、区服和 MXU 全局设置，独立创建任务，不继承原页任务、前置动作或定时计划。使用原队列时，已启用的额外前置动作会阻止启动。预览绑定会话、目标与配置，启动前复核，配置变动后须重新预览。按设备互斥，同一计划最多受理一次，旧运行的停止请求不能影响新一轮任务。
- 原始日志、截图、设备地址和完整配置留在本机。预览摘要遮盖自由文本、文件值和密码，扫描候选在目录中按文件名或别名提供。密码只能在客户端填写。管道不提供直接提交 Pipeline、设置 Agent 环境或坐标操作的接口。内置程序任务可以使用程序及参数，须谨慎核对，尤其是客户端已提权时。
- 预览不检查当前画面、账号库存或任务间的衔接。单项连续代打的 `plannedBattles` 是计划场数，`currentBattle` 仅在收到匹配的场次回调时提供。[背包满、羁绊达标等情况可能提前返回成功](../agent/custom/auto_battle_repeat_action.py#L346-L384)。不能根据框架成功或当前场次推算结算数。

## 开发顺序与验收

| 阶段 | 交付与通过条件 |
| --- | --- |
| 1 · 验证在线控制 | 先在 MXU 分支实现只读查询与指定标签启停，用模拟任务验证停止，再用「截图」验证真实调度。两份安装、同名标签、Web 关闭、端口占用时都能选对目标，截图仅保存在本机。 |
| 2 · 随包 MCP | 接入 stdio、配对与授权，支持已配置标签的预览、执行、进度和停止。测试多客户端重复提交、玩家修改配置、设备忙、连接中取消、断线重连与旧请求误停。 |
| 3 · 一句话编排 | 通过结构化草稿创建独立临时标签，沿用选定的设备和区服，禁止继承无关计划和前后置动作。验证「3 场、不吃苹果、不用茶壶」与手动配置生成的有效参数一致，原标签不变。覆盖正常完成、提前停止和无法确认结果。 |
| 4 · 发布兼容 | 在构建中记录或固定已验证的 MXU 版本，增加打包后握手和工具列表测试。旧版或未打开 MXU 时仅提供离线查询、草稿和[现有手动导入方式](AI组队使用说明.md#用对话编排-mxu-任务)，明确提示当前无法在线执行。 |
| 5 · 本地知识库 | 支持离线查指南及 FGO 资料。在线目录保留 MXU 的筛选结果并附加公开说明。验证指南与任务对应、重名消歧、无玩家数据访问和打包后实际查询。 |

## 第一阶段开发记录

MXU 独立分支 `codex/mxu-local-control` 基于 `xlxyvergil/MXU-scan_select-` 的 `291be64`。当前为开发验证，常规启动默认关闭。命名管道只接受本机当前用户，按进程 ID 区分客户端。纯标准库探针在发送命令前核对进程 ID 和可执行文件绝对路径。详见该分支的 `docs/local-control.md`。

| MXU 本机命令 | 已实现的行为 |
| --- | --- |
| `context` | 查询标签 ID、名称、资源、连接与运行状态。运行授权会话可查询最近一次受理结果。 |
| `start` | 仅允许指定的标签和单个已授权项目任务，复用桌面启动流程。重复请求返回同一运行 ID。 |
| `get_run` | 按运行 ID 查询启动、运行、停止中或终态。已提交任务与客户端历史使用同一个 ID。 |
| `stop` | 按运行 ID 取消启动或申请停止。旧请求不得停止新一轮任务。 |

第一阶段探针使用开发专用子进程环境变量，仅用于无消耗的隔离测试。第二阶段的 `MaaFgo.exe` 忽略这些变量，必须由玩家在桌面设置里授权。

**第一阶段已通过隔离联测。** 两份 MXU 测试副本同时运行，每份各有两个同名标签。关闭 Web 服务并保持默认端口被占用，使用 MaaFramework 5.16.1 对专用 Win32 窗口运行「截图」节点。两份副本分别正常结束和主动停止，均只在指定标签产生一张截图和一条历史记录。重复启动返回原运行 ID，结束后再次停止不改变结果。手动停止后立即重启的原生回归测试也已通过。

Windows Release 已编译。隔离测试宿主关闭了自动提权，因本机缓存目录权限限制，联测时跳过了 HTTP 插件初始化。常规构建保留该插件。尚需用完整安装包和实际 ADB 设备复测，再测量最终 ZIP 增量。

## 第二阶段验证记录

- [协议与打包测试](../tests/test_maafgo_mcp.py)覆盖 [stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)、初始化与版本协商、[服务发现](https://modelcontextprotocol.io/specification/2026-07-28/server/discover)、工具枚举、超长消息、取消、管道服务端身份和配对失败。可运行 `python -I -B tests/test_maafgo_mcp.py -v`。额外使用官方 Python MCP SDK 1.29.0 作为独立客户端，复核随包 Python 3.12 的握手和工具发现。SDK 仅参与测试。
- 配置片段按 [Codex MCP 配置](https://developers.openai.com/codex/mcp/) 和 [Claude MCP 配置](https://code.claude.com/docs/en/mcp)生成。两端使用相同的绝对路径和环境变量，不将密钥放入工具参数。
- 在带中文与空格的隔离目录中，测试宿主使用固定测试密钥和独立 Win32 窗口。界面自动化选择同名标签中的指定 ID，两个 stdio 进程共同测试预览、重复提交、拒绝、确认、查询、正常结束、停止和撤销。拒绝未生成截图，两次获准运行各生成一张本机截图和一条对应历史。错误密钥、错误标签和撤销后的访问均被拒绝。测试专用自动操作没有进入常规构建。
- 已用国服、日服实际选项定义核对连续代打的配置限制。没有连接游戏实测。发布前仍需验证实际 ADB 设备、普通权限助手连接已提权 MXU、完整安装包和 ZIP 体积，以及实际场次回调是否带有匹配的任务 ID。

## 第三阶段验证记录

- 当前国服资源与日服资源各提供 36 个兼容项目任务和 6 个内置任务。用两服实际目录分别编译全部 42 个任务的默认队列。遍历 2,737 个区服与选项组合，覆盖 1,376 个不同的选项键，验证子选项激活路径、预览和执行参数生成。每项使用默认值或有效样例，缺少本地候选文件的扫描项未计入。
- 对照两服手动配置，分别核对「3 场不吃苹果」和「10 场吃金苹果」的执行参数，两组均明确不使用茶壶、不自动喂梦火。另验证 23 场、彩苹果、茶壶、喂梦火和指定从者强化等草稿，不实际消耗资源。
- 两个 stdio 客户端通过随包解释器连接隔离测试宿主。验证目录查询、非法任务与选项、原队列预览、拒绝、同一请求重试、连续两次截图、停止和撤销。只有批准后才生成临时标签和对应历史，原两个标签的持久配置保持不变。测试使用独立 Win32 窗口，沿用第一阶段测试宿主的提权与 HTTP 插件设置。
- Windows Release 已构建。发布兼容、完整包体积和真实 ADB 设备验证仍属后续工作。

## 第四阶段打包与兼容

[Windows 构建工作流](../.github/workflows/install.yml) 在复制并重命名 MXU 后、上传产物前运行[随包验证器](../tools/verify_mxu_mcp.py)。构建摘要记录项目版本、MXU 发布标签、EXE 的 SHA-256、桌面能力声明、MCP 服务版本、协议、工具列表和离线预览结果。

- 仓库变量 `MAAFGO_MXU_TAG` 可固定已验证的 MXU 发布标签，留空沿用最新发布版。正式启用在线控制前，应先发布含本机管道的 MXU，再固定该版本并设 `MAAFGO_REQUIRE_MCP=true`。默认兼容期内，旧 EXE 缺少能力标识时输出警告，严格模式下构建失败。两种模式均检查项目执行入口、随包脚本和实际 stdio 应答。
- 桌面配对命令声明 `maafgo-mcp:pipe-v1:catalog-v1`。打包检查只读取二进制中的能力标识，不打开桌面或请求提权。该标识不能证明当前已配对、设备在线或运行成功。验证器从无关的临时目录启动包内 Python，并清除测试进程的配对变量，完成握手、工具枚举和「截图」离线预览。预览必须无法启动，且不含计划 ID。第五阶段起还要核对八项工具，并查到截图指南和玛修资料。
- 随包 MCP 1.2.0 支持显式指定 `instance_id="offline"` 查询当前安装目录的公开项目任务和整理简单草稿。仅限未配置配对或管道确实不存在时使用。错误密钥、标签不符或连接身份校验失败时不能自动降级。离线目录不按设备或区服过滤，不含 MXU 内置任务，不能指定密码、本机扫描文件或自由文本。草稿不检查父选项是否已激活，不能直接导入或启动。要[手动导入](AI组队使用说明.md#用对话编排-mxu-任务)，请在工坊中生成正式导入文本。

在项目根目录对解压后的 Windows 包执行下列检查。将示例目录和版本替换为本次构建实际值。

```powershell
python -I -B tools/verify_mxu_mcp.py .\install-mxu --mxu-version 291be641+local.mcp4 --require-mcp
python -I -B tests/test_verify_mxu_mcp.py
python -I -B tests/test_maafgo_mcp.py
```

### Windows x64 本地体积对照

以 MXU `291be641` 为基准，用同一 Windows GNU Release 工具链、同一份 MaaFGO 资源、编队编辑器、内嵌 Python 3.12.10 和 MaaFramework 5.16.1 对照。两份本地完整 ZIP 使用相同文件顺序、时间戳和 DEFLATE 级别 6。逐项核对后，差异仅有 `MaaFgo.exe`、`agent/maafgo_mcp.py`、`docs/AI组队使用说明.md`。这组数据不包含签名或发布平台再次压缩的影响。

| 完整包 | ZIP 字节 | MiB | 文件数 |
| --- | ---: | ---: | ---: |
| 基准 | 492,728,552 | 469.90 | 18,930 |
| 第四阶段 | 491,481,947 | 468.71 | 18,931 |

实际 ZIP 减少 1,246,605 字节，约 1.19 MiB。基准 EXE 内有两份完全相同的 1,359,642 字节图标，新 EXE 只有一份。按相同压缩参数单独压缩该图标得到 1,359,906 字节，扣除此差异后估计增加 113,301 字节，约 110.65 KiB。单独压缩与在 EXE 内压缩的结果会有差异，不能将估算值视为其他构建的固定增量。Python 脚本为 37,206 字节，ZIP 中压缩数据为 12,806 字节。

### 第四阶段验证记录

- 这是本地 Windows 测试构建。复用已有发行包的嵌入式 Python 3.12.10 和通用依赖，换入与项目锁定版本匹配的 Python 绑定。构建时逐文件核对官方 MaaFramework 5.16.1 运行库和 Python wheel 的共享二进制内容，只保留一套运行库。编队编辑器使用独立目录重新构建。
- 本机重新解压到含中文、空格的目录，严格检查通过。MCP 1.2.0 能握手、发现六项工具并离线预览。两服各 42 项可选任务均能解析，手动与编排的两组代打参数一致。未连接设备执行代打。
- 远程 Windows 主机核对了初始 ZIP 和 EXE 的 SHA-256，复核了六个工具、离线预览和随包运行库。设备侧先用开发版 MaaMCP 独立发现并连接唯一的 MuMu ADB 设备，获取到 1280 × 720 的非黑屏画面，执行一次「截图」并释放控制器。此步骤不包含玩家端授权。
- 首次在独立环境打开客户端时，系统报告缺少 `WebView2Loader.dll`。GNU 构建需要这个动态依赖，前端和 Python 握手测试均无法发现缺失。已从同一构建的 `webview2-com-sys 0.38.2` x64 产物中取出带微软签名的加载器，核对哈希后补入远端隔离目录。上表两份 ZIP 均已包含相同的加载器。修复后第四阶段完整 ZIP 的 SHA-256 为 `6fa48041738ef6c86b344c6820ebe74c709c9a694ae55bfce24cefd41cb0e992`。
- 两端打包流程会复制 MXU 构建目录或发布附件中附带的加载器。验收脚本直接检查 x64 PE 的普通和延迟导入表，遇到必需 DLL 缺失、损坏或架构不匹配时构建失败。静态链接版本不因程序中出现同名字符串而被要求附带 DLL。
- 远端补齐加载器后，已确认实际主窗口、WebView2 子进程及启动日志。使用临时本机测试客户端解析「复制 Codex 配置」生成的 TOML，调用随包 stdio 服务。MXU 为临时队列中的单次「截图」返回等待确认，玩家在桌面同意后，运行状态到达成功终态。该项验证覆盖 Codex 配置格式和实际 MCP 调用，不包含修改日常使用的 Codex 配置。
- 远端测试版退出后，玩家提供的只读核验汇总确认了框架截图成功事件和 1 张 1280 × 720 的可读、非黑屏 PNG，文件大小 1,018,977 字节。普通权限的验证窗口无法直接读取已提权客户端创建的目录，最初显示的“未找到截图”不能作为缺失文件的依据。
- 有 1 个近期历史文件，核验脚本未匹配到「截图」成功记录，原队列对照结果为空。核验脚本精确匹配内部名「截图」，而 MXU 历史可能保存界面名称「📷 截图」。历史记录本身也不带授权页的 `instanceId`，现场有 8 个持久标签，无法据此唯一反推原页。两项均未在本次远端测试中独立确认。复测时应在预览前留存授权页任务列表的本机摘要，按 `executionInstanceId` 找到历史文件，用 `runId` 匹配记录，再按授权页 ID 对比前后摘要。不要保存密钥、完整配置或截图内容。

## 第五阶段 · 本地知识库

MaaFGO MCP 1.3.0 在 Python 侧增加两个只读工具，沿用 MXU 的六项控制命令。任务目录仅给已有行补充说明和指南编号。公开资料不能扩大授权页的任务范围，也不会签发运行计划。具体查询示例、数据来源和更新方法见 [MCP 知识库](MCP知识库.md)。

- 用 Windows 安装脚本将 Agent 和说明文档复制到独立临时目录，配合当前项目定义和随包 Python 从目录外启动。八项工具均可发现。验证了离线预览、指南关联、同名从者、特定灵衣羁绊条件、礼装满破效果、御主技能和冠位战限制。
- 在 MXU 的国服和日服目录中，分别用 `compileDraft` 和 `reviewPlayerTask` 校验指南中的「截图」以及「连续代打 3 场后截图」示例。四组均通过，未连接设备执行。
- 对比 MaaFGO `1c7f36e2`，将本次改动涉及的随包 Python、指南 JSON 和玩家说明单独按 ZIP Deflate 6 级压缩，增加 22,472 字节，约 22 KiB。直接复用工坊图鉴，无新增运行依赖。此数值仅为相关文件对照，完整发布包尚未重建。
