package dev.agentmonitor

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import java.io.File
import java.time.LocalDate
import java.time.Duration
import java.time.Instant
import java.time.ZoneId
import javax.imageio.ImageIO
import javax.xml.parsers.DocumentBuilderFactory
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.runBlocking
import org.w3c.dom.Element
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

class UiAppearanceAndSampleTest {
    @Test
    fun effectMatrixPreservesStaticTintMotionAndReasonPrecedence() {
        val flags = listOf(false, true)
        for (api in listOf(26, 30, 31, 35)) {
            for (power in flags) for (scale in listOf(-1f, 0f, .5f, 1f)) for (crossBlur in listOf(null, false, true)) {
                val signals = SystemEffectSignals(api, power, scale, crossBlur)
                val still = scale <= 0f
                val auto = when {
                    power -> ResolvedEffect(false, false, true, "系统省电模式已开启")
                    still -> ResolvedEffect(false, false, true, "系统已关闭动画效果")
                    api < 31 -> ResolvedEffect(false, true, false, "Android 12 以下使用静态样式")
                    crossBlur == false -> ResolvedEffect(false, false, false, "系统当前已关闭模糊效果")
                    else -> ResolvedEffect(true, true, false, null)
                }
                val forced = if (api < 31) ResolvedEffect(false, true, still, "Android 12 以下不支持背景柔化")
                    else ResolvedEffect(true, true, still, null)
                assertEquals("AUTO $signals", auto, resolveEffect(EffectMode.AUTO, signals))
                assertEquals("SOFT_GLASS $signals", forced, resolveEffect(EffectMode.SOFT_GLASS, signals))
                assertEquals("LOW_EFFECT $signals", ResolvedEffect(false, false, true, "已开启低效果样式"),
                    resolveEffect(EffectMode.LOW_EFFECT, signals))
            }
        }
    }

    @Test
    fun widgetBackgroundMatrixUsesStaticGlassAcrossApiLevelsAndUnknownBlur() {
        for (api in listOf(26, 30, 31, 35)) for (blur in listOf(null, false, true)) {
            for (power in listOf(false, true)) for (scale in listOf(-1f, 0f, .5f, 1f)) {
                val signals = WidgetSystemSignals(api, power, scale, blur)
                val auto = if (power || scale <= 0f || blur == false) WidgetSurfaceStyle.LOW_EFFECT
                    else WidgetSurfaceStyle.SOFT_GLASS_STATIC
                assertEquals("AUTO $signals", auto, resolveWidgetBackground(EffectMode.AUTO, signals))
                assertEquals("SOFT_GLASS $signals", if (power) WidgetSurfaceStyle.LOW_EFFECT else WidgetSurfaceStyle.SOFT_GLASS_STATIC,
                    resolveWidgetBackground(EffectMode.SOFT_GLASS, signals))
                assertEquals("LOW_EFFECT $signals", WidgetSurfaceStyle.LOW_EFFECT,
                    resolveWidgetBackground(EffectMode.LOW_EFFECT, signals))
            }
        }
        assertEquals(R.drawable.widget_pure_white_bg, WidgetSurfaceStyle.SOFT_GLASS_STATIC.backgroundRes)
        assertEquals(R.drawable.widget_low_fx_bg, WidgetSurfaceStyle.LOW_EFFECT.backgroundRes)
    }

    @Test
    fun widgetReservesTheDualTimeHeaderBeforeOptionalDetails() {
        for (format in WidgetFormat.entries) for (scale in listOf(1f, 1.3f, 2f)) {
            val metrics = WidgetMetrics(250f, 154f, scale, true, 3f)
            val header = testHeader(metrics, format)
            assertEquals(header, testHeader(metrics.copy(showCounts = false), format))
            assertTrue(testLayout(metrics, format).maxRows <= testLayout(metrics.copy(showCounts = false), format).maxRows)
            val narrow = metrics.copy(widthDp = 190f, heightDp = 70f)
            val tightHeader = testHeader(narrow, format)
            assertTrue(tightHeader.heightPx in 1..narrow.innerHeightPx(format))
            assertEquals(0, testLayout(narrow, format).maxRows)
        }
    }

