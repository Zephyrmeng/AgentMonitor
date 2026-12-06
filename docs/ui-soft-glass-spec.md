# Agent Monitor：HyperOS 4 柔光玻璃 UI 能力对照表、设计规范与决策记录（UI-P0-A）

- **合并日期**：2026-12-04（UTC+8）
- **需求来源**：用户增补 `Agent_Monitor_HyperOS4_UI_Addendum_2026-12-04.md` 与专项调研《HyperOS 4 柔光玻璃：官方资料与开发者社区专项调研》（增量合并至已完成 P0/P1-1 的项目主干，不替代既有功能基线）
- **说明**：本文档最初形成于 2026-12-04 的设计选型期，记录 HyperOS 4 柔光玻璃能力对照、社区 Miuix 方案选型与第 6 节的演进补充；最新的整体构建、模拟器与实体机验证范围以 [README.md](../README.md) 与 [docs/android-prototype.md](android-prototype.md) 为准。

---

## 1. 已合并需求与架构决策记录（ADR）

### 1.1 合并后的产品与 UI 约束

1. **视觉目标**：整体贴近 HyperOS 4「柔光玻璃」的轻透层次——柔和半透明、克制光影、高信息可读性；App 内页面、Android 桌面系统小组件、锁屏状态卡在配色、层级和状态语义上保持统一。
2. **既有功能与边界全部保持有效**：
   - 锁屏持续状态卡与 Android 桌面系统小组件均为必需；
   - 普通状态目标 10–30 秒更新，关键事件（审批、等待答复、失败、本轮结束、任务完成）尽快提醒；
   - 支持移动网络与断线恢复；
   - 第一版严格只读，不开放控制入口；
   - **零权限膨胀**：源码 `AndroidManifest.xml` 保持精确 5 项既有权限（`INTERNET`、`ACCESS_NETWORK_STATE`、`POST_NOTIFICATIONS`、`FOREGROUND_SERVICE`、`FOREGROUND_SERVICE_DATA_SYNC`），合入 Jetpack WorkManager / AndroidX Core 后的 Debug APK 权限集与基线主干完全一致（增量 0），不申请读取桌面壁纸等无关权限。
3. **口径底线**：只有检索到小米公开接口、满足接入条件并在真机验证后，才能标注为「HyperOS 原生材质」。截至 2026-12-04，小米公开开发文档中心、公告、资源下载及活动入口均未发现面向普通第三方 App 公开发布的通用柔光玻璃 SDK；因此 App 内柔光层严格定性为 **应用自绘相近效果**，桌面 Widget 严格定性为 **标准 Glance/RemoteViews 静态近似 + 系统宿主容器裁切**，锁屏通知严格定性为 **标准 Android 通知内容 + HyperOS SystemUI 外部材质**。若后续任何方案主张普通第三方 APK 可直接接入原生 MiGlass，必须先提供**自身包名、普通应用权限、无 Root / Hook、明确目标 ROM 版本**的可复现证据。

### 1.2 关键技术决策

| 决策项 | 采纳方案 | 理由与边界 |
|---|---|---|
| App 内柔光玻璃渲染（当前基线） | **零新增第三方依赖**：使用现有 `compose-bom:2025.04.01`（APK 实测解析 Compose UI `1.8.0`）官方 `rememberGraphicsLayer()` + Android 12（API 31+）`RenderEffect.createBlurEffect(..., Shader.TileMode.CLAMP)` 实现背景层与前景层物理分离 | 避免 `Modifier.blur` 连同文字一起模糊；静止/后台不触发额外重绘；不升级整套工具链；将渲染实现封装在 `SoftGlassBackdrop` 抽象边界后，保留未来替换为官方 AGSL / 社区库 / 已验证原生后端的能力 |
| 第三方材质库与 Miuix OS4 玻璃移植评估 | **已完成全量 8 版本 Maven/AAR/字节码实测：主工程 `android/` 暂不直接引入 `top.yukonga.miuix.kmp:miuix-glass` 二进制依赖**（见第 2.2 与 2.3 节实证） | 全量已发布的 `miuix-glass-android`（`0.9.5-beta01` 至 `0.9.5-rc04`）均需 **Java 21 字节码（major 65）、Kotlin 2.4.21/2.5.0、`minCompileSdk = 37.2`、Gradle 9.9.1–9.9.3 与传递依赖 `miuix-blur`（`minSdk = 33`）**，与主工程现有 Temurin JDK 17 / Kotlin 2.1.20 / `compileSdk = 35` / `minSdk = 26` / Gradle 8.11.1 存在 5 重硬冲突；保留两条零污染后续候选路径（见 2.4 节） |
| 锁屏状态卡形态 | 由手写 `DecoratedCustomViewStyle` + 固定 `12sp` `RemoteViews` **迁移至标准通知模板 `NotificationCompat.InboxStyle`** | 让 HyperOS 4 SystemUI 完整接管锁屏通知外部玻璃容器、深浅色与无障碍字体缩放，遵守目标 API 31+ 通知模板规范与小米 `smallIcon` 合规要求 |
| 桌面系统小组件 | 沿用 `androidx.glance:glance-appwidget:1.1.1`，改用 Android 原生 `values/` + `values-night/`、`drawable/` + `drawable-night/` 静态资源适配浅/深色与柔光/低效果两套底图，并补齐点击跳转 `MainActivity` | 符合小米小部件文档「使用资源限定符静态适配深色模式」要求；保留 `updatePeriodMillis = 0`（事件驱动刷新，不增加高频唤醒） |
| 样张演示隔离 | 增加独立只读内存 **样张演练模式（SamplePreview）**，与真实 `SnapshotStore` 持久化缓存物理隔离 | 装包后无需先配公网中继即可在小米 17 Pro 上一键对比浅/深色、柔光/低效果、运行/待处理/失联过期三组状态，并同步推送至桌面 Widget 与标准锁屏通知；切回实时数据或启动监控时零污染 |

---

