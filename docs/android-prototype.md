# Agent Monitor P0-A 中继与 Android 原型

## 验收状态

| 层次 | 状态 | 证据 |
| --- | --- | --- |
| V1 中继与采集器 | 已实现 / 模拟通过 / 云端公网 HTTPS+WSS 实测通过 | 协议、采集器与中继 `pytest` 全通过、八套夹具回环 HTTP/WS、`X-Agent-Monitor-Features: display_titles,live_telemetry` 混合版本协商、Python 3.10+ UTC 兼容、SQLite 进程级独占锁、Docker `*_FILE` secrets、匿名 `/healthz` 最小化与 `Outbox.observe_hook()` 字段级展示/遥测防串台保护 |
| Android 主 App（`v0.10.2`：首个公开开源版，基于 `v0.10.1` 性能与卡顿零回归重构，新增环境变量外部 Release 签名支持与配对写密钥前缀拦截，暂不开 R8） | 构建通过 / JVM 单测通过 / 模拟器通过（`v0.9.6` 已过 HyperOS 4 真机验收） | Temurin JDK 21 + Gradle `9.9.3` + AGP `9.5.3` + Kotlin `2.5.0` + `compileSdk 37.2` + `minSdk 33` + `targetSdk 37`，演进至 `v0.10.2`（`versionCode=19`） |
| Android 同步、传输、快照、自然语言标题、实时遥测、配对、阅读锚定、UI v3、性能并发、小组件与 Live Updates JVM 单测 | 模拟通过（JVM 单测 343/343） | `./android/gradlew -p android :app:testDebugUnitTest --rerun` 全部通过（24 个测试套件共 343 项，0 skipped / 0 failed / 0 errors），全仓 `.kt` 文件均 `<= 500` 行 |
| Android APK（`0.10.2`） | 构建通过 | `./android/gradlew -p android :app:assembleDebug` / `:app:assembleRelease`（`versionCode=19`、`versionName=0.10.2`）；源码 Manifest 精确 6 项权限，合并后 APK 为 9 项 |
| 本地 ARM64 Android 17 模拟器（`agent_monitor_api37`） | 模拟器通过（`v0.10.1` 重构前后 8 页像素等价 + `gfxinfo`/内存对比与全功能回归通过） | 核验 8 页浅/深色 UI 像素一致、切样张后折叠展开、停止监控归零通知零泄漏、高刷滑屏与 3s/30 条推送下 Slow UI thread 下降、Missed Vsync 归零、GPU p95 降至 25ms、Java Heap 下降 23.3% |
| HyperOS 4 真机验证范围 | **真机通过（`v0.9.6`）** | 公网 5G/Wi-Fi 全链路 + UI v3 主界面 + 四项系统外围界面（App 图标、超级岛胶囊/展开态、锁屏通知卡、4×3 & 4×2 双小组件）及冻结会话展示回填均已在实体机验收通过；`v0.10.2` Release 签名与 R8 留待真机回归后更新口径 |
| Mac 真实 Agent 接入 | **Antigravity 与 Codex CLI 真实接入及 Git linked worktree 自动归属均已验证** | 支持观察 Hook 与 `com.agentmonitor.collector` LaunchAgent（`0600` `relay-endpoint` 覆盖切至公网 HTTPS，零改 plist 保留回滚链），以及 Claude Code 只读 Hook 安装器（默认 `--dry-run`） |
| `v0.10.x` 遥测、配对与开源安全加固 | **已实现 / 构建通过 / 模拟通过** | 1) 向前兼容宽容解码与 `X-Agent-Monitor-Features: display_titles,live_telemetry` 正交协商；2) Claude Code（`claude_code`）只读 Hook 适配器与幂等备份安装器；3) 8 类细粒度活动态 `ActivityKind` 与脱敏进度 `activity_detail`；4) 本地 Codex 5h/7d 配额窗口与今日 Token 只读看板 `UsageSummaryCard`；5) Fail-Safe `lsof` 僵尸 Codex 会话 `run.cancelled` 清理、零相机权限 `agentmonitor://pair`（拦截 `amc_*` 写密钥前缀）、Docker `*_FILE` secrets、SQLite 进程锁与匿名 `/healthz` 最小化 |