    @Test
    fun restoringYesterdaysEntireSnapshotDatesBothWidgetAndNotificationTimes() {
        val snapshot = sample(SampleScenario.RUNNING_ONLY).received.snapshot.copy(
            generatedAt = "2026-12-04T15:59:59Z", dataAsOf = "2026-12-04T15:58:02Z", macLastSeenAt = "2026-12-04T15:57:59Z",
        )
        val zone = ZoneId.of("Asia/Shanghai")
        val yesterday = LocalDate.of(2026, 12, 4)
        for ((day, expected) in listOf(yesterday to "截至 23:58 · 电脑 23:57",
            yesterday.plusDays(1) to "截至 12-04 23:58 · 电脑 12-04 23:57")) {
            assertEquals(expected, DisplayMapper.dualTimeLine(snapshot.dataAsOf, snapshot.macLastSeenAt, zone, day))
            val widgetLine = expected.replace("截至", "数据").replace("电脑", "心跳")
            val times = widgetTimes(snapshot, zone, day)
            assertEquals(widgetLine, times.together(false))
            assertEquals(widgetLine.split(" · "), listOf(times.dataLabel(false), times.macLabel(false)))
            val card = buildStatusNotificationContent(snapshot, TransportState.DISCONNECTED, zone = zone, today = day)
            assertEquals(widgetLine, card.subText)
            assertEquals("○ 上次运行中 · 主控编排与接口契约核对 · Agent Monitor", card.focusLine.text)
            assertEquals(2..6, card.focusLine.boldRange)
        }
    }

    @Test
    fun widgetRefreshIsolatesMissingInstancesLookupAndUpdateFailures() = runBlocking {
        val widgets = listOf("board", "compact")
        val workingId = 20
        val failingIds = listOf(10, 30)
        val lookups = listOf(null, emptyList(), failingIds, listOf(workingId), listOf(10, workingId, 30))
        for (board in lookups) {
            for (compact in lookups) {
                val instances = widgets.zip(listOf(board, compact)).toMap()
                val queried = mutableListOf<String>()
                val attempted = mutableListOf<Pair<String, Int>>()
                val failures = mutableListOf<String>()
                val result = refreshInstalledWidgets(widgets, ids = {
                    queried.add(it)
                    checkNotNull(instances.getValue(it))
                }, update = { widget, id ->
                    attempted.add(widget to id)
                    check(id == workingId)
                }, onFailure = { failures.add(it) })
                assertEquals(widgets, queried)
                assertEquals(instances.flatMap { (widget, ids) -> ids.orEmpty().map { widget to it } }, attempted)
                assertEquals(listOf(board, compact).any { workingId in it.orEmpty() }, result)
                assertEquals(instances.flatMap { (widget, ids) ->
                    if (ids == null) listOf(widget) else ids.filter { it in failingIds }.map { widget }
                }, failures)
            }
        }
    }

    @Test
    fun widgetRefreshPropagatesCancellationFromLookupAndInstanceUpdate() = runBlocking {
        for (duringLookup in listOf(true, false)) {
            val cancellation = CancellationException("stopped")
            try {
                refreshInstalledWidgets(listOf("board", "compact"),
                    ids = { if (duringLookup) throw cancellation else listOf(10, 20) },
                    update = { _, _ -> throw cancellation },
                    onFailure = { error("swallowed cancellation") },
                )
                error("expected cancellation")
            } catch (e: CancellationException) {
                assertSame(cancellation, e)
            }
        }
    }