## 2. 三处展示位置的能力与实现对照表

### 2.1 App 内页面、桌面 Widget、锁屏状态卡能力矩阵

| 展示位置 | 材质归属分类 | 实际调用的公开接口与机制 | 官方依据 | 当前已实现 / 拟实现方式 | 能力限制与真机待验点 | 不支持 / 低效果时的静态降级 | 当前验证状态 |
|---|---|---|---|---|---|---|---|
| **App 内：导航栏、筛选条、浮层/样张控制条（Tier 1）** | **应用自绘相近效果**（非 HyperOS 原生 SDK） | Compose 1.7 `rememberGraphicsLayer()` 捕获下层内容 + Android API 31+ `android.graphics.RenderEffect.createBlurEffect`（`TileMode.CLAMP`）仅模糊独立背景绘制层；前景文本/图标独立渲染在上层。另监听 API 31+ `WindowManager.isCrossWindowBlurEnabled`、`PowerManager.isPowerSaveMode`、`Settings.Global.ANIMATOR_DURATION_SCALE` 作为系统降级信号 | S1（视觉参考）、S7（Compose Blur 边界）、S8（Window Blurs 系统能力信号）、S11（AGSL 仅限应用图形，暂不启用） | 底层柔和低饱和氛围底色 + 滚动内容记录入 `GraphicsLayer` → 仅对导航/筛选条后方裁剪区域模糊并叠加轻半透明 tint、1dp 边缘高光描边、轻阴影；前景文字与图标 100% 清晰无模糊 | 仅模糊应用自身内容，不采样系统桌面壁纸；小米 17 Pro 真实帧耗时、滚动流畅度与系统字体放大表现待真机测 | 切换为高不透明度清晰底色（浅色 `94%` / 深色 `92%`）+ 清晰 `1dp` 边界线 + 同等圆角/间距/状态语义，**零 `RenderEffect` 模糊开销** | 设计完成；代码与构建见 `UI-P0-B`；**真机待测** |
| **App 内：任务卡与状态摘要卡（Tier 2）** | **应用自绘轻材质表面**（克制半透明、不做重复高斯模糊） | 标准 Compose `Surface` / `Brush` 轻透填充 + 细边缘高光描边 + 克制阴影 | S1、S7 | 列表任务卡与顶部摘要卡采用较高可读性底色（浅色 `84%–88%`、深色 `78%–84%`），避免列表内多层透明模糊叠加；详情页与长文本进一步提高底色不透明度 | 连续长列表滚动下与玻璃顶栏重叠时的对比度需在真机浅/深色下实测确认 | 提升至 `96%` 实底卡片，保留原圆角、描边与所有非纯色状态标签 | 设计完成；代码与构建见 `UI-P0-B`；**真机待测** |
| **Android 桌面系统小组件（4×3 Widget）** | **标准 Glance/RemoteViews 静态近似 + 系统宿主容器裁切**（非实时 shader） | `androidx.glance:glance-appwidget:1.1.1`（底层为 `RemoteViews`）；通过 `ColorProvider(R.color.*)` 与 `ImageProvider(R.drawable.*)` 绑定 `values/`、`values-night/`、`drawable/`、`drawable-night/` 资源；`actionStartActivity<MainActivity>()` 整卡可点击；`updatePeriodMillis="0"` 由监控服务事件驱动 `updateAll` | S3（HyperOS 小部件设计规范：MiSans/深浅色/圆角）、S4（小部件技术规范：静态资源适配深色、曝光刷新与宿主关系）、S9（Glance 基于 RemoteViews，不支持 Compose UI `Modifier.blur` 或实时 shader） | 提供 `widget_glass_bg.xml`（柔和半透明分层渐变 + 1dp 细高光描边 + `24dp` 圆角）与 `widget_low_fx_bg.xml`（高不透明度清晰底图）两套日夜资源；主 App 外观偏好切换低效果时同步刷新 Widget 背景资源 | 桌面宿主决定实际圆角裁切、是否提供额外模糊、以及壁纸反差；透明底色不等于真实背景模糊；小米桌面「曝光刷新」策略与 10–30 秒可见延迟需真机实测 | 自动或手动切换至 `widget_low_fx_bg` 高不透明度日/夜底图，保持同样 `4×3` 信息结构、状态符号与绝对时间 | 设计完成；代码与构建见 `UI-P0-B`；**真机待测** |
| **锁屏持续状态卡 & 关键提醒通知** | **系统负责的外部材质（HyperOS SystemUI） + 应用标准通知内容** | 持续状态卡采用 `NotificationCompat.InboxStyle` + 合规白色矢量 `setSmallIcon(R.drawable.ic_agent_monitor)` + `VISIBILITY_PUBLIC` + `IMPORTANCE_LOW` 静默常驻 + `setColor` 语义强调色；关键提醒保持 `IMPORTANCE_HIGH` + `BigTextStyle` + `VISIBILITY_PRIVATE` + 持久去重 | S5（小米通知小图标合规规范：缺失 `smallIcon` 可能被系统重构前台服务通知）、S10（Android target API 31+ 通知系统装饰与标准模板规范） | 折叠态清晰展示待处理/链路状态与两个绝对时间；展开态按行展示计数、优先待处理与代表性运行/失败/结束条目，完全交由系统字体与系统浅/深色锁屏玻璃容器渲染 | 锁屏外框模糊程度、折叠截断宽度、浅/深色壁纸下的文字对比度均由 HyperOS 4 SystemUI 决定，必须真机核验 | 标准通知本身即系统原生最低开销形态；开启低效果模式不改变通知语义、不减损时间与待处理信息 | 设计完成；代码与构建见 `UI-P0-B`；**真机待测** |
| **超级岛 / 息屏显示（可选）** | **厂商专属模板能力（未启用）** | 需小米焦点通知 / MiPush 通道、模板库配置及 `channel_id` 审核（S6） | S6（超级岛展开态规范，更新于公开文档中心，属受限模板而非自由玻璃容器） | 本轮不接入，保持产品需求中的「可选扩展」定位 | 需另行核实第三方个人/开发包申请门槛与审核条件 | 始终以标准锁屏通知卡 + 桌面 Widget 作为主路径 | 未开始（可选，不阻塞主链路） |