Android 为按 MIT 协议组织的独立自研客户端（使用社区开源 Miuix 库实现柔和玻璃材质，与小米无官方隶属关系）。

| 对应项 | 原型实现 |
| --- | --- |
| 1. V1 协议、脱敏和只读 | `MonitorModels.kt`、`SnapshotStore.kt`、`DisplayMapper.kt`。同一权威流常规合并只接收更高版本，拒收时保留既有接收时间。展示字段取固定枚举、时间和安全别名。 |
| 2. 锁屏持续状态卡与 Live Updates | `MonitorNotificationManager.kt`、`StatusNotificationContent.kt`、`LiveUpdatePromotionCompat.kt`、`LiveUpdateRotator.kt`、`LiveUpdateTicker.kt`、`LiveUpdatePreview.kt`。标准 `BigTextStyle` + 加粗高辨识纯白心电脉冲 `smallIcon` + 低饱和蓝灰 `#64748B` 强调色 + 静音 `IMPORTANCE_DEFAULT` 常驻渠道 `monitor_status_live`；展开态重构为四行聚焦卡（标题突出最高优先状态、`subText` 合并链路与双时间、`bigText` 第 1 行聚焦 1 条最紧迫重点实例、第 2 行准确只扣除该 1 条汇总余项，缺失高优实例明细时诚实显示「实例明细暂缺」）；`<= 7` 字符统一短芯片（严格 `待批 > 待答 > 待办 > 失败 > 运行`）与未配对等待态 / 缺明细统一未确认口径；`LiveUpdateTicker` 同类序仅计数变化时保活当前类别与定时截止不跳回首项；设置页实时胶囊预览条落地 `RollingCapsuleText`（5dp 上滚 + 3 档缓存瞬态虚化 + `reduceMotion` 退化）。 |
| 3. 分级关键提醒 | `待审批`、`等待答复`、`明确失败` 恒走 `monitor_critical`（`IMPORTANCE_HIGH`）强提醒并按 `eventId` 唯一深链直达详情；`本轮结束` 与 `任务完成` 拆分独立可配（强提醒 / 静默通知 / 关闭，默认静默走 `monitor_outcomes_silent`），继续按权威流内事件 ID 持久去重。 |
| 4. 双尺寸系统桌面小组件 | `AgentCompactGlanceWidget.kt`（4×2 紧凑状态卡）、`AgentStatusGlanceWidget.kt`（4×3 任务看板）、`WidgetHeader.kt`、`WidgetLayoutPolicy.kt` 与 `WidgetContent.kt`。双层 `<layer-list>` HyperOS 4 柔光玻璃日/夜资源；删除底部独立 `WidgetFooter`，将双时间并入顶栏与「Mac 在线」同行；4×3 / 4×2 上下安全内距提至 `14dp / 10dp` 并按 `px` 整数与实际测量字高严格预算整行容纳，移除固定卡高进加权居中裁剪区，消除 `520dpi` 首尾卡裁切；角标与统计区统一走 `effectiveSnapshotCounts`，并在存在未配对等待实例时阻断「无需关注」误报。 |
| 5. 前台监控与传输韧性 | `MonitorForegroundService.kt`、`RelayStreamClient.kt`。用户开启 `dataSync` 会话，网络切换或 WebSocket 中断后重连；拆分 `http`（`retryOnConnectionFailure(true)` 防空闲 keep-alive `EOFException`）与无全局 `callTimeout` 的 `wsHttp`；历史补页支持瞬态容错、指数退避与完整 RFC 9110 `Retry-After`；监听省电、动画缩放与通知划除事件并在服务销毁时完整反注册。 |
| 6. 真 HyperOS 4 柔光玻璃、层级与 UI/UX 升级 | `MainActivity.kt`、`GlassChromeOverlays.kt`、`MonitorBottomNavigation.kt`、`SoftGlassBackdrop.kt`、`OverviewComponents.kt`、`RunDetailScreen.kt`、`RunDetailModels.kt` 与 `MonitorDisclosure.kt`。`v0.9.1` 抽出 `resolveGlassPanelSpec(dark)`，浅色对齐 Miuix 官方导航栏管线设为 `shading = false` + `lightClearFrostedGlass`（14dp 模糊 + 2% `PlusDarker` + 25% `SoftLight`，无 `HardLight` 重白雾），绕开 `CommonMediumRegularLowLight` 的 ~78% `#E6E6E6` 灰白覆写，浅色选中滑块改为 9%（按压 16%）清透冰蓝；深色保持 `GlassMaterials.puredThinGlass(true)` + `shading = true`；继续将 `GlassShadows.Float` 隔离到 `ClipOp.Difference` 胶囊外差集层，弧外差集遮罩重绘同根坐标冷暖渐变（`withSaveLayer + DstIn` 羽化）；正文卡片 `0.75dp` 边框突出悬浮层；总览整合为主结论卡 + 5 枚筛选胶囊；详情页首屏呈现状态解释、工作上下文与新鲜度时间，上提实例关联与事件时间轴，技术标识默认折叠并按详情栈保存展开态。 |
| 7. 设置与 HyperOS | `SettingsScreen.kt`、`SettingsSections.kt`、`SettingsModels.kt`。在 100% 保留既有持久化键与默认值前提下，按用户决策重组为「连接与诊断 / 提醒 / 状态显示 / 外观」四组；预览条标注「App 内动效示意；顶部系统状态栏转场以 HyperOS 实际表现为准」；低频选项（胶囊文案、轮播间隔、HyperOS 4 三步核对、系统能力参数与样张入口）收进带当前值摘要的折叠区，1.3× 大字体下清晰可读。 |
| 8. 诊断二级页与测试 | 单 `LazyColumn` 直通顶部柔光渐变、结构化键值行、圆角等宽系统构建子块与布尔徽章、Live Updates 7 项状态（防拆词 `\u00A0`）与最近 120 条延迟日志。配备 230 项 Kotlin JVM 单测（15 套件）、Mac 模拟回放、520dpi Android 17 模拟器 12 图实拍初检及真实 Relay 联调。 |
| 9. `v0.10.0` 实时遥测与零权限配对 | `WireProtocol.kt`（`ignoreUnknownKeys` + `LenientEnumSerializer` + 嵌套深度 `<= 24` 防护）、`UsageSummaryCard.kt`（静态进度槽，无数据零占位，零 `rememberInfiniteTransition`）、`PairingUriParser.kt`（`agentmonitor://pair?v=1&...` 严格 HTTPS / 调试 `127.0.0.1` 白名单与域名确认草稿，不申请 `CAMERA` 权限），配合 Mac 侧 `collector/activity.py`、`collector/usage_probe.py`、`collector/liveness.py`、`collector/telemetry_loop.py`、`collector/pairing.py`、`collector/adapters/claude_hook.py` 与 `collector/hook_installer.py` 完成跨端只读闭环。 |