    private fun assertContrast(label: String, text: Color, background: Color, minimum: Double = 4.5) {
        val fg = text.compositeOver(background).luminance()
        val bg = background.luminance()
        val ratio = (maxOf(fg, bg) + .05) / (minOf(fg, bg) + .05)
        assertTrue("$label contrast $ratio", ratio >= minimum)
    }

    @Test
    fun lightTertiaryTextMeetsWcagAcrossAmbientAndCardSurfaces() {
        with(lightColors) {
            val cool = canvasGlowPrimary.compositeOver(canvasBase)
            val warm = canvasGlowWarm.compositeOver(canvasBase)
            assertContrast("tertiary on canvas", textTertiary, canvasBase, 5.6)
            assertContrast("tertiary on cool glow", textTertiary, cool, 4.6)
            for (ambient in listOf(cool, warm, canvasGlowWarm.compositeOver(cool))) {
                assertContrast("tertiary on ambient", textTertiary, ambient)
                for (fill in listOf(cardFill, cardElevatedFill, healthPillFill, cardFillLowFx)) {
                    assertContrast("tertiary on card", textTertiary, fill.compositeOver(ambient))
                }
            }
        }
    }

    @Test
    fun darkGlassFillsPreserveTranslucencyAndLowEffectOpacity() {
        with(darkColors) {
            assertEquals(Color(0xFF182130).copy(alpha = .78f), cardFill)
            assertEquals(Color(0xFF1D2738).copy(alpha = .86f), cardElevatedFill)
            assertEquals(Color(0xFF182130).copy(alpha = .84f), healthPillFill)
            assertTrue(cardFillLowFx.alpha >= .97f)
            assertEquals(1f, lowFxBorder.alpha, 0f)
        }
    }

    @Test
    fun darkSecondaryLabelsAndChevronsMeetWcagAcrossCardLayers() {
        with(darkColors) {
            for (surface in listOf(canvasBase, staleSoft, cardFill, cardElevatedFill, cardFillLowFx)) {
                val background = surface.compositeOver(canvasBase)
                assertContrast("secondary label", textSecondary, background)
                assertContrast("chevron", textTertiary, background)
            }
        }
    }

    @Test
    fun overviewControlsAndReadingTextMeetAaOverWarmCoolAndLowEffectSurfaces() {
        for (colors in listOf(lightColors, darkColors)) with(colors) {
            val cool = canvasGlowPrimary.compositeOver(canvasBase)
            val warm = canvasGlowWarm.compositeOver(canvasBase)
            for (ambient in listOf(canvasBase, cool, warm, canvasGlowWarm.compositeOver(cool))) {
                for (card in listOf(cardFill, cardFillLowFx)) {
                    val surface = card.compositeOver(ambient)
                    for (ink in listOf(textPrimary, textSecondary, attention, failed, accentPrimary)) {
                        assertContrast("conclusion and filters", ink, surface)
                    }
                }
                assertContrast("unselected nav label", textSecondary, ambient)
                assertContrast("selected low effect nav label", textPrimary,
                    capsuleFill(colors == darkColors, false).compositeOver(glassNavFillLowFx.compositeOver(ambient)))
            }
            assertContrast("selected filter", accentPrimary, accentPrimarySoft)
            for ((ink, fill) in listOf(running to runningSoft, attention to attentionSoft, failed to failedSoft,
                    ended to endedSoft, stale to staleSoft)) assertContrast("status badge", ink, fill)
        }
    }