### 2.2 第三方材质库与 Miuix OS4 玻璃工具链兼容实测（2026-12-04 一手核查）

针对专项调研列为 App 内优先原型候选的社区 **`compose-miuix-ui/miuix`**（含 PR #423 OS4 玻璃 AGSL 移植及 `glass` / `material` / `blur` 指南），主控直接读取 Maven 仓库中 `top.yukonga.miuix.kmp:miuix-glass-android` 全量 **8 个发布版本**（`0.9.5-beta01` 至 `0.9.5-rc04`）与 `miuix-blur-android`（14 个版本）、`miuix-material-android` 的 `.module`、`.pom`、`.aar` 内 `AndroidManifest.xml`、`aar-metadata.properties` 及 `javap -v` 字节码，得出以下实测对照：

| 兼容维度 | 主工程 `android/` 现状（本机已就绪） | `miuix-glass-android` 全量已发布版本实测（`0.9.5-beta01` ~ `0.9.5-rc04`） | 实测结论 |
|---|---|---|---|
| **Java 字节码版本** | Temurin **JDK 17**（`major version 61`，`jvmToolchain(17)`） | `javap -v` 实测 `0.9.5-beta01` 与 `0.9.5-rc04` 均为 **`major version 65`（Java 21）** | **硬不兼容**：本机 JDK 17 无法编译消费 Java 21 字节码 |
| **Kotlin 元数据版本** | Kotlin **`2.1.20`**（`mv=[2,1,0]`） | `0.9.5-beta01`~`rc03` 为 `kotlin-stdlib:2.4.21`（`mv=[2,4,0]`）；`0.9.5-rc04` 为 `kotlin-stdlib:2.5.0`（`mv=[2,5,0]`） | **硬不兼容**：Kotlin 2.1.20 编译器拒绝高 3–4 个次版本的元数据 |
| **Android `compileSdk`** | **`compileSdk = 35`**（本机已装 SDK 35 + Build Tools 35.0.0） | AAR 内 `aar-metadata.properties` 硬声明 **`minCompileSdk = 37`、`minCompileMinorSdk = 2`** | **硬不兼容**：`:app:checkDebugAarMetadata` 直接阻断构建，且本机无 SDK 37 |
| **传递依赖 `minSdk`** | **`minSdk = 26`** | `miuix-glass-android` 自身 `minSdk = 24`，但其必选传递依赖 `miuix-blur-android` 的 `AndroidManifest.xml` 硬声明 **`minSdkVersion = 33`** | **Manifest 合并冲突**：在 `minSdk = 26` 下直接报错（且指南不建议盲目用 `tools:overrideLibrary` 掩盖） |
| **Gradle / Compose 运行时** | Gradle **`8.11.1`** + AGP **`8.9.2`** + AndroidX Compose BOM `2025.04.01`（Compose UI `1.8.0`） | 由 Gradle **`9.9.1`–`9.9.3`** 发布，强依赖 `org.jetbrains.compose.foundation:foundation:1.12.2`–`1.13.0`、`miuix-ui`、`androidx.navigationevent:navigationevent-compose:1.2.0`、`org.jetbrains.androidx.lifecycle:lifecycle-runtime:2.11.0` | **整套生态强制升级**：直接合入主工程将迫使全工具链升级（JDK 21 + SDK 37.2 + Gradle 9.9 + AGP 9 + Kotlin 2.4/2.5 + CMP），违背「避免直接按上游最新版升级整套工具链」约束 |

| 候选库 | 来源与性质 | 许可证与合规备注 | 当前项目结论 |
|---|---|---|---|
| **`compose-miuix-ui/miuix`**（`miuix-glass` / `miuix-blur` / `miuix-material`） | 社区开源项目（GitHub `compose-miuix-ui/miuix`，**非小米官方 SDK**） | POM 声明 **Apache-2.0**；PR #423 描述对源系统 `GlassToken`/`MaterialToken` 做了 AGSL 移植，正式复用其着色器代码前仍需单独完成来源与授权范围审查 | **主工程不直接接入其预编译二进制**（因 5 项硬性工具链不兼容）；保留为**独立沙箱原型候选**（见 2.4 节） |
| **`chrisbanes/haze`** | 社区开源项目（GitHub `chrisbanes/haze`） | Apache-2.0 | 底层同样基于 Compose `GraphicsLayer` + Android API 31+ `RenderEffect`；作为主工程二阶段按需替换备选 |

### 2.3 社区原生 MiGlass / Cockpit 线索与证据边界

| 社区线索 | 公开事实 | 对 Agent Monitor 的边界定位 |
|---|---|---|
| **OS4Theme** / **WeType_UI_Enhanced** / **HyperModifier（`SHADE_CARD_GLASS.md`）** | 记录了 `View.setMiGlass(float[])`、`setMiGlassBlurRadius` 及 SystemUI 通知/控制中心共享采样容器等研究，但均运行于 LSPosed / LibXposed / Xposed Hook 模块环境 | **仅保留为系统材质机理研究线索**；严禁将 Hook 环境当作小米官方公开 SDK，也不把 Root/Hook 设为本项目安装前提 |
| **Xiaomi Cockpit** | 用户指南宣称支持 HyperOS 4 Native Glass 与自绘切换，但公开仓库注明 Android App 源码私有不可见 | **保留为未核验线索**，不替其背书、不武断判定真伪；任何主张普通 App 可原生接入的方案，均须先提供 **自身包名 + 普通应用权限 + 无 Root/Hook + 目标 ROM 版本** 的最小可复现实验证据 |
| **椒盐音乐（SaltPlayerSource #2134）** | 开发者指出特定投屏媒体界面由小米系统侧绘制 | 印证「判断材质归属必须先确认界面由谁绘制」：App 内归应用、Widget 归桌面宿主与 RemoteViews、锁屏卡外框归 HyperOS SystemUI |

