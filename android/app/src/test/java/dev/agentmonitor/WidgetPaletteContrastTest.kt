package dev.agentmonitor

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import java.awt.image.BufferedImage
import java.io.File
import javax.imageio.ImageIO
import javax.xml.parsers.DocumentBuilderFactory
import kotlin.math.roundToInt
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

class WidgetPaletteContrastTest {
    private val resources = File("src/main/res")
    private val parser = DocumentBuilderFactory.newInstance().newDocumentBuilder()
    private val foregrounds = listOf(
        "text_primary", "text_secondary", "text_tertiary", "running",
        "failed", "attention", "ended", "stale",
    )
    private val semanticTints = listOf("running", "failed", "attention", "ended", "stale")
    private val markers = listOf("widget_running_marker", "widget_attention_marker", "widget_failed_marker")
    private val surfaceNames = listOf(
        "widget_pure_white_bg", "widget_low_fx_bg",
        "widget_single_pure_white_bg", "widget_single_low_fx_bg",
        "widget_single_right_zone_pure_white_bg",
    )
    private val removedSurfaces = listOf(
        "widget_translucent_bg", "widget_clear_bg", "widget_glass_bg",
        "widget_single_translucent_bg", "widget_single_clear_bg", "widget_single_right_zone_bg",
    )
    private val removedBadgeBrands = listOf(
        "antigravity", "codex", "claude", "workbuddy", "codebuddy", "kimi",
        "zcode", "qwen", "qoder", "deepseek", "unknown", "system",
    )
    private val haloIcons = listOf(
        "antigravity", "codex", "claude", "workbuddy", "codebuddy", "kimi",
        "zcode", "qwen", "qoder", "deepseek", "system_idle", "unknown", "system_muted",
    )
    private val previewSpecs = mapOf(
        "widget_preview_img_2x1" to (504 to 213),
        "widget_preview_img_4x1" to (1032 to 213),
        "widget_preview_img_4x2" to (1044 to 510),
        "widget_preview_img_4x3" to (1044 to 798),
    )
    private val extremeWallpapers = listOf("black" to Color.Black, "white" to Color.White)

    private fun palette(suffix: String): Map<String, Color> {
        val entries = parser.parse(File(resources, "values$suffix/colors.xml")).getElementsByTagName("color")
        return (0 until entries.length).associate { index ->
            val node = entries.item(index) as Element
            val hex = node.textContent.trim().removePrefix("#")
            val argb = if (hex.length == 6) "FF$hex" else hex
            node.getAttribute("name") to Color(argb.toLong(16))
        }
    }

    private fun readNinePatch(suffix: String, name: String): BufferedImage {
        val file = File(resources, "drawable$suffix-xxxhdpi/$name.9.png")
        assertTrue("Missing 9-patch $file", file.isFile)
        val image = ImageIO.read(file)
        assertNotNull("Failed to decode $file", image)
        assertValidNinePatchBorder(file.path, image)
        return image
    }

    private fun assertValidLosslessWebp(file: File, expectedWidth: Int, expectedHeight: Int, maxBytes: Int) {
        assertTrue("Missing WebP asset $file", file.isFile)
        val raw = file.readBytes()
        assertTrue("${file.path} size ${raw.size} exceeds $maxBytes", raw.size in 30..maxBytes)
        assertEquals("RIFF", String(raw, 0, 4, Charsets.US_ASCII))
        assertEquals("WEBP", String(raw, 8, 4, Charsets.US_ASCII))
        assertEquals("VP8L", String(raw, 12, 4, Charsets.US_ASCII))
        assertEquals(0x2F, raw[20].toInt() and 0xFF)
        val bits = (raw[21].toInt() and 0xFF) or
            ((raw[22].toInt() and 0xFF) shl 8) or
            ((raw[23].toInt() and 0xFF) shl 16) or
            ((raw[24].toInt() and 0xFF) shl 24)
        val w = (bits and 0x3FFF) + 1
        val h = ((bits ushr 14) and 0x3FFF) + 1
        val hasAlpha = ((bits ushr 28) and 1) == 1
        assertEquals("${file.path} width", expectedWidth, w)
        assertEquals("${file.path} height", expectedHeight, h)
        assertTrue("${file.path} must contain alpha channel", hasAlpha)
    }