    @Test
    fun widgetTextOnAllSurfacesAndAppAttentionBadgeMeetWcag() {
        val res = File("src/main/res")
        val parser = DocumentBuilderFactory.newInstance().newDocumentBuilder()
        for (suffix in listOf("", "-night")) {
            val nodes = parser.parse(File(res, "values$suffix/colors.xml")).getElementsByTagName("color")
            val palette = (0 until nodes.length).associate {
                val node = nodes.item(it) as Element
                val hex = node.textContent.trim().removePrefix("#")
                node.getAttribute("name") to Color((if (hex.length == 6) "FF$hex" else hex).toLong(16))
            }
            fun surface(drawable: String, element: String, attribute: String): Color {
                val xml = parser.parse(File(res, "drawable$suffix/$drawable.xml"))
                val node = xml.getElementsByTagName(element).item(0) as Element
                return palette.getValue(node.getAttribute("android:$attribute").removePrefix("@color/"))
            }
            val pill = surface("widget_pill_bg", "solid", "color")
            fun sampleNinePatch(drawable: String): List<Pair<String, Color>> {
                val img = ImageIO.read(File(res, "drawable$suffix-xxxhdpi/$drawable.9.png"))
                val x = img.width / 2
                return listOf("top" to 9, "bottom" to img.height - 10).map { (pos, y) ->
                    "$drawable $pos" to Color(img.getRGB(x, y).toLong() and 0xFFFFFFFFL)
                }
            }
            val backdrops = listOf("widget_pure_white_bg", "widget_low_fx_bg")
                .flatMap(::sampleNinePatch)
            for ((backdrop, color) in backdrops) {
                val trayKey = if (backdrop.startsWith("widget_pure_white_bg")) "widget_pure_white_metric_bg" else "widget_metric_bg"
                for (paper in listOf(Color.Black, Color.White)) {
                    val card = color.compositeOver(paper)
                    val label = "$suffix $backdrop $paper"
                    val taskStrip = palette.getValue(trayKey).compositeOver(card)
                    for (name in listOf("text_primary", "text_secondary", "running", "attention", "failed", "ended", "stale")) {
                        assertContrast("$label $name", palette.getValue(name), card)
                        assertContrast("$label task strip $name", palette.getValue(name), taskStrip)
                    }
                    assertContrast("$label pending", palette.getValue("text_primary"), pill.compositeOver(card))
                }
            }
        }
        assertContrast("light app attention", lightColors.attention, lightColors.attentionSoft)
    }

    @Test
    fun widgetBackdropUsesPureWhiteByDefaultWithLowEffectOverride() {
        val static = WidgetSurfaceStyle.SOFT_GLASS_STATIC
        assertEquals(R.drawable.widget_pure_white_bg, resolveWidgetBackdropRes(WidgetBackdropStyle.PURE_WHITE, static))
        assertEquals(R.drawable.widget_single_pure_white_bg, resolveSingleRowBackdropRes(WidgetBackdropStyle.PURE_WHITE, static))
        assertEquals(R.color.widget_pure_white_metric_bg, resolveWidgetMetricBgColorRes(WidgetBackdropStyle.PURE_WHITE, static))
        assertEquals(R.drawable.widget_single_right_zone_pure_white_bg, resolveSingleRowRightZoneBgRes(WidgetBackdropStyle.PURE_WHITE, static))
        for (style in WidgetBackdropStyle.entries) {
            assertEquals(R.drawable.widget_low_fx_bg, resolveWidgetBackdropRes(style, WidgetSurfaceStyle.LOW_EFFECT))
            assertEquals(R.drawable.widget_single_low_fx_bg, resolveSingleRowBackdropRes(style, WidgetSurfaceStyle.LOW_EFFECT))
            assertEquals(R.color.widget_metric_bg, resolveWidgetMetricBgColorRes(style, WidgetSurfaceStyle.LOW_EFFECT))
        }
    }