### 2.4 推荐演进路线（保留替换边界、不升级主工程工具链）

1. **当前立即可真机验证（推荐主路径）**：保持主工程稳定工具链（JDK 17 / Gradle 8.11.1 / AGP 8.9.2 / Kotlin 2.1.20 / SDK 35 / `minSdk = 26`），交付已完成编译与独立审查的 `UI-P0-B` 柔光玻璃样张（App 内 Compose `GraphicsLayer` + API 31+ `RenderEffect` 物理分层 + 4×3 Glance 小组件 + 标准 `InboxStyle` 锁屏卡），先在小米 17 Pro 拿到真实浅深色、滚动流畅度、低效果降级与 `dumpsys gfxinfo` 基线。
2. **可选原型 A（同工具链洁净 AGSL 增强）**：当前 `compileSdk = 35` 已原生提供 Android 13+ 官方 `android.graphics.RuntimeShader`（AGSL）与 `RenderEffect.createRuntimeShaderEffect`。若真机基线验证后希望进一步贴近 OS4 轻折射与边缘光效，可在 `SoftGlassBackdrop` 抽象后新增独立的自研 AGSL 后端（API 33+ 启用，API 31–32 回退 `RenderEffect.createBlurEffect`，低效果回退高不透明度实底），**无需升级工具链、无第三方实验库耦合、无许可证争议**。
3. **可选原型 B（独立沙箱验证 Miuix `0.9.5-rc04` 原包）**：如希望在小米 17 Pro 上亲眼对比 Miuix 社区原包效果，需另建与主工程 `android/` 完全隔离的演示子工程（如 `prototypes/miuix-glass-demo`），并在本机额外安装 **JDK 21** 与 **Android SDK 37.2**（经用户确认后再执行，不污染主工程工具链）。

---

## 3. 项目级柔光玻璃样式规范（设计 Token）

> 以下参数均为 Agent Monitor 项目级设计规范（写入 `SoftGlassTheme.kt` 与 `res/values*/colors.xml`），**不冒充小米官方给定数值**；后续依据小米 17 Pro 真机截图与可读性反馈微调。

### 3.1 颜色体系（浅色 / 深色成套）

| Token 角色 | 浅色模式（Light） | 深色模式（Dark） | 用途 |
|---|---|---|---|
| `canvasBase` | `#EEF3FA` | `#0C121C` | 页面底层平静底色 |
| `canvasGlowPrimary` | `#D7E6FF`（48% α） | `#1D3559`（42% α） | 底层柔和冷光晕（静态，无动画） |
| `canvasGlowWarm` | `#FCE8D5`（36% α） | `#3D281A`（28% α） | 底层柔和暖光晕（仅作微弱环境色彩，不抢前景） |
| `glassNavFill`（Tier 1 普通） | `#FFFFFF` @ 68% | `#1B2433` @ 64% | 导航条、筛选胶囊、样张控制条半透明底色（叠加在独立模糊背景层上） |
| `glassNavFillLowFx`（Tier 1 低效果） | `#F7FAFF` @ 96% | `#18202D` @ 96% | 低效果高不透明度导航与筛选底色 |
| `cardFill`（Tier 2 普通） | `#FFFFFF` @ 84% | `#182130` @ 80% | 任务卡与摘要卡清晰表面（不做列表内多层模糊叠加） |
| `cardFillLowFx`（Tier 2 低效果） | `#FFFFFF` @ 98% | `#161E2B` @ 98% | 低效果实底任务卡 |
| `cardElevatedFill` | `#FFFFFF` @ 90% | `#1E293B` @ 88% | 置顶待处理卡与详情长文本容器 |
| `glassBorderHighlight` | `#FFFFFF` @ 85% → `#CBD8EB` @ 45% | `#FFFFFF` @ 22% → `#FFFFFF` @ 6% | 柔光玻璃顶部/四周 `1dp` 轻边缘高光 |
| `dividerSubtle` | `#16243A` @ 10% | `#E8F0FF` @ 10% | 卡片内极轻分隔线 |
| `textPrimary` | `#121C2D` | `#F1F5FC` | 主标题、实例别名、核心数字 |
| `textSecondary` | `#46566E` | `#A9B8CF` | 时间戳、项目/任务归属、来源说明 |
| `textTertiary` | `#69788F` | `#7E8FA8` | 次要标注、占位符 |

### 3.2 五类状态语义（非纯色表达：符号 + 明确中文标签 + 克制语义色）

| 状态类别 | 语义图标/符号 | 固定中文标签 | 浅色强调色 / 柔底 | 深色强调色 / 柔底 | 表达要求 |
|---|---|---|---|---|---|
| **运行中** | `●` / 运行矢量图标 | `运行中` | `#1A66E5` / `#E4EEFF` | `#6EA8FF` / `#1B3154` | 克制蓝色，显示当前实例与来源 |
| **需要处理（待审批 / 等待答复）** | `▲` / 警告矢量图标 | `待审批` / `等待答复` | `#C86400` / `#FFF0DC` | `#FFB35C` / `#422A12` | 最高优先级置顶，暖琥珀色强调 + 明确文字 |
| **明确失败** | `✕` / 错误矢量图标 | `失败` | `#C93636` / `#FFE6E6` | `#FF7D7D` / `#471C20` | 错误图标 + 清楚状态与错误分类，绝不只靠红色 |
| **本轮结束 / 任务完成** | `✓` / 完成矢量图标 | `本轮已结束` / `任务已完成` | `#1E7A52` / `#E2F6EC` | `#5ED39F` / `#15392A` | 按真实事件区分「本轮已结束」与「任务已完成」，不以绿色代替业务验收 |
| **失联 / 数据过期 / 尚未同步** | `○` / 离线矢量图标 | `Mac 心跳已过期` / `中继已断开，显示上次状态` / `尚未同步` | `#5B687A` / `#EAEFF5` | `#A5B2C4` / `#242D3B` | **顶部明显状态提示 + 保留最后已知状态与绝对「数据截至」时间，绝不伪装实时运行** |