## 中继与客户端流程

- 中继由单个 Python 进程串行调用冻结的 `shared.protocol`。SQLite 保存已验证的唯一到达事件及接收时间，先提交整个批次，再按到达顺序归约并发布。启动时静默重放并从 `meta` 的版本上界继续。携带该数据库交接中继即可延续权威流。
- 采集器通过 `Authorization: Bearer` 投递事件。手机只持有 viewer Token。WebSocket 订阅仅接受请求头 `Authorization: Bearer <viewer-token>`，拒绝查询参数 `?token=` 和 collector 凭据。命令入口对两类有效凭据返回固定的 `403 READ_ONLY_V1`。
- 普通变化以首条有效变化起算，默认 10 秒合并。关键变化即时发布并取消挂起的普通窗口。中继每秒内检查一次链路状态，挂起普通窗口时随窗口发布。心跳默认在超过 90 秒后标为过期。工作状态、链路健康、数据时间是独立字段。
- 启动 Android 监控时先读 HTTP 权威快照，再取历史页，以连续覆盖的游标建立 WebSocket。订阅带权威 ID 和游标时，中继可连续发送多帧静默 `replay_events`，再用权威 `snapshot` 完成交接，之后推送实时变化。收到推送或 30 秒无推送时通过 HTTP 增量补时间线，以覆盖只留痕的事件。内存最多保留最近 300 条。
- 断线或同步中保留最后快照。快照与接收时间缓存在应用私有存储，重新打开时可展示。应用凭据与缓存位于私有 SharedPreferences，已关闭应用备份。切换地址或 Token 会开启新的本地视图。系统强制结束进程后，由用户回到设置重新开启监控。
- 手机仅向配置的同一 HTTPS 源发起读取。调试包另允许 `http://127.0.0.1`，供 USB `adb reverse`。面向 Wi-Fi / 移动网的测试使用可路由、受信任证书的 HTTPS/WSS 测试中继。WS 和 HTTP 共用请求头鉴权。