    @Test
    fun bothWidgetFormatsSelectPendingThenFailedThenRunningWithinTheirRowLimits() {
        val original = sample(SampleScenario.RUNNING_AND_PENDING).received.snapshot
        val approval = original.pendingItems.single { it.workState == WorkState.APPROVAL_REQUESTED }
        val snapshot = original.copy(
            runs = original.runs.reversed(),
            pendingItems = original.pendingItems.reversed() + approval.copy(requestId = "duplicate-run"),
        )
        val expected = listOf(WorkState.APPROVAL_REQUESTED, WorkState.AWAITING_REPLY, WorkState.FAILED,
            WorkState.RUNNING, WorkState.COMPLETED)
        for ((format, height, withCounts, withoutCounts) in listOf(
            RowLimit(WidgetFormat.BOARD, 254f, 4, 4),
            RowLimit(WidgetFormat.BOARD, 260f, 4, 4),
            RowLimit(WidgetFormat.COMPACT, 158f, 3, 3),
            RowLimit(WidgetFormat.COMPACT, 148f, 2, 3),
            RowLimit(WidgetFormat.COMPACT, 108f, 1, 2),
        )) {
            for ((counts, limit) in listOf(true to withCounts, false to withoutCounts)) {
                val plan = testLayout(WidgetMetrics(250f, height, 1f, counts, 1f), format)
                assertEquals(limit, plan.maxRows)
                val rows = planWidgetTasks(snapshot, LinkHealth.ONLINE, plan).rows
                assertEquals(expected.take(limit), rows.map { it.state })
                assertEquals(approval.runId, rows.first().route.runId)
            }
        }
    }

    private data class RowLimit(val format: WidgetFormat, val height: Float, val withCounts: Int, val withoutCounts: Int)

    @Test
    fun widgetFillsRemainingRowsWithRecentEndsNewestFirst() {
        val original = sample(SampleScenario.RUNNING_AND_PENDING).received.snapshot
        val stale = original.runs.first().copy(runId = "run-older", workState = WorkState.COMPLETED,
            stateObservedAt = Instant.parse(original.generatedAt).minus(Duration.ofHours(25)).toString())
        val future = stale.copy(runId = "run-future",
            stateObservedAt = Instant.parse(original.generatedAt).plusSeconds(1).toString())
        val snapshot = original.copy(pendingItems = emptyList(), runs = original.runs.filter {
            it.workState in setOf(WorkState.FAILED, WorkState.RUNNING, WorkState.TURN_ENDED, WorkState.COMPLETED)
        } + stale + future)
        assertEquals(
            listOf(WorkState.FAILED, WorkState.RUNNING, WorkState.COMPLETED, WorkState.TURN_ENDED),
            selectWidgetRows(snapshot, 10).map { it.state },
        )
        assertTrue(selectWidgetRows(snapshot, 0).isEmpty())
        assertTrue(selectWidgetRows(null, 4).isEmpty())
    }

    private fun sample(scenario: SampleScenario) = requireNotNull(SampleScenarios.build(scenario))

    @Test
    fun compactTimesAndSymbolsPreserveAbsoluteTimesAndStateLabels() {
        val shanghai = ZoneId.of("Asia/Shanghai")
        assertEquals("12-05 00:01:02", DisplayMapper.compactTime("2026-12-04T16:01:02Z", shanghai))
        assertEquals("—", DisplayMapper.compactTime(null, shanghai))
        assertEquals("—", DisplayMapper.compactTime("invalid", shanghai))
        val expected = mapOf(
            WorkState.RUNNING to "●",
            WorkState.APPROVAL_REQUESTED to "▲",
            WorkState.AWAITING_REPLY to "▲",
            WorkState.FAILED to "✕",
            WorkState.TURN_ENDED to "✓",
            WorkState.COMPLETED to "✓",
            WorkState.CANCELLED to "○",
            WorkState.IDLE to "○",
            WorkState.UNKNOWN to "○",
        )
        for (state in WorkState.entries) {
            assertEquals(expected.getValue(state), DisplayMapper.workSymbol(state))
        }
        for (link in LinkHealth.entries) {
            val stale = link != LinkHealth.ONLINE
            assertEquals(stale, DisplayMapper.isStaleOrOffline(link))
            assertEquals(if (stale) "○" else "●", DisplayMapper.healthSymbol(link))
        }
    }