### 3.3 材质层级、形状、字阶、间距与动效红线

- **材质层级**：
  - `Tier 1（导航 / 筛选 / 弹层）`：API 31+ 开启模糊半径 `18.dp`（仅作用于独立背景 `GraphicsLayer`，`TileMode.CLAMP`）+ 半透明玻璃 tint + `1dp` 边缘高光描边 + `4dp` 轻阴影；低效果/API<31 降级为高不透明度清晰底。
  - `Tier 2（任务卡 / 状态摘要卡）`：轻半透明清晰表面 + `1dp` 细描边 + 轻阴影，不做二次 backdrop blur；长文本详情区以纯读优先。
  - `Tier 3（低效果样式）`：自动响应以下任一条件，也可由用户在设置或样张条手动开关：
    1. `Build.VERSION.SDK_INT < 31`；
    2. 系统省电模式开启（`PowerManager.isPowerSaveMode`）；
    3. 系统动画缩放为 `0`（`Settings.Global.ANIMATOR_DURATION_SCALE == 0f`）；
    4. API 31+ 系统报告跨窗口模糊关闭（`WindowManager.isCrossWindowBlurEnabled == false`）且处于「自动」效果模式。
- **形状与嵌套圆角**：
  - 顶部/底部胶囊导航与筛选芯片：`999.dp`（全圆角胶囊）；
  - 摘要大卡与项目分组外卡 / 桌面 Widget：`24.dp`；
  - 嵌套任务卡与待处理卡：`18.dp`；
  - 状态标签徽章与小按钮：`12.dp`。
- **字体与无障碍**：
  - 默认跟随系统字体（HyperOS 设备自动使用系统 MiSans），不强制打包覆盖字体；
  - 全部使用 `sp` 跟随系统字体放大（测试放大 1.3x+ 仍不重叠、关键数字不裁切）；
  - 时间与计数使用 `fontFeatureSettings = "tnum"` 等宽数字对齐；
  - 窄宽单行（锁屏折叠态、桌面 Widget）使用紧凑绝对时间格式（如 `12-04 18:00:05`，完整保留月日与时分秒且显著降低截断风险），详情与诊断仍保留完整 `yyyy-MM-dd HH:mm:ss z`。
- **间距与安全区**：
  - 页面水平边距 `16.dp`，卡片内距 `16.dp`，模块间距 `12.dp`，条目间距 `8–10.dp`；
  - `MainActivity` 启用 `enableEdgeToEdge()`，通过 `WindowInsets` 正确避让顶部状态栏与底部手势指示条。
- **动效与能耗红线**：
  - 交互反馈（按压缩放 `0.985f`、筛选选中背景切换、卡片展开）严格限定在 `140–220ms`，仅由用户输入或真实快照变更触发；
  - **禁止**在任何页面使用无限循环动画（`rememberInfiniteTransition` 等）；
  - 页面静止、退后台或锁屏后 **零装饰渲染**；Widget 保持 `updatePeriodMillis = 0` 事件驱动。

---

## 4. 方案 B 与三端 UI 最终对齐决策及 P2-UI 落地（2026-12-04 真机实拍后拍板）

> 基于小米 17 Pro（`25098PN5AC` / Android 17 / API 37 / HyperOS 4.0 `OS4.0` / `V816` / `CP2A.260605.016`）真机并排实拍与同机 `dumpsys gfxinfo` 对照（第一版卡顿率 `0.53%`、`P95 12ms`；Miuix `0.9.5-rc04` 卡顿率 `0.56%`、`P95 14ms`、静止 3 秒 `0` 帧，浅深双色柔光玻璃质感显著胜出），用户正式拍板以下全端设计并已完成 `P2-UI` 实现与三轮独立审查签收（合入主干 `34ecb2f`）：

1. **主 App 内部页面（方案 B）**：
   - 主工程 `android/` 切换至已实测通过的隔离工具链：**项目内隔离 Temurin JDK 21（`.tools/temurin-21`）+ Gradle `9.9.3` + AGP `9.5.3`（built-in Kotlin）+ Kotlin `2.5.0` + `compileSdk 37.2` + `minSdk 33` + `targetSdk 37`**，接入社区库 **`top.yukonga.miuix.kmp:miuix-{ui,glass,blur,material}:0.9.5-rc04`**（Apache-2.0，锁定版本，明确标明为社区库而非小米官方 SDK）；
   - App 内 4 个页面（总览、详情、设置、诊断）统一采用 Miuix OS4 玻璃语言（默认开启；低效果保留在设置页作为系统省电或无 `RuntimeShader` 兜底）；`layerBackdrop` 严格仅挂在纯背景画布 `SoftGlassAmbientCanvas` 上，与页面内容及浮层彻底隔离，并保留 `.safeDrawingPadding()` 避免状态栏穿帮与 `Modifier.shadow` 脏边；
   - 新增正式彩色自适应应用图标（偏好 A：柔和科技蓝渐变圆角底 + 居中白色极简脉冲/终端折线，`mipmap-anydpi-v26/ic_launcher.xml`），同时保留纯白 `ic_agent_monitor` 专作合规通知 `smallIcon`，且常驻状态卡不重复设置 `setLargeIcon`。