    private fun assertValidNinePatchBorder(label: String, image: BufferedImage) {
        val w = image.width
        val h = image.height
        assertTrue("$label invalid dimensions ${w}x$h", w > 4 && h > 4)
        for ((cx, cy) in listOf(0 to 0, (w - 1) to 0, 0 to (h - 1), (w - 1) to (h - 1))) {
            assertEquals("$label corner ($cx,$cy) must be transparent", 0, image.getRGB(cx, cy))
        }
        fun edgeMarks(coords: List<Pair<Int, Int>>, edgeName: String): List<Int> {
            val marks = mutableListOf<Int>()
            for ((index, pt) in coords.withIndex()) {
                val pixel = image.getRGB(pt.first, pt.second)
                assertTrue(
                    "$label $edgeName has illegal border pixel 0x${Integer.toHexString(pixel)} at $pt",
                    pixel == 0 || pixel == 0xFF000000.toInt(),
                )
                if (pixel == 0xFF000000.toInt()) marks.add(index)
            }
            assertTrue("$label $edgeName missing 9-patch mark", marks.isNotEmpty())
            assertEquals("$label $edgeName must be a single contiguous black run", marks.size, marks.last() - marks.first() + 1)
            return marks
        }
        val topMarks = edgeMarks((1 until w - 1).map { it to 0 }, "top")
        val leftMarks = edgeMarks((1 until h - 1).map { 0 to it }, "left")
        val bottomMarks = edgeMarks((1 until w - 1).map { it to (h - 1) }, "bottom")
        val rightMarks = edgeMarks((1 until h - 1).map { (w - 1) to it }, "right")
        assertTrue("$label top stretch must stay inside content span", topMarks.first() > 0 && topMarks.last() < w - 3)
        assertTrue("$label left stretch must stay inside content span", leftMarks.first() > 0 && leftMarks.last() < h - 3)
        assertEquals("$label bottom padding mark must span full width", w - 2, bottomMarks.size)
        assertEquals("$label right padding mark must span full height", h - 2, rightMarks.size)
    }

    private fun sampleVerticalInterior(image: BufferedImage, steps: Int = 10): List<Color> {
        val x = image.width / 2
        val topY = 9
        val bottomY = image.height - 10
        assertTrue("Surface too short to sample interior", bottomY >= topY)
        return (0..steps).map { step ->
            val y = (topY + (bottomY - topY) * step.toDouble() / steps).roundToInt()
            Color(image.getRGB(x, y).toLong() and 0xFFFFFFFFL)
        }
    }

    private fun assertContrast(label: String, foreground: Color, background: Color, minimum: Double) {
        val fg = foreground.compositeOver(background).luminance()
        val bg = background.luminance()
        val ratio = (maxOf(fg, bg) + .05) / (minOf(fg, bg) + .05)
        assertTrue("$label ratio=$ratio minimum=$minimum", ratio >= minimum)
    }