    @Test
    fun mixedNotificationsShowOneFocusWithRemainingWorkAndLinkAwareTitle() {
        val mixed = sample(SampleScenario.RUNNING_AND_PENDING).received.snapshot.copy(
            dataAsOf = "2026-12-04T10:00:05Z", macLastSeenAt = "2026-12-04T10:00:02Z",
        )
        for ((transport, link, title) in listOf(
            Triple(TransportState.CONNECTED, LinkHealth.ONLINE, "2 项待处理 · 1 项失败"),
            Triple(TransportState.DISCONNECTED, LinkHealth.ONLINE, "中继已断开 · 上次状态"),
            Triple(TransportState.CONNECTED, LinkHealth.COLLECTOR_STALE, "心跳已过期 · 上次状态"),
        )) for (preview in listOf(false, true)) {
            val content = buildStatusNotificationContent(
                mixed.copy(linkHealth = link), transport, preview, ZoneId.of("Asia/Shanghai"), LocalDate.of(2026, 12, 4),
            )
            val online = transport == TransportState.CONNECTED && link == LinkHealth.ONLINE
            assertEquals((if (preview) "样张 · " else "") + title, content.title)
            assertEquals((if (online) "电脑在线 · " else "") + "18:00 同步", content.subText)
            val state = if (online) "待审批" else "上次待审批"
            val symbol = if (online) "▲" else "○"
            assertEquals("$symbol $state · 核验首页主结论与暗色对比度 · Agent Monitor", content.focusLine.text)
            assertEquals(2 until 2 + state.length, content.focusLine.boldRange)
            val secondState = if (online) "待答复" else "上次待答复"
            assertEquals("$symbol $secondState · 确认预发环境配置变更范围 · 发布前巡检", content.secondaryLine?.text)
            assertEquals("其余：失败 1 · 运行 1 · 最近结束 ${mixed.summary.recentEndedCount}", content.otherWork)
        }
    }

    @Test
    fun additionalRequestsKeepTheTotalAndTheRemainingRequestOfTheSameKind() {
        val mixed = sample(SampleScenario.RUNNING_AND_PENDING).received.snapshot
        val extraRequest = mixed.pendingItems.last().copy(requestId = "another-request")
        val snapshot = mixed.copy(pendingItems = mixed.pendingItems + extraRequest,
            summary = mixed.summary.copy(pendingAttentionCount = 3))
        val content = buildStatusNotificationContent(snapshot, TransportState.CONNECTED)
        assertEquals("3 项待处理 · 1 项失败", content.title)
        assertEquals("▲ 待审批（等 20 秒）· 核验首页主结论与暗色对比度 · Agent Monitor", content.focusLine.text)
        assertEquals("▲ 待答复（等 40 秒）· 确认预发环境配置变更范围 · 发布前巡检", content.secondaryLine?.text)
        assertEquals("其余：待答复 1 · 失败 1 · 运行 1 · 最近结束 ${mixed.summary.recentEndedCount}", content.otherWork)
    }

    @Test
    fun runningOnlyStatusFocusesMostRecentAndPromotesSecondRun() {
        val bundle = sample(SampleScenario.RUNNING_ONLY)
        val snapshot = bundle.received.snapshot
        val ordered = snapshot.runs.filter { it.workState == WorkState.RUNNING }.sortedByDescending { it.stateObservedAt }
        val content = buildStatusNotificationContent(snapshot, bundle.transport)
        assertEquals("2 项运行中", content.title)
        assertEquals(StatusNotificationTone.RUNNING, content.tone)
        assertEquals("● 运行中 · ${ordered[0].runTitle} · Agent Monitor", content.focusLine.text)
        assertEquals("● 运行中 · ${ordered[1].runTitle} · Agent Monitor", content.secondaryLine?.text)
        assertNull(content.otherWork)
    }