2. **桌面系统小组件（Glance 双尺寸 + 可调透明度 + 可选数字概览）**：
   - **1C 双独立小组件**：分别提供 **4×2 紧凑状态卡（`AgentCompactGlanceWidget`）** 与 **4×3 任务看板（`AgentStatusGlanceWidget`）**，针对不同网格高度分别排布 UI（消除 4×3 中下部留白），按首次 `getGlanceIds` 逐实例提交刷新；
   - **2C 背景通透度可切换**：设置页提供「小组件背景：通透 / 清晰」两套日夜静态资源切换；经实测色值与 alpha 合成校验，在浅/深模式 × 纯黑/纯白壁纸 4 组极端组合下，通透（最低 `4.69:1`）、清晰（最低 `7.34:1`）、低效果（最低 `8.77:1`）及 App 浅色待处理徽章（`5.87:1`）全部达 WCAG >= 4.5:1，系统省电模式优先降级为低效果并在运行期监听省电广播同步双刷；
   - **时间与概览**：小组件底部时间统一精简至小时和分钟（基于设备本地当日日期判断同日：`截至 HH:mm · Mac HH:mm`，跨日补 `MM-dd HH:mm`，不显示秒数）；设置页提供「小组件显示运行/失败/结束概览」开关，关闭时将空间全部让给具体任务条目。
3. **状态栏与锁屏常驻通知卡 + 分级关键提醒**：
   - **常驻状态卡**：采用 Android 标准 **`BigTextStyle`**（兼容 Android 16/17 Live Updates 晋升资格，同时完整支持多行展开与 HyperOS 4 原生柔光玻璃外框）：
     - 折叠态：标题为最紧急摘要（如 `待处理 2 · 运行 1 · 失败 1`），正文为基于设备当日判断的防截断双时间，`subText` 为链路状态；
     - 展开态：计数 + 最多 2 条独立成行的待处理 + 运行/失败/最近结束代表项各自独立成行，不拼行截断；
   - **关键提醒分级**：`待审批`、`等待答复`、`明确失败` 始终走高优先级强提醒渠道（`monitor_critical`）；`本轮结束` 与 `任务完成` 拆分为独立可配置项，各自支持「强提醒 / 静默通知 / 关闭」（默认「静默通知」减少高频打扰，走 `monitor_outcomes_silent` 渠道）。
4. **Android 17 原生 Live Updates / 超级岛探索（路径 1 优先）**：
   - `AndroidManifest.xml` 增加标准官方权限 `android.permission.POST_PROMOTED_NOTIFICATIONS`（源码 Manifest 由 5 项调整为 6 项，同步更新静态检查脚本）；
   - 按 `platforms/android-37.2/data/api-versions.xml` 精确门控（`LiveUpdatePromotionCompat`）：API 33–35 跳过晋升与 `SDK_INT_FULL`；API 36.0 写入 `"android.requestPromotedOngoing"=true` extra 并调用 `setShortCriticalText`；API 36.1（`Build.VERSION_CODES_FULL.BAKLAVA_1`）及 API 37+ 调用公开 `setRequestPromotedOngoing(true)` + `setShortCriticalText(...)`；
   - 设置页与诊断页提供 `canPostPromotedNotifications()` / `hasPromotableCharacteristics()` / `FLAG_PROMOTED_ONGOING` 实时诊断与一键跳转 `Settings.ACTION_APP_NOTIFICATION_PROMOTION_SETTINGS`（无专用页时回退至普通通知设置）；
   - **触发时机选项**：`3A 全程常驻`（含链路状态）、`3B 运行或待处理时`（不含无快照零计数仅同步中）、`3C 仅待处理或失败时`（不含无快照零计数仅同步中）、`关闭`；
   - **胶囊文案与划除语义**：`多态轮播（默认）`（仅当存在 >= 2 项非零状态如 `待批 N` / `等答复 N` / `运行 N` / `失败 N` / `失联` 且屏幕亮起非省电时，每 5 秒受控轮播切换 `shortCriticalText`；息屏/省电自动停转定格首段）、`固定最高优先级计数`、`单任务优先来源/项目名`；真实常驻卡配置限定本包 `FLAG_IMMUTABLE` `deleteIntent`，用户划除后当次会话停止胶囊轮播与晋升请求并立刻补发普通 `BigTextStyle` 状态卡。

---

## 5. 全量验收证据与验证口径

严格区分各层验收状态，严禁以设计文档或编译通过代替真机视觉结论：

| 验收维度 | 目标要求 | 当前状态 | 真机实测记录方式 |
|---|---|---|---|
| 设计规范与能力表 | 完成三处能力对照表、Miuix 全量 8 版本工具链兼容实测、社区线索边界与方案 B 对齐规范 | **设计完成**（本文档） | — |
| 代码实现与构建（`P2-UI`） | Miuix `0.9.5-rc04` 4 页面迁移、偏好 A 彩色自适应图标、4×2/4×3 双小组件、分级提醒与 Android 17 Live Updates 引擎 | **代码实现 / 构建通过**（主干合并 `34ecb2f`，`app-debug.apk` `46,493,746` 字节，SHA-256 `bc5126f67ae952fc14be6144bdf9e31ba5b8cb12e1349372ae9eb53f95b92f57`） | 隔离 JDK 21 + `./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug` |
| 模拟 / 预览与 JVM 单测 | 覆盖 API 35/36.0/36.1/37 门控、`LiveUpdateTicker` 5 秒轮播与息屏/省电/停服生命周期、划除补发、4 组极端壁纸 WCAG 对比度、双小组件逐实例刷新、跨午夜设备本地日期、协议与快照校验 | **模拟 / JVM 单测通过（62/62）**（`LiveUpdateTest` 10 + `SnapshotStoreTest` 10 + `UiAppearanceAndSampleTest` 24 + `WireProtocolAndSyncTest` 18，0 skipped/0 failed） | JUnit XML 报告 + `scripts/android_test_harness.py --self-check` |
| 固定提交独立只读审查 | 检查 API 版本字节码门控、纯背景 `layerBackdrop` 隔离、WCAG 对比度复算、Ticker 生命周期与权限洁净度 | **独立审查通过**（`P2-UI` 与后续 `v0.10.x` 演进均经多轮只读审查闭环） | 见最新 Release 说明与验证表 |
| 模拟器效果 | — | **未开始 / 无本地 Emulator**（本机仅装 SDK 35/37.2 与 `adb`，无 AVD 镜像） | 若后续安装 AVD 再补充标注「模拟器截图」 |
| 小米 17 Pro / HyperOS 4：首轮方案对比（UI-P0-C） | 第一版 vs Miuix 沙箱并排截屏与同机 `dumpsys gfxinfo` 对比 | **真机已测（完成选型拍板）**（第一版 `0.53%` / P95 `12ms`；Miuix 沙箱 `0.56%` / P95 `14ms` / 静止 `0` 帧） | 已归档真机截屏与 `gfxinfo` |
| 小米 17 Pro / HyperOS 4：新版主 App（`0.2.0`） | 偏好 A 新图标、Miuix 浅/深色 4 页面、4×2 与 4×3 双小组件通透/清晰切换、锁屏 `BigTextStyle` 常驻折叠/展开、Live Updates 权限开启后的超级岛/胶囊落位与 5 秒轮播、同机 `dumpsys gfxinfo` | **待真机实测（准备无线装包）** | 无线 `adb` 截屏 + `dumpsys gfxinfo` + `dumpsys notification` |
| 功能回归 | 原有事件同步、游标恢复、关键提醒去重、V1 只读边界、Python 全仓测试与权限精确 6 项 | **模拟通过**（Android 198/198 + `android_test_harness --self-check` + Python 238/238 pytest；源码 Manifest 6 项、APK 9 项，仅增 `POST_PROMOTED_NOTIFICATIONS`） | 持续随主干回归 |