### P1-1B Android 客户端

| 审查项 | 客户端行为 |
| --- | --- |
| M3 · 入库与读缓存 | HTTP、WS、直接安装与原始 JSON 缓存恢复共用快照校验，检查 V1 常量、版本和游标、UTC 时间、ASCII ID、枚举及非负计数。项目、项目内任务和独立会话、run 及待处理五元组各自唯一。每个 run 必须在项目下的任务或独立会话中恰好出现一次。任务成员须匹配项目和已确认的任务，独立会话成员须匹配项目、会话且没有任务归属。每个待处理项须引用已有 run 并匹配其项目和会话，允许保留旧回合的未解决请求。总览沿用项目键和待处理五元组键，前缀区分类别。校验失败保留已安装的整份快照和原 `received_at`。冷启动时若缓存损坏，应用清除损坏缓存并记录诊断。 |
| M4 · 权威与旧库恢复 | 同权威的 HTTP 基线或 WS 初始权威快照出现版本回退、游标回退或等版本内容冲突时，客户端进入 `UNSYNCED` 并记住重建要求。初始帧内外的权威或游标不符、初始游标与回放约定的库尾不符，也会触发重建。下一次 HTTP 确认即使给出更高版本，也要原子替换基线和接收时间，清空时间线与历史游标，再读取尾页并订阅。换权威（含旧缓存缺 ID）也显式重建，同时清除提醒去重记录。同权威重建保留提醒记录。普通实时旧帧、等版帧继续丢弃。分页或 WS 发出显式重置信号时结束旧订阅，由 HTTP 重新确认。 |
| M5 · 历史分页 | 冷启动取 `tail=true&limit=100` 并校验整页。若尾页从首次 HTTP 基线游标的下一条或更早位置开始，直接从页末订阅。例如首次基线为 10、尾页为 1–25，则从 25 订阅。尾页前有缺口时，分别保留连续游标与已缓存的尾页区间。空库记 0。常规正向分页携带权威 ID 与 `after_cursor`，按 `has_more` 续页，每轮最多 16 页，只有整页成功合并才推进。历史、连续游标和交接进度在本次服务会话内跨连接重试保留。 |
| M7 · HTTP 到 WS 交接 | 首次 HTTP 基线安装成功即在服务会话内记录交接起点。若起点为 10、首次读取尾页失败，重试时 HTTP 已到 130，尾页为 31–130，仍从 10 订阅。WS 首帧前断线仍从 10 重试，已收到 11–20 则从 20 重试。补齐至 30 时，连续历史与缓存尾页衔接至 130。每帧最多 100 条。当前订阅收完固定库尾的连续回放并收到匹配的初始权威快照后，才清除交接起点并进入 `CONNECTED`。显式重建或切换权威时改用新基线起点。HTTP 与 WS 重叠记录按游标去重升序合并，最多保留最近 300 条。历史补发全程静默，成功安装的实时关键更新才可触发去重提醒。 |

