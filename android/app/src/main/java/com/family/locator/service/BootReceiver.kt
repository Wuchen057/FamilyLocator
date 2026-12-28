package com.family.locator.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import com.family.locator.data.PrefsManager

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED) {
            val prefs = PrefsManager(context)
            if (prefs.trackingEnabled && PrefsManager.isValidHttpUrl(prefs.gpsUrl)) {
                LocationTrackingService.start(context)
            }
        }
    }
}
