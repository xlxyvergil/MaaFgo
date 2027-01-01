# MaaFGO 安卓版

在 Android 手机上直接运行 MaaFGO，支持 Shizuku / Root 授权、前台操作和后台虚拟屏。安卓版与 Windows / MXU 共用任务和 Python Agent，战斗使用原生自动战斗，手机无需安装 BBC、Python 或额外的模型运行环境。

首次使用请按下面的安装和授权步骤操作；开发构建与 MXU 适配说明在文末。具体实测记录见 [TESTING.md](TESTING.md)。

## 下载与设备要求

**建议将手机系统升级到 Android 14 或更高版本。** 如果你经常边刷本边使用其他应用，升级后可以利用系统的独立焦点功能，减少主屏操作对[后台模式](#后台模式)的干扰。

前往 [GitHub Releases](https://github.com/xlxyvergil/MaaFgo/releases)，在对应版本的 **Assets** 中下载适合设备的 APK，直接安装；已完成同步的版本也可从 [Mirror酱](https://mirrorchyan.com/zh/projects) 选择 Android 和对应架构下载。安卓包与 Windows 包在同一个版本中提供；部分旧版本没有 APK，请选择包含 APK 附件的版本。

| 设备 | Releases 下载文件 | 使用要求 |
| --- | --- | --- |
| 常见 ARM64 安卓手机 | `MaaFGO-android-arm64-v8a-<版本号>.apk` | 目标系统 Android 10+；Shizuku 或已具备 Root 的设备 |
| MuMu 12 等 x86_64 模拟器 | `MaaFGO-android-x86_64-<版本号>.apk` | 选择模拟器实际架构，并启用 Shizuku 或 Root |

文件名中的 `<版本号>` 对应所选版本。正式版和 beta 均使用同一证书签名的 Release APK；旧版调试包可能带有 `-debug` 后缀。新版 APK 的更新来源可选 Mirror酱或 GitHub：Mirror酱下载需要有效 CDK；GitHub 下载不需要。旧包若提示更新源未配置，请先手动安装已接入更新配置的新版 APK。

需要开发版时，可从 [GitHub Actions](https://github.com/xlxyvergil/MaaFgo/actions/workflows/android.yml) 下载：登录 GitHub，选择一次成功的 PR 或手动构建，在 **Artifacts** 中下载 `MaaFGO-android-<架构>-debug` 附件，解压后安装其中的 APK。维护者可通过“Run workflow”选择分支手动构建；普通分支 push 不再自动生成 APK。

外壳安装下限为 Android 9 / API 28，后台模式要求 Android 10 / API 29 以上；当前支持和测试目标为 Android 10+，能安装不代表所有功能已验收。MuMu 对普通 ARM 应用的兼容不能代替原生库兼容：本机 ARM64 包在 x86_64 MuMu 上虽能安装和打开界面，特权服务及部分推理未通过，请使用 x86_64 包。

## 首次授权与配置

1. **准备控制权限。** 未 Root 的手机先打开 Shizuku，按其界面提示或[官方启动指南](https://shizuku.rikka.app/zh-hans/guide/setup/)启动服务，再允许 MaaFGO 使用 Shizuku。Android 10 通常需要电脑 ADB，请使用 Shizuku 内“查看指令”显示的当前命令；启动命令的路径会随安装变化。手机重启后通常需要重新启动 Shizuku。
2. **选择启动模式。** 在 MaaFGO 的“设置 → 其他设置 → 启动模式”中选择 Shizuku；已有 Root 的设备也可选择 Root。回到首页“权限管理”点“请求权限”并授权；仅开启无障碍服务不能代替这两种控制权限。
3. **选择服务器和任务。** 在首页选择对应服务器，核对登录任务中的游戏包名，等待项目资源和服务就绪。若服务尚未连接，可在“服务入口”点“重新加载服务”。APK 已包含 OCR、助战与关卡 YOLO 模型。
4. **先单独测试登录。** 首次只勾选登录任务，按下方对应模式启动；成功后再添加仓库统计、日常战斗等任务。战斗先用少量次数，并核对苹果、助战和队伍选项。

## 后台与前台怎么选

| 模式 | 游戏画面 | 启动入口 | 分辨率 |
| --- | --- | --- | --- |
| 后台模式 | 游戏运行在独立虚拟屏，在 MaaFGO 上方预览 | 任务页“开始任务” | 固定 `1280×720 / DPI 240`，主屏可保持原比例 |
| 前台模式 | 游戏显示在手机主屏，由悬浮面板操作 | 游戏横屏稳定后，从悬浮面板“开始任务” | 主屏游戏画面须为横屏 16:9，推荐 1280 × 720 |

**超宽屏优先使用后台模式。** `2160×720` 等主屏不需要修改，后台仍以独立的 1280×720 游戏画面识别和点击。设备或系统限制虚拟屏时，再尝试前台模式。后台模式中的部分游戏 SDK 登录或授权窗口仍可能短暂出现在主屏；不能保证所有窗口都留在预览中。

### 战斗点击时长

在“设置 → 其他设置 → 战斗点击时长”选择档位，下次启动任务时生效。前台和后台都适用，只影响攻击按钮、5 张指令卡和 3 张宝具卡。

| 档位 | 按住时长 |
| --- | --- |
| 默认 | 500 毫秒。首次使用和从旧版升级时使用此档。 |
| 跟随帧率 | 与普通点击相同，按 3 帧计算，最短 200 毫秒、最长 500 毫秒。例如 10 FPS 时按住 300 毫秒。读取不到帧率时使用 200 毫秒。 |
| 快速 | 100 毫秒。低帧率时可能漏点。 |

开启“后台点击加速”后，后台任务优先按焦点调整时长，无法判断焦点时这 9 个按钮按住 500 毫秒。所选档位会保留，前台任务和关闭加速后的后台任务仍使用该档位。

### 后台模式

在首页将“运行模式”设为“后台模式”，配置任务后从任务页开始。Android 14 及以上可在“设置 → 其他设置 → 虚拟屏模式”中选择“VDM（实验性）”。默认使用 Legacy。VDM 创建失败时不会自动切换，可手动改回 Legacy 再启动。运行时可查看顶部预览；MuMu 已验证返回桌面后继续执行。厂商省电和后台清理策略可能影响持续运行，请按应用提示设置后台权限。

**手动进关后交给 MaaFGO 接管**

1. 确认首页的服务器。在“任务 → 快捷选项 → 启动后台游戏”中确认渠道，点“启动”。无需勾选任务。启动窗口优先使用当前配置中“登录”任务选择的渠道，临时改选只对本次启动生效。
2. 点任务页上方的游戏预览，进入全屏后手动登录并进关。点右上角的关闭按钮返回任务页，游戏会留在虚拟屏中。
3. 确认当前画面符合接管任务的起始要求，取消勾选“登录”和已经手动完成的进本步骤，只勾选要运行的任务，再点“开始任务”。

重复启动同一客户端会保留当前进度。如果该客户端已在其他屏幕运行，MaaFGO 会提示你先处理原会话。需要更换客户端时，请先确认可以退出当前游戏，再使用“快捷选项 → 关闭目标应用”。

**后台点击加速（默认关闭）** 可在“设置 → 其他设置 → 后台点击加速”中开启，下次启动后台任务时生效。游戏保持焦点时会缩短按压，点击需要切回游戏时会延长按压。无法判断焦点时沿用原有时长。若出现漏点或选卡错误，请先停止任务，关闭此开关后重试。[查看 P30 实测](TESTING.md#后台点击加速实测)

操作主屏可能让后台的 FGO 失去焦点，导致下一次点击没有生效。Android 14 及以上允许 MaaFGO 为游戏虚拟屏申请独立焦点，能否生效取决于系统和权限。如果手机暂时无法升级，或应用提示“已改用兼容方式创建”，建议在自动攻击和选卡期间尽量少点主屏、少切换应用。[查看后台点击实测](TESTING.md#后台点击与焦点切换)

应用内屏保会显示黑色界面并降低窗口亮度，任务继续在虚拟屏运行。它需要 MaaFGO 界面可见，不等同于按电源键后的系统息屏；真息屏和长时间连续运行尚未完成验收。

### 前台模式

1. 在首页切换“前台模式”。若主屏不是 16:9，先点“修改分辨率”；这会影响整个系统，用完可点“重置分辨率”。
2. 选择“悬浮球模式”，按提示授予悬浮窗权限，点“打开操作面板”。
3. **手动打开 FGO，等待游戏进入稳定的横屏 16:9 画面。**
4. 点屏幕边缘的悬浮球，从面板选择“开始任务”；需要中止时从同一面板停止。

任务页的开始按钮用于后台模式。竖屏或 `2160×720` 等原生超宽前台画面会被拦截，不能仅靠游戏两侧黑边适配。调整尺寸、旋转或切换运行模式前先停止任务；运行中检测到尺寸变化会拒绝后续输入并结束本轮，恢复横屏后重新开始。

## 战斗、助战与本地数据

### 原生战斗与礼装选择

安卓仅提供原生自动战斗，保留技能、宝具、指令卡策略与 Chaldea 参数转换；桌面版仍可使用 BBC。原生策略不保证逐张复现分享队伍中指定的面卡顺序，请先验证目标关卡。

APK 已内置礼装扩展包中的助战识别图片，无需另行下载。在“自定义助战”中选好满破状态，将“选择方式”改为“扩展礼装（可多选）”即可使用。普通助战和冠位两格都支持。每格勾选多张时，匹配其中一张即可，不勾选表示不限。原有“单选”“多选”仍显示基础列表。

导入方案中的助战也能使用这些图片。扩展包里的自动编队图和仓库识别图不随 APK 提供。模型加载和离线推理已通过测试，实机筛选仍需按具体条件验证。

### 导入队伍方案

在战斗任务中将“使用编辑器/chaldea配置”设为“是”，在“编辑器/chaldea方案导入”点“从图片或 JSON 导入”。选择编辑器导出的一图流原图或已保存的方案 JSON，核对前排、候补和固定回合后，点“确认并应用到当前任务”。APK 会将方案保存到本机并填写文件名。通过聊天软件发送一图流时请选择原图，保留底部全部二维码。导入这两种文件均可离线完成。

任务启动时，MaaFGO 会读取本机已导入的方案，将内容传给后台。原有任务中保存的文件名可以继续用，同一轮运行期间修改文件会在下次启动任务时生效。如果提示找不到文件或无权读取，请点“从图片或 JSON 导入”重新选择原文件并应用。若提示本轮方案超过传输上限，可分批运行任务。

有 Chaldea 分享链接时，可直接粘贴到输入框，由手机下载并缓存。输入框也支持队伍 ID、关卡 ID、已有缓存文件名和后台实际可读的 JSON 路径。独立“Chaldea 自动编队”使用同一入口。完整游戏自动编队及攻略实战需按队伍单独测试。

### 构建个人从者礼装库

运行“构建个人从者礼装库”，选择从者、礼装或两者。结果保存在本机应用外部文件目录，供羁绊补齐等功能读取：

```text
Android/data/<应用包名>/files/pi/config/
├── Inventory/player_servants.json
├── Inventory/player_equips.json
├── Battle/          # Chaldea 队伍缓存
└── BondCompletion/  # 羁绊进度
```

Android 对 `Android/data` 的访问限制因系统而异；这些是手机数据，不会自动同步桌面。库存保存去重后的 ID，不记录持有张数，默认礼装范围不含一至三星；当前不按账号或区服隔离，切换账号或区服后应重新构建。扫描被遮挡、停止或失败时，应检查任务结果，不能把已有文件当作本次已完整扫描的证明。

“设置 → 备份与恢复 → 导出配置”只导出运行配置，导出的日志也不包含上述库存和队伍文件。备份本地数据需另行复制 `pi/config/`；请在卸载、清除数据或更换签名前确认备份可读取。

## 更新与常见问题

| 情况 | 处理方式 |
| --- | --- |
| 覆盖安装后仍是旧任务或旧资源 | 同一 Git 提交的开发构建可能使用相同 `versionCode`。停止任务后，在“设置 → 项目资源 → 重新解压资源”手动刷新；APK 版本码变化后会自动准备资源 |
| 担心库存、队伍缓存丢失 | 同签名覆盖升级及手动重解会保留运行配置、应用日志与完整 `pi/config/`；其他 PI 资源和临时记录会重新生成。重要数据仍应另行备份 |
| 提示签名冲突，无法覆盖安装 | 旧调试包与正式签名包的证书不同，通常无法直接覆盖安装；后续正式版和 beta 共用固定证书。切换前先备份本地库存、队伍缓存与配置。卸载应用或系统“清除数据”会删除应用数据 |
| Shizuku 已安装但无法连接 | 确认 Shizuku 显示运行中，且已允许 MaaFGO 使用。只有安装管理器、没有启动服务时无法控制游戏 |
| 前台有点击但位置不对，或任务因尺寸变化停止 | 先停止任务，确认游戏处于横屏 16:9，重新从悬浮面板开始；超宽屏可改用后台 |
| 任务失败需要反馈 | 从“设置 → 日志 → 导出日志”保存或分享日志，附手机型号、安卓版本、APK 架构、Shizuku/Root 和前台/后台模式 |

安卓版资源和 Agent 随 APK 更新。安卓使用 Mirror酱整包项目 `MaaFgo_exec`，桌面继续使用增量项目 `MaaFgo`；安卓按安装包架构查询 Android APK。升级保留规则不包含卸载后重装，也不会自动导入桌面的个人配置。

## 已验收范围

| 环境 | 已完成 |
| --- | --- |
| MuMu 12 / Android 12 / x86_64 | Root、Shizuku 连接；日服登录和冬木 X-A 原生单场战斗；后台预览、应用内屏保、返回桌面继续运行；从者与礼装库存落盘及真实读库；Chaldea 获取与离线缓存；2160×720 逻辑主屏下的后台任务 |
| 华为 ELE-AL00 / Android 10 / ARM64，Shizuku | B 服前后台登录；稳定横屏前台开始、手动停止、旋转中止与恢复；从者库扫描和真实读库；Chaldea 手机下载、缓存及计划转换；两套 YOLO 模型的离线原生推理；覆盖更新与重解后数据保留 |

真机礼装扫描、真机战斗、完整 Chaldea 自动编队、复杂自定义助战、连续战斗、系统息屏及其他 ROM 尚需独立验收。模型探针使用全零输入，只验证运行环境；库存识别结果也未逐项核对全账号准确率。版本、原始证据和各轮边界见 [TESTING.md](TESTING.md)。

## 开发构建

本工程参考 [MaaEnd Android 接入](https://github.com/MaaEnd/MaaEnd/tree/v2/Android)，使用 [dingi8528/MaaFwApp](https://github.com/dingi8528/MaaFwApp/tree/codex/maafgo) 的 `codex/maafgo` 分支维护安卓外壳，原始上游为 [Aliothmoon/MaaFwApp](https://github.com/Aliothmoon/MaaFwApp)。主工程通过子模块固定具体提交，普通构建不会自动跟随分支更新。安卓已合入主干，Windows / MXU 继续使用原来的打包流程。

需要完整 JDK 17+（含 `javac`、`jlink`，本机实测 JDK 21）、Python 3.12+、Android SDK。设置 `JAVA_HOME`、`ANDROID_HOME`（或 `ANDROID_SDK_ROOT`）；NDK 默认从 SDK 下寻找，也可设置 `ANDROID_NDK_ROOT`。以下命令在项目根目录执行：

```powershell
git submodule sync -- Android/MaaFwApp
git submodule update --init Android/MaaFwApp assets/MaaCommonAssets
python -m pip install -r extras/support-ce/requirements.txt
sdkmanager --install "platforms;android-37.0" "build-tools;37.0.0" "cmake;3.22.1" "ndk;29.0.14206865"
python tools/build_android.py --check-env
# ARM64 手机
python tools/build_android.py
# MuMu 12 等 x86_64 模拟器
python tools/build_android.py --abi x86_64
```

SDK Manager 使用 command-line tools 19.0（13114758），与 CI 一致；MaaFramework、Python 内核及 NDK 版本见 [versions.json](versions.json)。MaaFramework 与 Python 内核中的 maafw 版本必须匹配。

安卓使用 MaaFramework v6.0.0 和配套 Python 内核，按 APK 架构选择 OCR 后端。ARM64 使用 NCNN CPU，x86_64 使用框架默认的 ONNX Runtime。两种 APK 均保留框架依赖的两套动态库，Python 自定义识别继续使用 ONNX Runtime。首次升级请完整构建两个目标架构各自的 Python 内核。旧版内核无法配合新版框架使用，`--skip-runtime` 会检查版本和 ABI。

仅构建 ARM64 时，资源准备脚本会按构建主机下载 [pnnx 20260112](https://github.com/pnnx/pnnx/releases/tag/20260112)，校验 SHA-256 后缓存在 `Android/.cache/`。支持 Windows x64、Linux x64 和 Linux ARM64。离线构建可先将对应的原始 ZIP 放入该目录。更新转换工具前要重新验证两种 ABI 的模型加载和识别结果，pnnx 20261020 生成的动态 Reshape 在该框架的 NCNN 库上会加载失败。

原有 0001–0008 外壳补丁已逐项迁为 fork 中的正式提交，构建及直接运行 Gradle 均无需应用补丁。迁移对应关系和既有修复说明见 [外壳迁移记录](patches/README.md)。全新检出、构建和测试后，外壳源码应保持干净；CI 会检查这一点。

后续修改外壳时，在 `Android/MaaFwApp` 中提交并推送到自己的 fork，再在主工程提交更新后的子模块指针；只提交主工程不能上传子模块内部的代码。同步上游时，将原作者仓库配置为子模块的 `upstream`，在 fork 的维护分支合并并完成回归后，再更新主工程指针。不要用重置或清理命令处理尚未保存的本地修改。

产物为 `Android/out/MaaFGO-android-<abi>-debug.apk`，使用 Android 调试证书签名。调试版包名带 `.dev` 后缀，和正式版分别安装、各自保存数据。只改任务、图片或 Python 代码且已有同架构运行时时，可用 `--skip-runtime`：

```powershell
python tools/build_android.py --skip-runtime
python tools/build_android.py --abi x86_64 --skip-runtime
```

同一工作目录中的 `tools/build_android.py` 和 `tools/prepare_android.py` 会自动排队，共用的资源和 Gradle 配置会保留到当前 APK 校验并复制完成。需要并行构建两种架构时，请使用独立的工作目录。

上述命令每次都会重新生成安卓资源，包括从编队编辑器的从者目录提取的无目标技能清单，以及从 `extras/support-ce` 生成的助战模板。即使使用 `--skip-runtime`，也会对照 `Android/out/resource-sha256.json` 核对 APK 内 `assets/pi.zip` 的全部 `agent/` 和 `resource/SupportCE/` 文件。两种架构都要求 Python OCR 目录 `resource/model/ocr/` 中的 `det.onnx`、`rec.onnx` 和 `keys.txt` 存在、非空且哈希相符。校验失败时，原有输出包不会更新。直接运行 Gradle 会跳过排队、资源生成和校验，修改战斗代码或识别资料后请使用 `tools/build_android.py`。

正式签名包使用 `python tools/build_android.py --release`，需设置 `KEYSTORE_PATH`、`KEYSTORE_PASSWORD`、`KEY_ALIAS`、`KEY_PASSWORD`。tag 构建通过 GitHub Secrets 使用固定正式密钥，签名及验证说明见 [signing/README.md](signing/README.md)。`profile.yaml` 中的 `update.mirrorchyanRid` 固定为 `MaaFgo_exec`，APK 原样上传，不套 ZIP。Windows 上传到 `MaaFgo`，Android ARM64 / x86_64 上传到 `MaaFgo_exec`；更新日志也分别同步两个项目。安卓稳定版上传到 stable，alpha / beta / rc / dev / ci 预发布上传到 beta。

资源开通且上传工作流合入正式仓库后，可手动运行 `mirrorchyan_release.yml`，输入已有 Release 的 tag（如 `v2.0.11`），选择 `platform=android` 补同步 APK，无需重新打 tag，也不会重复上传已发布的 Windows 包。省略 tag 时选择最新稳定版；默认 `platform=all` 同步全部平台。网页能否下载 Android，以该工作流实际上传成功及 Mirror酱接口返回为准；旧版 APK 的更新配置不会随补上传自动改变。

接入前置条件：2026-10-24 的首次补传确认 `MaaFgo` 为增量资源，拒收 `.apk`。现按 MaaEnd 的分流方式准备 `MaaFgo_exec`，由 Mirror酱管理员开通后再做线上验收；代码不会自动创建服务端资源。请管理员配置：

- 资源 ID：`MaaFgo_exec`，类型为原始 APK 的全量/整包分发。
- 平台与架构：`android/arm64`、`android/amd64`，渠道 `stable`、`beta`。
- 上传权限：若原 `MirrorChyanUploadToken` 获得该资源权限，可直接复用；若需要单独 token，在正式仓库新增 Secret `MirrorChyanExecUploadToken`，安卓包和其更新日志会优先使用它。

保留桌面 `MaaFgo` 的增量更新类型及 token。资源开通前，PR 保持草稿，不触发补传，也不将安卓 Mirror酱分发视为已可用。

## Tag 构建与发布

推送 `v*` tag 会由统一发布流程同时构建 Windows / MXU、ARM64 安卓和 x86_64 安卓。三个构建均通过后，Windows ZIP 和两个 APK 一起上传到同一个 GitHub Release；`beta` 等预发布标记与 Windows 包一致。任一架构构建或回归失败时，本次 Release 不会发布。

安卓下载文件为 `MaaFGO-android-arm64-v8a-<tag>.apk` 和 `MaaFGO-android-x86_64-<tag>.apk`，手机选 ARM64，MuMu 等 x86_64 模拟器选 x86_64。正式版和 beta tag 均使用正式签名的 Release APK，并验证签名、非调试标志、架构及版本。

与 MXU 一致，普通分支 push 不打包，相关 PR 保留 debug APK 构建；`v*` tag 通过统一发布流程构建正式签名包。手动安卓构建默认 debug，维护者可启用 `release` 输入验证正式签名构建，产物保存在 Actions 附件。已发布的旧 tag 不会自动补上 APK；该流程在修改合入后推送的新 tag 上生效，也可在包含修改的 tag 上手动运行统一发布流程。

## 从 MXU 移植时的维护要点

采用“共享任务与 Agent，打包时生成安卓资源副本”的方式维护两个平台。修改源文件或转换器，不要直接修改下次会被覆盖的安卓生成目录。

| 层面 | 适配方式 |
| --- | --- |
| 界面与选项 | 展开 `interface.json` imports；`scan_select` 转标准图片文件列表，保留完整文件名、默认项及 attach 参数；`default` 转 `default_case`；安卓外壳为队伍方案输入框提供系统文件选择器，任务说明并入 description |
| Windows 依赖 | 安卓生成副本移除 BBC 入口、路径、DLL、预设步骤和进程监听；安卓 Agent 不导入 BBC/psutil，公共 Chaldea 解析仍保留，桌面入口和默认配置不变 |
| Python 与原生库 | APK 内置 CPython、NumPy、maafw 和 NDK 编译的 cv2，配置运行路径；不能直接复用 Windows wheel。`psutil`、`highspy` 不进入手机运行时 |
| 框架 OCR | 仅在 ARM64 资源副本中把 `resource/base/model/ocr` 的 PP-OCRv6 small 检测和识别模型转成动态尺寸的 NCNN FP32 格式，沿用原字典。x86_64 保留原始 ONNX 模型。单独调用 `tools/prepare_android.py` 时传入与 APK 一致的 `--abi`，默认 arm64-v8a。桌面模型和构建流程不变 |
| Python 模型 | `support_det.onnx`、`quest_detect.onnx` 以及助战直读使用的 `resource/model/ocr/rec.onnx` 仍通过 APK 的 `libonnxruntime.so` 和 C API v17 在 CPU 上推理 |
| 控制与后台 | Shizuku/Root 采集和注入触摸，独立虚拟屏运行游戏；修复任务迁移、焦点和取消保护。B 服安卓副本直接启动 `.UnityPlayerNativeActivity`，桌面源启动动作不变 |
| 分辨率与生命周期 | 后台固定 1280×720 / DPI 240；前台横屏 16:9，尺寸改变后下一轮重建 controller/tasker；运行中尺寸变化拒绝输入并停止，先释放在途图像再关闭采集器 |
| 屏保 | 在主 Activity 的 Compose 树显示，隐藏时恢复亮度与唤醒标记；不新建可能遮挡虚拟屏的窗口 |
| 数据与文件输入 | Agent 工作目录对齐 PI 根目录；数据放 `pi/config/`，升级与手动重解保留；手机路径独立处理。库存失败明确报错，不用不完整结果覆盖已有有效数据 |
| 共享 Pipeline | 检查 DirectHit 的显式区域、转场确认、零尺寸点击和失败传播；共享修复会同时影响桌面，应保留组件回归 |
| 构建与更新 | 分别构建 ARM64/x86_64，递增 APK versionCode；安卓签名与更新源独立配置。源 interface 版本保留，桌面打包同步仍遵守原版本保护约定 |

新增 MXU 专属字段时，同时补充 `tools/prepare_android.py` 的转换、打包回归与真实 Kotlin PI/执行计划检查；新增外壳定制提交到 MaaFwApp fork，并更新子模块指针。逐项兼容行为和主干合并时的桌面核验见 [COMPATIBILITY.md](COMPATIBILITY.md)。

### 目录与依赖

| 位置 | 内容 |
| --- | --- |
| `MaaFwApp/` | 自有 fork 中固定提交的安卓外壳，包含 Shizuku / Root、虚拟屏、任务配置 UI |
| `profile.yaml` | 资源、Python 启动参数、图标、应用名和分辨率 |
| `assets/` | 从根目录 `assets/` 生成的安卓副本，忽略提交 |
| `agent-dist/<abi>/bundle/` | CPython、NumPy、maafw、交叉编译的 cv2 |
| `patches/README.md` | 原 8 个补丁到 fork 提交的迁移记录及修复说明 |
| `.cache/`、`sdk/` | 本地下载、编译缓存和可选 SDK，忽略提交 |
| `out/` | APK、构建审计与资源 SHA-256 清单，忽略提交 |

Python 使用 [MaaAgentCoreAndroid](https://github.com/Aliothmoon/MaaAgentCoreAndroid) 预构建内核。OpenCV 采用官方 4.12.0 源码和 Chaquopy CPython 3.13 目标头文件，由 NDK 编译 `core/imgproc/imgcodecs` 与 Python 绑定，静态链接 OpenCV 并保留第三方许可；构建脚本处理 Android Python 绑定与 NDK r29 链接参数兼容。

### 开发验证

```powershell
python -m pip install numpy opencv-python-headless onnxruntime
python -m unittest discover -s tests -p "test_android*.py" -v
python tools/check_android_interface.py
python tools/run_tests.py --suite all
```

构建脚本检查 APK 中的 MaaFramework、AgentServer、NCNN、ONNX、C++ 动态库、Python 内核和 cv2，按 SHA-256 清单核对目标架构的框架模型、独立 Python 模型及字典。在对应设备上分别验证国服和日服文字识别，核对实际识别结果。ARM64 日志应出现 `ncnn ocr loaded`，x86_64 的框架模型目录应包含 `det.onnx` 和 `rec.onnx`。再按授权连接 → 登录 → 低成本任务 → 停止 → 本地数据 → 单场战斗 → 复杂编队逐步验收，Shizuku、Root、前台和后台分别记录结果。
