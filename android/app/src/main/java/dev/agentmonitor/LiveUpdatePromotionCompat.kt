package dev.agentmonitor

import android.os.Build

/** Android 16.0 accepts the promotion extra but does not expose the builder setter. */
internal inline fun requestLiveUpdatePromotion(
    sdkInt: Int, sdkIntFull: () -> Int, shortText: String,
    putExtra: (String, Boolean) -> Unit, setRequest: (Boolean) -> Unit, setShortText: (String) -> Unit,
) {
    if (sdkInt < 36) return
    if (sdkIntFull() >= Build.VERSION_CODES_FULL.BAKLAVA_1) {
        setRequest(true)
    } else {
        putExtra("android.requestPromotedOngoing", true)
    }
    setShortText(shortText)
}
