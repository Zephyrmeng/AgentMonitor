# Android 首次打开下滑卡顿掉帧诊断报告（双路独立核验）

> 适用仓库：`AgentMonitor-public`（基线提交 `545a827`，分支 `feat/widgets-v012`）  
> 诊断方式：双路背靠背只读排查（① 真机只读 `dumpsys gfxinfo` + 本地 API 37 模拟器 7 组单变量对照复现；② 独立全链路源码与 Compose / Miuix 字节码深查），诊断阶段零源码修改。  
> 适用范围：供后续专项缺陷修复任务直接复现、源头修复与回归验收使用。

---

## 1. 一句话根因

**首次打开 App 向下滑动出现明显掉帧，由三层瓶颈在「大项目卡片首次滑入视口」那一帧叠加引爆**：
1. **P0-1 列表行级虚拟化失效**：`OverviewProjectCard` 将展开后的 22–70 条会话塞进单个 `LazyColumn` `item` 的普通 `Column` 中一次性组合/测量/布局，且每行 `choicePressScale` 常驻双协程、`Animatable` 与 `graphicsLayer`；
2. **P0-2 全仓 `MonitorCard` 触发巨型 Alpha8 CPU 位图描边（普遍问题）**：`SoftGlassBackdrop.kt` 将 G2 `Outline.Generic(Path)` 传给 Compose 原生 `Modifier.border`，触发软件画布在 UI 线程分配整卡等大 `Alpha8`（`1 byte/px`）CPU Bitmap 并上传 Vulkan（真机实测单张达 **`1116 × 14,542 = 16.23 MB`**，占总 Bitmap 内存 **97.5%**）；卡片高度超过 `4096px` 时还触发 Miuix `Card` 退化到全卡 `Canvas.clipPath`；
3. **P1 叠加触发器 + Debug 放大器**：`CONNECTED` 态仍注册 0px 空 `item("connection")`，令首滑仅 `12dp` 就绕过 `36dp` 阈值提前引爆底栏 350ms 逐帧重测与 `64.87MB` 全屏 `layerBackdrop` 重采样；叠加 `app-debug.apk`（`DEBUGGABLE` + `status=run-from-apk` 零 AOT / 无 Baseline Profile）将首次冷路径 UI 耗时放大约 **3–4 倍**。

---

## 2. 实测证据（真机只读统计 + 模拟器单变量对照）

### 2.1 真机只读帧数据（`1220×2656, 120Hz Vulkan`，无触屏干预）

- **帧耗时分布**：
  - 采样一（1,073 帧）：P50 / P90 / P95 / P99 = `8 / 32 / 57 / 150 ms`，长尾尖峰 `400ms×2, 450ms×2, 700ms×3, 750ms×2`；
  - 采样二（2,701 帧）：P50 / P90 / P95 / P99 = `8 / 21 / 34 / 113 ms`，长尾尖峰达 `800 ms`；
- **线程归属**：`Slow UI thread` 占绝对大头（50/51 掉帧命中）；GPU 耗时极低（P50 / P95 / P99 = `4 / 5 / 10 ms`），瓶颈明确在 **UI 线程组合/布局/软光栅化与绘制录制**；
- **显存与内存咬合**：
  - `Image: Surface` 中最大单张 `1116 × 14,044`（`14.95 MB`）→ 随后增至 `1116 × 14,542`（`16.23 MB`），精确等于 `1 byte/px` `Alpha8` 描边位图，与 `meminfo` `Bitmap (malloced) = 17,093 kB` 精确吻合（独占 **97.5%**）；
  - 全屏 `layerBackdrop` 另占 4 张 `1220×2656` RenderTarget（`64.87 MB` scratch），使 120Hz 稳态下滑帧耗维持在 `9.2–9.6 ms`（略超 `8.33 ms` 预算）；
- **编译态**：`flags=[DEBUGGABLE]`，`dexopt=[status=run-from-apk]`，`.apk mmap = 35,464 kB` vs `.oat mmap = 11 kB`（纯解释 + 冷 JIT）。

### 2.2 本地模拟器 7 组单变量对照实验（API 37, `1220×2656, 520dpi`，34 会话 / 22 项大项目位于首屏下方）

复现步骤：`adb -s <emu> shell am force-stop dev.agentmonitor` → 冷启打开 → 注入 34 会话（含 22 项展开大项目）→ `adb -s <emu> shell dumpsys gfxinfo dev.agentmonitor reset` → 立即向下滑动（首滑 vs 热态复滑对照）。

| 对照分组 | 冷滑单帧 `anim` 峰值 | 单帧 `draw` 峰值 | 95th 帧耗时 | 关键观察 |
| --- | --- | --- | --- | --- |
| **基线 EXP_A2**（22 项整卡 + SoftGlass + `run-from-apk`） | **465.12 ms** | 44.96 ms | 650 ms | 总帧 `667.83 ms`；二次热滑重建仍 `123.18 ms` + `Slow bitmap uploads=1` |
| **拆平对照 EXP_B**（同 34 条拆平为逐行 `items`） | **47.95 ms (-89.7%)** | **21.70 ms (-51.7%)** | **250 ms** | Scratch 显存增量 `+11.74 MB → +0.52 MB` |
| **降特效对照 EXP_C**（22 项整卡 + `LOW_EFFECT`） | 192.47 ms (-58.6%) | 16.32 ms | — | 仍残留 `192 ms` 尖峰 + `Slow bitmap uploads=1` |
| **Dexopt 对照 EXP_D1**（debuggable `status=verify`） | 253.73 ms (-45.4%) | — | — | 证实冷 JIT 是 3–4 倍放大器，但不是唯一根因 |

