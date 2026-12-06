package dev.agentmonitor

import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import java.nio.ByteBuffer

internal fun extractLuminancePlane(
    buffer: ByteBuffer,
    width: Int,
    height: Int,
    rowStride: Int,
    pixelStride: Int,
): ByteArray? {
    if (width <= 0 || height <= 0 || rowStride <= 0 || pixelStride <= 0) return null
    val rowSpan = (width - 1).toLong() * pixelStride + 1L
    val pixels = width.toLong() * height.toLong()
    if (rowStride.toLong() < rowSpan || pixels > 16_000_000L) return null
    val slice = buffer.duplicate()
    val available = slice.remaining()
    val requiredTail = (height - 1).toLong() * rowStride + rowSpan
    if (requiredTail > available.toLong()) return null

    val output = ByteArray(pixels.toInt())
    if (pixelStride == 1 && rowStride == width) {
        slice.get(output, 0, output.size)
        return output
    }
    val rowBuffer = ByteArray(rowStride)
    val basePos = slice.position()
    for (row in 0 until height) {
        val rowOffset = basePos + row * rowStride
        slice.position(rowOffset)
        val readCount = minOf(rowStride, slice.remaining())
        slice.get(rowBuffer, 0, readCount)
        val destOffset = row * width
        if (pixelStride == 1) {
            System.arraycopy(rowBuffer, 0, output, destOffset, width)
        } else {
            for (col in 0 until width) {
                output[destOffset + col] = rowBuffer[col * pixelStride]
            }
        }
    }
    return output
}

internal class QrCodeFrameDecoder {
    private val reader = MultiFormatReader().apply {
        setHints(
            mapOf(
                DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE),
                DecodeHintType.TRY_HARDER to true,
                DecodeHintType.CHARACTER_SET to "UTF-8",
            ),
        )
    }

    fun decodeLuminance(luminance: ByteArray, width: Int, height: Int): String? {
        if (width <= 0 || height <= 0) return null
        val pixels = width.toLong() * height.toLong()
        if (pixels > 16_000_000L || luminance.size.toLong() < pixels) return null
        val source = PlanarYUVLuminanceSource(
            luminance,
            width,
            height,
            0,
            0,
            width,
            height,
            false,
        )
        return try {
            reader.decodeWithState(BinaryBitmap(HybridBinarizer(source))).text
        } catch (_: NotFoundException) {
            try {
                reader.decodeWithState(BinaryBitmap(HybridBinarizer(source.invert()))).text
            } catch (_: NotFoundException) {
                null
            }
        } catch (_: RuntimeException) {
            null
        } finally {
            reader.reset()
        }
    }
}