    @Test
    fun pureWhiteAndLowFxSurfacesHaloIconsAndPickerPreviewsMeetAllSpecs() {
        for (name in surfaceNames) {
            assertFalse("Legacy shape conflicts with 9-patch: $name", File(resources, "drawable/$name.xml").exists())
            assertFalse("Legacy night shape conflicts with 9-patch: $name", File(resources, "drawable-night/$name.xml").exists())
        }
        for (dead in removedSurfaces) {
            assertFalse("Redundant surface must be removed: $dead", File(resources, "drawable-xxxhdpi/$dead.9.png").exists())
            assertFalse("Redundant night surface must be removed: $dead", File(resources, "drawable-night-xxxhdpi/$dead.9.png").exists())
        }
        for (dot in listOf("attention", "failed", "running")) {
            assertFalse("Status dot drawable should be removed: $dot", File(resources, "drawable/widget_status_dot_$dot.xml").exists())
        }
        for (brand in removedBadgeBrands) {
            assertFalse("Boxed badge must be removed: $brand", File(resources, "drawable/widget_badge_bg_$brand.xml").exists())
        }
        for (suffix in listOf("", "-night")) {
            for (icon in haloIcons) {
                assertValidLosslessWebp(File(resources, "drawable$suffix-xxxhdpi/ic_halo_agent_$icon.webp"), 256, 256, 48 * 1024)
            }
        }
        var totalPreviewBytes = 0L
        for (suffix in listOf("", "-night")) {
            for ((name, dims) in previewSpecs) {
                val file = File(resources, "drawable$suffix-nodpi/$name.webp")
                assertValidLosslessWebp(file, dims.first, dims.second, 64 * 1024)
                totalPreviewBytes += file.length()
            }
        }
        assertTrue("8 preview assets total $totalPreviewBytes exceeds 320KB", totalPreviewBytes <= 320L * 1024L)

        for (suffix in listOf("", "-night")) {
            val palette = palette(suffix)
            val rightZoneSamples = sampleVerticalInterior(readNinePatch(suffix, "widget_single_right_zone_pure_white_bg"))
            for (prefix in listOf("widget_", "widget_single_")) {
                for (material in listOf("pure_white", "low_fx")) {
                    val samples = sampleVerticalInterior(readNinePatch(suffix, "$prefix${material}_bg"))
                    if (material == "low_fx") {
                        for (sample in samples) assertEquals("values$suffix $prefix$material must be opaque", 1f, sample.alpha, 0f)
                    } else {
                        for (sample in samples) assertTrue("values$suffix $prefix$material stays solid", sample.alpha >= 0.97f)
                    }
                    val trayKey = if (material == "pure_white") "widget_pure_white_metric_bg" else "widget_metric_bg"
                    for ((paperName, paper) in extremeWallpapers) for ((step, surfacePixel) in samples.withIndex()) {
                        val card = surfacePixel.compositeOver(paper)
                        val label = "values$suffix $prefix$material $paperName step=$step"
                        assertContrast("$label header primary", palette.getValue("text_primary"), card, 7.0)
                        val strip = palette.getValue(trayKey).compositeOver(card)
                        for (background in listOf(card, strip)) {
                            for (name in foregrounds) {
                                val minimum = when {
                                    name == "text_primary" -> 7.0
                                    name in semanticTints -> 4.5
                                    else -> 6.0
                                }
                                assertContrast("$label $name on $background", palette.getValue(name), background, minimum)
                            }
                        }
                        for (name in semanticTints) {
                            val tint = palette.getValue("${name}_soft").compositeOver(card)
                            assertContrast("$label $name on its tint", palette.getValue(name), tint, 4.5)
                            assertContrast("$label secondary text on $name tint", palette.getValue("text_secondary"), tint, 4.5)
                        }
                        assertContrast("$label online dot", palette.getValue("widget_running_marker"), card, 3.0)
                        for (marker in markers) assertContrast("$label $marker", palette.getValue(marker), strip, 3.0)

                        if (prefix == "widget_single_") {
                            val rightZone = rightZoneSamples[step].compositeOver(card)
                            assertContrast("$label right zone secondary", palette.getValue("text_secondary"), rightZone, 6.0)
                            assertContrast("$label right zone stale", palette.getValue("stale"), rightZone, 4.5)
                            assertContrast("$label right zone online dot", palette.getValue("widget_running_marker"), rightZone, 3.0)
                        } else {
                            for ((rowBgName, semName) in listOf(
                                "widget_row_attention_bg" to "attention",
                                "widget_row_failed_bg" to "failed",
                            )) {
                                val rowBg = palette.getValue(rowBgName).compositeOver(strip)
                                assertContrast("$label $rowBgName primary", palette.getValue("text_primary"), rowBg, 7.0)
                                assertContrast("$label $rowBgName secondary", palette.getValue("text_secondary"), rowBg, 6.0)
                                assertContrast("$label $rowBgName $semName", palette.getValue(semName), rowBg, 4.5)
                            }
                        }
                    }
                }
            }
        }
    }
}