---

## 3. 完整因果链、源码位置与普遍性排查

### P0-1：大项目整卡非懒加载 + 列表行常驻动画对象
- **因果链**：首屏被 `CommandDeck` + `UsageSummaryCard` 占满 → 首次下滑将大项目移入视口 → `OverviewScreen.kt:177-187, 239-247` 将 `buildProjectTree` 已拍平的行按项目重新聚合成单个 `LazyColumn` `item` → `OverviewComponents.kt:284-334` 在普通 `Column` 中用 `for (row in displayRows)` 一次性组合/测量/布局该项目全部 22–70 条 `OverviewRunCard` → 每条 `OverviewRunCard.kt:92` 挂 `choicePressScale`（`AnimateUiPrimitives.kt:297-315`，每条常驻 2 个协程、`Animatable`/`animateFloatAsState` 与 `graphicsLayer`）与 `FlowRow` → 单帧 UI 耗时飙升至 `400–800 ms`。
- **普遍性排查**：同构非懒加载展开亦命中详情页 `RunDetailComponents.kt:232-265` 的 `LineageCard`（多子项 Swarm 场景单 `MonitorCard` 内 `for (child in children)`）。

### P0-2：全仓 `MonitorCard` 把 `Outline.Generic` 传给 Compose 原生 `Modifier.border`
- **因果链**：`SoftGlassBackdrop.kt:228-238, 256` 将 G2 `Outline.Generic(Path)` 传入 Compose 原生 `Modifier.border` → 反编译 Compose `BorderLogic` 实证其走 `createDrawGenericBorderWithImageBitmap()` → 在 UI 线程软件分配与卡片等大的 `Alpha8` CPU Bitmap（`1116 × 14,542 = 16.23 MB`）执行软描边并上传 GPU；同时当单卡高度超过 Miuix `SquircleBackgroundKt.fitsInOffscreenLayer` 阈值（`max <= 4096f && area <= 8,847,360f`）时，Miuix `Card` 自身亦回退到 `SquircleShaderMaskNode.obtainOversizeClipPath` → `Canvas.clipPath` 全卡三次贝塞尔裁剪。
- **普遍性排查**：**全仓普遍问题**，命中全部 5 个屏幕共 30+ 处 `MonitorCard` / `V3GroupedCard` 调用；而项目已引入的 Miuix 原生 `Modifier.squircleBorder(...)` 走纯矢量 `SquircleStrokeCache.drawStroke()`，**0 字节 Bitmap 分配**。

### P1-1：0px 幽灵 `item("connection")` 提前引爆底栏 350ms 逐帧重测与全屏模糊
- **因果链**：正常 `CONNECTED` 态下 `OverviewScreen.kt:197, 353-362` 仍向 `LazyColumn` 注册 0px 空 `item("connection")`（占 `index=0` + `12.dp` 间距）→ 用户下滑仅 `12.dp` 即令 `firstVisibleItemIndex` 从 `0` 跳变到 `1`，绕过 `36.dp` 阈值提前引爆底栏 `compact=true` 收缩动画（`MonitorBottomNavigation.kt:132-151` + `SharedCapsuleTrack.kt:184-266, 362`）→ 叠加 `ReadingAnchorList`（`LiveListEffects.kt:88-92`）监听 `isScrollInProgress` 在起手第 1 帧触发宿主重组 → 底栏连续 350ms 每帧变宽重测，使 `SoftGlassBackdrop.kt:195-222` 每帧失效重建 `GlassShape`/`shadowClipPath` 并重采样 `MainActivity.kt:253` 全屏 `layerBackdrop`（且二级页 `RunDetail`/`Diagnostics` 无可见玻璃底栏时仍无条件挂载 `layerBackdrop` 每帧录屏）。

### P1-2：近期新增主线程同步开销与冷启争抢
- `OverviewComponents.kt:60-83`（及 `OverviewRunCard.kt:152`）：在 Composition 主线程同步调未缓存的 `createConfigurationContext` + `BitmapFactory.decodeResource` 解码 256×256 WebP（叠加每卡 `LocalSoftGlassColors.current == darkColors` 比较）；
- `MonitorApplication.kt:13`：冷启主线程同步执行 `LegacyWidgetRetirement.reconcile`（8 次 `PackageManager` / `AppWidgetManager` Binder IPC）；
- `MonitorRuntime.kt:137, 427-433, 475`：冷启主线程同步 `readCache()` 反序列化快照与 300 条时间线，且首帧 `MainActivity.kt:128` 因 `blurValue` 从 `null` 初始化必触发后台并发刷新全部 8 个 Widget。

