package dev.agentmonitor

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.compositeOver
import androidx.compose.ui.graphics.luminance
import java.io.File
import javax.xml.parsers.DocumentBuilderFactory
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import org.w3c.dom.Element

class WidgetPaletteContrastTest {
    private val resources = File("src/main/res")
    private val parser = DocumentBuilderFactory.newInstance().newDocumentBuilder()
    private val foregrounds = listOf("text_primary", "text_secondary", "text_tertiary", "running",
        "failed", "attention", "ended", "stale")
    private val semanticTints = listOf("running", "failed", "attention", "ended", "stale")
    private val markers = listOf("widget_running_marker", "widget_attention_marker", "widget_failed_marker")

    private fun palette(suffix: String): Map<String, Color> {
        val entries = parser.parse(File(resources, "values$suffix/colors.xml")).getElementsByTagName("color")
        return (0 until entries.length).associate { index ->
            val node = entries.item(index) as Element
            val hex = node.textContent.trim().removePrefix("#")
            val argb = if (hex.length == 6) "FF$hex" else hex
            node.getAttribute("name") to Color(argb.toLong(16))
        }
    }

    private fun mix(start: Color, end: Color, t: Float): Color {
        fun blend(a: Float, b: Float) = a + (b - a) * t
        return Color(blend(start.red, end.red), blend(start.green, end.green),
            blend(start.blue, end.blue), blend(start.alpha, end.alpha))
    }

    private fun assertContrast(label: String, foreground: Color, background: Color, minimum: Double) {
        val fg = foreground.compositeOver(background).luminance()
        val bg = background.luminance()
        val ratio = (maxOf(fg, bg) + .05) / (minOf(fg, bg) + .05)
        assertTrue("$label ratio=$ratio minimum=$minimum", ratio >= minimum)
    }

    @Test
    fun actualDayAndNightDrawableLayersMeetContrastAcrossWallpapers() {
        for (suffix in listOf("", "-night")) {
            val palette = palette(suffix)
            fun color(node: Element, attr: String) =
                palette.getValue(node.getAttribute("android:$attr").removePrefix("@color/"))

            for (material in listOf("translucent", "clear", "low_fx")) {
                val root = parser.parse(File(resources, "drawable$suffix/widget_${material}_bg.xml")).documentElement
                val gradients = root.getElementsByTagName("gradient")
                if (material == "low_fx") {
                    assertEquals("shape", root.tagName)
                    assertEquals(0, gradients.length)
                } else {
                    assertEquals("layer-list", root.tagName)
                    assertEquals(2, root.getElementsByTagName("item").length)
                    assertEquals(2, gradients.length)
                }
                for (paper in listOf(Color.Black, Color.White)) for (step in 0..10) {
                    var card = paper
                    for (index in 0 until gradients.length) {
                        val layer = gradients.item(index) as Element
                        val tint = mix(color(layer, "startColor"), color(layer, "endColor"), step / 10f)
                        card = tint.compositeOver(card)
                    }
                    if (material == "low_fx") {
                        val fill = color(root.getElementsByTagName("solid").item(0) as Element, "color")
                        assertEquals(1f, fill.alpha, 0f)
                        card = fill.compositeOver(paper)
                    }
                    val label = "values$suffix $material $paper step=$step"
                    assertContrast("$label dual times on header", palette.getValue("text_primary"), card, 7.0)
                    val strip = palette.getValue("widget_metric_bg").compositeOver(card)
                    for (background in listOf(card, strip)) {
                        for (name in foregrounds) {
                            val minimum = if (name in semanticTints) 4.5 else 6.7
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
                }
            }
        }
    }
}