---

## 6. v0.4.0 – v0.7.0 柔光玻璃、双小组件与超级岛架构演进补充（2026-12-05）

经小米 17 Pro 真机上手 `v0.3.1` 反馈与本地 ARM64 Android 17 模拟器四轮迭代闭环，以上规格已演进并落定为 `v0.7.0`（`74cf5b8`，`versionCode=8`）：

1. **真全屏场景采样（`v0.4.0` → `v0.7.0`）**：
   - `MainActivity.kt` 改由唯一全屏 `Scene Box + layerBackdrop(backdrop)` 录制「冷暖双光晕环境画布 + 滚动列表内容」，使悬浮底栏（`MonitorBottomNavigation.kt`）与预览弹层（`PreviewOverlay.kt`）真正折射背后的列表色块与控件（如设置页蓝开关光晕），底栏仅做底部 `8dp` 封缝与 `4dp` 弧角外缝微羽化，不遮盖玻璃本体折射区；
   - 顶部采用实底状态栏安全区护航（alpha `1.0f`）+ 下沿 `24dp` 平滑羽化，彻底消除 Edge-to-Edge 滚入状态栏的文字叠影与硬切刀口。
2. **共享物理弹簧胶囊轨道（`SharedCapsuleTrack.kt`）**：
   - 统一底栏、2/3/4 项分段选择与弹层场景切换：单行用 `999.dp` 药丸、2×2 用精确同心圆角（外槽 `18.dp`、内缩 `4.dp`、内滑块 `14.dp`），文字颜色按滑块中心归一化接近度连续 `lerp`、首帧 `proximity` 零闪烁、同排满高可点击区，并支持底栏横滑手势与 `reduceMotion` 退化。
3. **双小组件自适应策略与双层玻璃资源（`v0.5.0` → `v0.7.0`）**：
   - 抽出 `WidgetLayoutPolicy.kt` 与 `MonitorRoute.kt`，通过双层 `<layer-list>` 日/夜资源（深色通透底衬 `#EA1D2939 → #EA141C29` 压住花壁纸杂斑）、动态高度与横向宽度预算（`250dp` 宽 + `2.0×` 字体下实例名仍保留 `>= 56dp`）、4×3 三枚语义圆角 KPI 瓷砖、4×2 底部居中语义色概览条、四状态全齐圆角左竖条与纵向左对齐实例名，消除中下部空洞并实现点击徽标直达关注页。
4. **Android 17 超级岛 5 行展开卡、加粗心电图标与五处一致口径（`v0.6.0` → `v0.7.0`）**：
   - 拆出 `StatusNotificationContent.kt` 严格收敛展开大卡为 5 行（首行双时间 + 最多 4 行去重实例、`StyleSpan(BOLD)` 状态词加粗、精炼副标 `Mac 在线`、统一「等 X 秒」等待前缀）；重写 `ic_agent_monitor.xml` 为无外框 `2.8px` 加粗心电脉冲折线，在 `14dp` 状态栏清晰锐利；`effectiveSnapshotCounts` 统一胶囊触发、胶囊芯片、通知标题、通知展开行与小组件徽标五处口径；新增设置页无副作用实时胶囊预览条（浅色白玉 / 深色黑曜石）并感知 `reduceMotion` 与划除态。
5. **v0.7.1 真机专项修复补充（`80de52c`，`versionCode=9`）**：
   - 针对小米 17 Pro 实拍 `v0.7.0` 发现的 4 项问题完成定案落地：底栏切换为 Miuix 原生 `GlassNavigationBarDefaults.material()/stroke()`、`GlassShadows.Float` 与轻透 `indicatorColor()`（浅 6% / 深 12%），移除不透明白贴片和外层 `.clipToBounds()`，新增 `GlassChromeOverlays.kt` 以 `clipPath(panelPath, ClipOp.Difference)` 弧外差集遮罩阻断 36dp 弧外漏字，顶部改由精确 `statusBars.top` 实底 + 滚动离顶渐显 `12dp` 羽化；双小组件删除 `WidgetFooter` 将双时间并入顶栏与「Mac 在线」同行，4×3 / 4×2 上下安全内距提至 `14dp / 10dp` 并按 `px` 整数预算整行防 `520dpi` 首尾裁切；超级岛保持 `BigTextStyle` 与 `FLAG_PROMOTED_ONGOING`，改为四行聚焦布局（`subText` 合入链路与双时间、正文第 1 行聚焦单条最紧迫实例、第 2 行准确扣减汇总余项）与低饱和蓝灰 `#64748B` 强调色；`LiveUpdateTicker` 同类序仅计数变化时保活防提前跳变，设置页实时胶囊预览条落地 `RollingCapsuleText`（5dp 上滚 + 3 档按密度缓存瞬态 `BlurEffect` + `reduceMotion` 退化；并明确系统状态栏胶囊实际切字动画仍由 HyperOS SystemUI 控制）。