`SnapshotStoreTest.kt`（10 项）与 `WireProtocolAndSyncTest.kt`（18 项）共 28 项 Kotlin JVM 单测已通过真实 Gradle 8.11.1 / Temurin JDK 17 执行全部通过（0 跳过、0 失败），覆盖漏列 run 的三条入口、初始权威快照冲突后重建、首次尾页读取失败及 WS 回放中断等回归用例；`:app:assembleDebug` 一次构建通过并生成可安装的 Debug APK；Python 自检通过 Android 静态结构检查和八套中继 HTTP/WS 回环夹具。真实网络重连、系统通知、桌面小组件与小米 17 Pro / HyperOS 4 真机表现仍为**未开始（待真机实测）**。

### API 快速对接

| 入口 | 请求与返回 |
| --- | --- |
| `POST /api/v1/events` | 单事件或非空 `{"events":[...]}`。成功返回 `results`，按请求顺序给出 `ApplyResult`。非法批次整体拒绝。 |
| `POST /api/v1/heartbeat` | 接收标准心跳，或用 `event_id`、`producer_id`、`producer_epoch`、`seq`、`observed_at` 和可选 `is_replay` 封装心跳。 |
| `GET /api/v1/snapshot` | 直接返回完整 `MonitorSnapshot`。 |
| `GET /api/v1/events` | 冷启动取尾页，后续取正向页。响应含 `authority_id`、`events`、`cursor_seq`、`page_last_cursor`、`has_more`、`cursor_valid`、`reset_required`。库尾和页末游标分别使用。 |
| `WS /ws/v1/stream` | 支持 `after_cursor` 和 `authority_id`。实时帧为 `snapshot_update` 或 `critical_update`，携带快照和广播时间，关键帧另有 `alert_event` 和中继接收时间。 |
| `GET /healthz` | 匿名请求返回最小存活体 `{"status":"ok","read_only":true}`（异常恢复期返回 `503`）；携带有效 Bearer 鉴权头时返回完整权威 ID、版本、游标、链路与 Mac 最后心跳时间。 |

### Android 前台服务和实际可见时间