    @Test
    fun staleAndDisconnectedStatusKeepKnownWorkBelowTheLinkHeading() {
        val bundle = sample(SampleScenario.STALE_OFFLINE)
        val snapshot = bundle.received.snapshot
        val disconnected = buildStatusNotificationContent(snapshot, bundle.transport)
        assertEquals("中继已断开 · 上次状态", disconnected.title)
        assertEquals(StatusNotificationTone.MUTED, disconnected.tone)
        assertEquals("○ 上次待审批 · 核验首页主结论与暗色对比度 · Agent Monitor", disconnected.focusLine.text)
        assertEquals("○ 上次失败 · 核验发布前回归测试基线 · 发布前巡检", disconnected.secondaryLine?.text)
        assertEquals("其余：运行 1 · 最近结束 ${snapshot.summary.recentEndedCount}", disconnected.otherWork)

        val onlyRunning = snapshot.copy(
            summary = snapshot.summary.copy(pendingAttentionCount = 0, failedCount = 0, recentEndedCount = 0),
            pendingItems = emptyList(), runs = snapshot.runs.filter { it.workState == WorkState.RUNNING },
        )
        val stale = buildStatusNotificationContent(onlyRunning, TransportState.CONNECTED)
        assertEquals("心跳已过期 · 上次状态", stale.title)
        assertEquals("○ 上次运行中 · 主控编排与接口契约核对 · Agent Monitor", stale.focusLine.text)
        assertEquals("恢复连接后将自动同步最新状态", stale.secondaryLine?.text)
        assertNull(stale.otherWork)
    }

    @Test
    fun samplePreviewAddsTheSampleLabelToTheTitle() {
        val bundle = sample(SampleScenario.RUNNING_ONLY)
        val live = buildStatusNotificationContent(bundle.received.snapshot, bundle.transport)
        val sample = buildStatusNotificationContent(bundle.received.snapshot, bundle.transport, isSamplePreview = true)
        assertEquals(live.copy(title = "样张 · ${live.title}"), sample)
    }

    @Test
    fun superIslandFallbackAccentPaletteMeetsHighContrastAgainstSystemInvertedBlackGlyph() {
        val blackGlyph = Color.Black
        for (tone in StatusNotificationTone.entries) {
            val discBg = Color(tone.accentColor.toLong() and 0xFFFFFFFFL)
            assertContrast("island fallback ${tone.name}", blackGlyph, discBg, minimum = 7.0)
        }
        assertEquals(
            WidgetAgentBrand.CLAUDE.iconRes,
            resolveIslandIconSpec(Source.CLAUDE_CODE, StatusNotificationTone.RUNNING, online = true).haloDrawableRes,
        )
        assertNull(resolveIslandIconSpec(null, StatusNotificationTone.RUNNING, online = true).haloDrawableRes)
        assertEquals(
            R.drawable.ic_halo_agent_system_muted,
            resolveIslandIconSpec(Source.ANTIGRAVITY, StatusNotificationTone.MUTED, online = false).haloDrawableRes,
        )
        for (typeBits in listOf(
            android.content.res.Configuration.UI_MODE_TYPE_NORMAL,
            android.content.res.Configuration.UI_MODE_TYPE_DESK,
            android.content.res.Configuration.UI_MODE_TYPE_WATCH,
        )) {
            for (nightBits in listOf(
                android.content.res.Configuration.UI_MODE_NIGHT_UNDEFINED,
                android.content.res.Configuration.UI_MODE_NIGHT_NO,
                android.content.res.Configuration.UI_MODE_NIGHT_YES,
            )) {
                val forced = nightUiModeBits(typeBits or nightBits)
                assertEquals(
                    android.content.res.Configuration.UI_MODE_NIGHT_YES,
                    forced and android.content.res.Configuration.UI_MODE_NIGHT_MASK,
                )
                assertEquals(
                    typeBits,
                    forced and android.content.res.Configuration.UI_MODE_TYPE_MASK,
                )
            }
        }
    }
}