6. **v0.8.0 纯净薄玻璃透明感与三页 UI/UX 升级补充（`6b83ff3`，`versionCode=10`）**：
   - 针对小米 17 Pro 实拍 `v0.7.1` 反馈「底栏透明感偏低」，经反编译与初版沙箱对照定位到双重原因（`GlassNavigationBarDefaults.material()` 内嵌 `dynamicGlassMaterial` 动态灰雾 + `GlassShadows.Float` 着色器绘制了胶囊内部暗灰剪影）。现恢复为初版纯净 `GlassMaterials.puredThinGlass(dark)` + `GlassFloatingToolbarDefaults.stroke()`，并将 `GlassShadows.Float` 隔离到 `ClipOp.Difference` 胶囊外差集层，实现外部浮影完整、内部零染灰；
   - `GlassChromeOverlays.kt` 弧外差集遮罩改为在本地底部保护区内重绘同根坐标冷暖渐变（`withSaveLayer + DstIn` 8dp 羽化），消除纯色接缝；普通 `MonitorCard` 边框收轻为 `0.75dp` 以突出悬浮玻璃层级；
   - 总览页改为「主结论卡（按 `LinkHealth` 区分在线/上次快照/同步中）+ 5 枚紧凑筛选胶囊」，详情页改为「状态解释 + 工作上下文 + 关联与时间轴优先 + 默认折叠可复制技术标识（按栈保留展开态）」，设置页按「连接与诊断 / 提醒 / 状态显示 / 外观」分组并保留全部持久化键与默认值。
7. **v0.8.1 实时阅读锚定与单次有限高亮补充（`325d7e4`，`versionCode=11`）**：
   - 在总览页与关注页引入 `ReadingAnchorList` / `AttentionRows` 阅读锚定，滚离顶部时实时新项与重排不跳动视野，顶部展示「有 N 项新变化 / 列表排序已更新 · 查看最新」胶囊，支持跨 Tab 锚点保活（含全消失空替换重测量保活）与树形连线连续性；
   - 新增单调时钟驱动的 `600ms` 单次语义高亮（`2dp` 描边 + 柔和底染，到期归零退出、遵守 `reduceMotion` 与前台可见门控，零无限循环动画）。
8. **v0.9.0 跨端自然语言标题与建议 1 落地补充（`6cf49d1`，`versionCode=12`）**：
   - 保持 V1 协议与既有 ASCII ID 稳定，新增 `X-Agent-Monitor-Features: display_titles` 混合版本协商头及可选短展示文本字段 `project_name`（64 码点）、`task_title` / `run_title`（80 码点）；
   - 总览、关注、详情、双小组件、超级岛状态通知与关键提醒全界面优先展示自然语言标题（缺失诚实回退 ID 不编造），按 NFC 视觉归一化与各展示面最终可见内容实现同名消歧与去重，未映射项目总览头中性显示「未映射项目」而各实例保留自身目录名，详情折叠技术标识卡保留含 `父实例 ID` 的全部完整技术 ID。
9. **v0.9.1 浅色柔光玻璃真机调优修复（`versionCode=13`，小米 17 Pro 实机对照定案）**：
   - 针对小米 17 Pro 实机试用 `v0.9.0` 反馈「浅色状态下玻璃仍不够透」，经反编译 `miuix-glass` `0.9.5-rc04` 定位到根因：`FloatingGlassPanel` 在浅色下硬编码 `shading = true` 与 `GlassDefaults.style(false)`（`CommonMediumRegularLowLight`），其后置 AGSL 着色器以 `brightness = +0.2` 削顶浅色底图并用 `tint = #E6E6E6` / `tintStrength = 1.0` / `colorMix = 1.0` 覆写约 78% 像素（输出 `RGB ≈ 235`），吞掉了前置 `GlassMaterial` 调参差异；而 Miuix 内置 `GlassNavigationBar` / `GlassFloatingToolbar` 均默认传 `shading = false`。
   - 实机对比路线 1（浅色 `shading = false` + 轻量磨砂）与路线 2（保留 `shading = true` + `CommonMediumThinLow`）后拍板采用**路线 1**：[SoftGlassBackdrop.kt](../android/app/src/main/java/dev/agentmonitor/SoftGlassBackdrop.kt) 抽出 `resolveGlassPanelSpec(dark)`，浅色设为 `shading = false` + `lightClearFrostedGlass`（`blurRadius = 14.dp`、`PlusDarker 2%` + `SoftLight 25%`、无 `HardLight` 重白雾），深色维持 `GlassDefaults.style(true)` + `GlassMaterials.puredThinGlass(true)` + `shading = true`；[MonitorBottomNavigation.kt](../android/app/src/main/java/dev/agentmonitor/MonitorBottomNavigation.kt) 浅色选中滑块改为 `colors.running` 的 `9%`（按压 `16%`）清透冰蓝底，消除左 1/3 发灰感。
10. **最新验证口径（严格区分层次）**：
   - **已通过**：`v0.9.1` 主仓 284/284 Android JVM 单测（含 `SharedCapsuleTrackTest` 3 项浅/深色玻璃与滑块回归单测）、328/328 Python pytest、`android_test_harness --self-check`、全仓 65 个 `.kt <= 500` 行与源码 Manifest 6 项 / 合并 APK 9 项权限校验；
   - **真机通过（浅色玻璃通透度）**：`v0.9.1` 路线 1 已无线推装小米 17 Pro / HyperOS 4 实机验证，底栏穿透底层绿色/蓝灰胶囊轮廓与色块自然柔化且标签对比度清晰；其余深色态、阅读锚定高亮与真实 Mac 中继/采集链路在下一步真实接入中继续实测。