### P1-3：编译构型放大器（解释「首次打开」格外明显）
- 当前验证 APK 为 `debug` 构型（`android/app/build.gradle.kts:42`，`DEBUGGABLE`, 无 R8, 无 Baseline Profile, `status=run-from-apk`），使首次进入的冷代码路径全部走解释执行与现场 JIT，放大 UI 耗时 3–4 倍；热滑后 JIT 预热虽有所缓解，但大卡回收重建与 16MB 位图上传仍会触发掉帧。

### 已排除项
- `GlassChromeOverlays.kt:64-100` 的 `statusBarScrollScrim` 已将滚动状态读取延迟至 `onDrawWithContent`，不触发组合期整页重组；
- `CompactNavState` 本身已隔离，问题在于 0px 幽灵 `item("connection")` 提前触发其收缩并带动底栏 350ms 逐帧重测。

---

## 4. 建议源头修复路线（按优先级与收益排序）

### 第一批（P0 必做，消除 ~90% UI 尖峰与全部 16MB 描边位图）
1. **全仓替换 `Modifier.border(Outline.Generic)` 为纯矢量 `Modifier.squircleBorder`**（`SoftGlassBackdrop.kt:228-261`）：零风险，全仓 30+ 处卡片一次归零 Alpha8 CPU Bitmap 分配与 `Slow bitmap uploads`。
2. **拆平 `OverviewProjectCard` 为 `LazyColumn` 逐行分段 `items`**（`OverviewScreen.kt` + `OverviewComponents.kt`，参照既有 `V3TimelineSegment` 的顶/中/底圆角拼合方案）：拆为 `Header` / `Group` / `Run` / `Spacer` 独立 `items`（带稳定 `key` 与 `contentType`），同步解决 `>4096px` 裁剪退化；对 `RunDetailComponents.kt` 的 `LineageCard` 做同类惰性拆平或外置。
3. **列表行压感去常驻双协程与常驻 `graphicsLayer`**（`AnimateUiPrimitives.kt` / `SoftGlassMotion.kt`）：改为按需按下时才激活的轻量 `IndicationNodeFactory` + `Modifier.Node`。

### 第二批（P1 消除首滑起手抖动、本轮小开销与冷启争抢）
4. **移除 `CONNECTED` 态 0px 幽灵 `item("connection")`**（`OverviewScreen.kt:197, 353-362`）：仅在非连接态/有告警横幅时注册该 item，恢复真实 `36dp` 收缩触发阈值。
5. **消除起手重组与无用全屏录屏**：
   - 清理 `LiveListEffects.kt:88-92` `ReadingAnchorList` 中不必要的 `isScrollInProgress` 组合期读取；
   - `MainActivity.kt:253` 仅在存在可见玻璃底栏的一级 Tab 页挂载 `layerBackdrop`（二级页直接跳过 `64.87MB` 全屏录屏），并评估底栏收缩动画改用合成层缩放或延迟到滚动停稳，避免 350ms 逐帧重测重建 `GlassShape`。
6. **主线程冷启减负**：
   - `loadHaloBitmap` 缓存配置 `Context` 并在后台 IO 预热 02 彩晕 WebP 缓存；
   - `LegacyWidgetRetirement.reconcile` 移至后台协程延迟执行；
   - `MonitorRuntime.updateActivitySignals` 区分首次初始化与真实变更，避免冷启首帧多余并发刷新全部 Widget。

### 第三批（编译构型与防再犯门禁）
7. **消除 Debug `run-from-apk` 放大**：接入 `androidx.profileinstaller:profileinstaller` 与 Baseline Profile，或增加可本地签名的非 debuggable `release`/`benchmark` 构型供流畅度验收。
8. **防再犯静态检查（需确认后写入门禁）**：在 `scripts/android_test_harness.py` 增加检查，禁止向 Compose `Modifier.border` 传入 `G2SquircleShape` / `Outline.Generic`，并检查 `OverviewScreen` 禁止在单个 `LazyColumn` `item` 中套用不限长度的 `for` 会话渲染循环；在 `PerfGlassMotionTest` 补充防回归单测。

---

## 5. 修复后验收标准

1. **真机只读显存核验**：`dumpsys gfxinfo dev.agentmonitor` 中 `Image: Surface` 不再出现整卡级 `Alpha8`（`1116 × >2000`）巨型位图，`Slow bitmap uploads = 0`。
2. **模拟器同套复现对照**（34 会话 / 22 项大项目冷启首滑）：
   - 冷滑单帧 `anim` 峰值由 `465.12 ms` 降至 `< 60 ms`（在非 debuggable 或热态下压入 120Hz `8.33 ms` / 60Hz `16.67 ms` 预算）；
   - `95th percentile` 较基线 `650 ms` 显著下降且真机 120Hz 稳态下滑压入 `< 8.33 ms`。
3. **回归全绿**：`./android/gradlew -p android :app:testDebugUnitTest --rerun :app:assembleDebug`、`scripts/android_test_harness.py --self-check`、`scripts/check_public_export.py` 全通过，且项目卡片圆角、分隔线、折叠/展开与 02 彩晕裸标视觉零回归。
