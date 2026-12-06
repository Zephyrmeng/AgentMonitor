package dev.agentmonitor

import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import java.nio.ByteBuffer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Test

class QrCodeDecoderTest {

    @Test
    fun decodesFullV2PairingQrFromContiguousAndStridedYuvBuffers() {
        val uri = "agentmonitor://pair?v=2&id=830ff514-d524-4ef9-b9c7-9071496ff45c" +
            "&name=Mac+Studio&host=192.168.31.70&port=8765" +
            "&fp=sha256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
            "&s=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBA&exp=1999999999"
        val size = 320
        val matrix = QRCodeWriter().encode(
            uri,
            BarcodeFormat.QR_CODE,
            size,
            size,
            mapOf(EncodeHintType.MARGIN to 4, EncodeHintType.CHARACTER_SET to "UTF-8"),
        )
        val contiguous = ByteArray(size * size)
        for (y in 0 until size) {
            for (x in 0 until size) {
                contiguous[y * size + x] = if (matrix.get(x, y)) 16.toByte() else 235.toByte()
            }
        }

        val decoder = QrCodeFrameDecoder()
        val direct = extractLuminancePlane(ByteBuffer.wrap(contiguous), size, size, rowStride = size, pixelStride = 1)
        assertNotNull(direct)
        assertEquals(uri, decoder.decodeLuminance(direct!!, size, size))

        // Simulate Qualcomm/Xiaomi padded rowStride and interleaved pixelStride=2.
        val pixelStride = 2
        val rowStride = size * pixelStride + 32
        val strided = ByteArray(rowStride * size) { 0x7F }
        for (y in 0 until size) {
            for (x in 0 until size) {
                strided[y * rowStride + x * pixelStride] = contiguous[y * size + x]
            }
        }
        val extracted = extractLuminancePlane(
            ByteBuffer.wrap(strided),
            width = size,
            height = size,
            rowStride = rowStride,
            pixelStride = pixelStride,
        )
        assertNotNull(extracted)
        assertEquals(uri, decoder.decodeLuminance(extracted!!, size, size))

        // Inverted polarity QR (e.g. dark mode screen glare) still decodes.
        val inverted = ByteArray(contiguous.size) { i -> (255 - (contiguous[i].toInt() and 0xFF)).toByte() }
        assertEquals(uri, decoder.decodeLuminance(inverted, size, size))
    }

    @Test
    fun rejectsMalformedBufferDimensionsGracefully() {
        val decoder = QrCodeFrameDecoder()
        assertNull(extractLuminancePlane(ByteBuffer.allocate(10), 0, 10, 10, 1))
        assertNull(extractLuminancePlane(ByteBuffer.allocate(10), 8, 8, 8, 1))
        assertNull(decoder.decodeLuminance(ByteArray(16), 8, 8))
        assertNull(decoder.decodeLuminance(ByteArray(64) { 128.toByte() }, 8, 8))
    }

    @Test
    fun rejectsInvalidRowStrideAndOversizedDimensions() {
        assertNull(extractLuminancePlane(ByteBuffer.allocate(20), width = 8, height = 2, rowStride = 4, pixelStride = 1))
        assertNull(extractLuminancePlane(ByteBuffer.allocate(32), width = 8, height = 2, rowStride = 8, pixelStride = 2))
        assertNull(extractLuminancePlane(ByteBuffer.allocate(64), width = 5000, height = 5000, rowStride = 5000, pixelStride = 1))
        val exact = extractLuminancePlane(ByteBuffer.allocate(30), width = 8, height = 2, rowStride = 15, pixelStride = 2)
        assertNotNull(exact)
        assertEquals(16, exact!!.size)
    }
}