P0 使用 `dataSync` 做用户显式开始的远程数据同步。Android 15+ 对后台运行的同类前台服务合计限制为每 24 小时 6 小时。服务在 `onTimeout` 记录日志并调用 `stopSelf()`。用户返回应用后可以再开启会话，通过退避重连和快照恢复衔接。Manifest 声明对应的前台服务权限和类型。[Android 15 前台服务限时](https://developer.android.com/develop/background-work/services/fgs/timeout)

普通通知以低重要性渠道和 `setSilent(true)` 更新，关键提醒使用独立渠道。系统通知权限、锁屏策略、字体和展开状态会影响实际可见。桌面组件会保留上次生成的画面及绝对时间。诊断里的「已提交」及「已请求」记录应用端动作时刻，真机实际可见时间从锁屏或桌面录屏核对。采样时对齐 Mac 和手机时钟，并使用新鲜事件。历史夹具的观察时间可用于语义验证，延迟预算使用下方新鲜样本。[Android 自定义通知布局](https://developer.android.com/develop/ui/views/notifications/custom-notification) · [Glance 更新](https://developer.android.com/develop/ui/compose/glance/glance-app-widget)

## Mac 中继与本地模拟

从工作树根目录执行。在两处终端分别设定相同的临时采集器 Token，viewer Token 使用独立值。以下 `PY` 指向已有项目虚拟环境。

```sh
PY=.venv/bin/python
export AGENT_MONITOR_COLLECTOR_TOKEN='<collector-token>'
export AGENT_MONITOR_VIEWER_TOKENS='<viewer-token>'
"$PY" -m relay serve --db relay/agent-monitor.sqlite --port 8765
```

```sh
"$PY" -m relay replay fixtures/events/parallel_projects.json
"$PY" scripts/android_test_harness.py --self-check
"$PY" scripts/android_test_harness.py --matrix
```

CLI 默认静默回放。需要验证事件原有实时告警资格时，可在空测试库和已连接的客户端上用 `relay replay --live`。夹具复用部分实例 ID，连续人工比较各场景时分别使用独立测试库。自检自动为每套夹具启动独立内存中继，通过真实回环 HTTP/WS 检查投影、静默重连、版本和时间统计。自检把普通窗口缩到 150 ms，并加入新鲜普通及关键样本测量本机回环延迟。

## 构建命令与真机实测

工程内已入库经官方 SHA-256 校验的 Gradle `9.9.3` Wrapper（`android/gradlew`）。在本机隔离工具链（项目内 `.tools/temurin-21` JDK 21、Android SDK Platform `37.2`、Build Tools `36.0.0` / `37.0.0`、`adb`）就绪后，配置临时 `JAVA_HOME`、`ANDROID_HOME` 与 `PATH` 即可从仓库根目录直接执行单测、Debug APK 构建与真机安装。

> **网络排障提示**：`android/settings.gradle.kts` 保持官方 `google()`、`mavenCentral()`、`gradlePluginPortal()` 默认源。若本机代理转发异常或直连 Maven Central / Gradle Plugin Portal 握手失败，可禁用失效代理并通过外部临时 `--init-script` 将 `repo.maven.apache.org` / `plugins.gradle.org` 重定向至可用镜像（例如阿里云 Maven/Gradle Plugin 镜像）；注意 Gradle 元数据缓存按仓库 URL 分键，使用 `--offline` 复跑时需保持与缓存一致的仓库映射。

```sh
export JAVA_HOME="/path/to/temurin-21"
export ANDROID_HOME="$HOME/Library/Android/sdk"
export ANDROID_SDK_ROOT="$ANDROID_HOME"
export PATH="$JAVA_HOME/bin:$ANDROID_HOME/platform-tools:$PATH"

./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug
adb devices -l
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
adb shell getprop ro.build.version.sdk
adb shell getprop ro.miui.ui.version.name
adb shell getprop ro.mi.os.version.name
adb shell getprop ro.build.display.id
adb reverse tcp:8765 tcp:8765
adb shell am start -n dev.agentmonitor/.MainActivity
```

1. 手机上进入设置，填 `http://127.0.0.1:8765` 和 viewer Token，测试连接后开启监控。允许通知，在 HyperOS 中核对两个通知渠道和锁屏权限，并将 Agent 状态小组件添加到桌面。诊断页的 HyperOS 属性若受系统限制，记录上述 `getprop` 与系统设置上的构建号。
2. 执行 `"$PY" scripts/android_test_harness.py --phone-demo`。脚本发送新鲜心跳和普通启动事件，默认 12 秒后发送审批请求，并打印源 UTC。分别做锁屏、桌面录屏和通知渠道验证。多轮延迟对照使用新鲜脚本事件。
3. 使用 `--matrix` 生成记录表，填写设备构建、权限、网络、时钟差、各场景结果和证据。移动网络切换使用真实可路由的 TLS 中继。进程回收、Doze 及 `dataSync` 超时分别测试，区分锁屏展示和前台通知提交记录。
4. 实测结束后可用 `adb reverse --remove tcp:8765` 移除本次 USB 转发。
