package com.gruntoneer.homewatch

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.IOException

/**
 * Keeps asking HomeWatch for new events every few seconds and shows a notification for the ones
 * the user wants. A notification stays in the shade while it runs (Android requires it); it can
 * be hidden from the phone's notification settings for the "Watching" channel.
 */
class AlertService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var loop: Job? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val api = Api.get(this)
        if (!api.session.signedIn || !api.session.alertsOn) {
            stopSelf()
            return START_NOT_STICKY
        }
        Notifications.channels(this)
        val type = if (Build.VERSION.SDK_INT >= 34) ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE else 0
        ServiceCompat.startForeground(this, Notifications.WATCHING_ID, Notifications.watching(this, "Connecting…"), type)
        if (loop?.isActive != true) loop = scope.launch { watch(api) }
        return START_STICKY
    }

    private suspend fun watch(api: Api) {
        val s = api.session
        var connected: Boolean? = null
        while (scope.isActive) {
            try {
                val (events, cursor) = api.alertsBlocking(if (s.lastAlertId >= 0) s.lastAlertId else null)
                for (ev in events) if (wanted(ev, s.alertKind)) Notifications.event(this, api, ev)
                s.lastAlertId = cursor
                if (connected != true) {
                    connected = true
                    Notifications.updateWatching(this, "Watching ${s.serverName}")
                }
                delay(POLL_MS)
            } catch (e: SignedOutException) {
                s.signOut()
                Notifications.signedOut(this)
                stopSelf()
                return
            } catch (e: IOException) {
                if (connected != false) {
                    connected = false
                    Notifications.updateWatching(this, "Can't reach ${s.serverName}. Retrying…")
                }
                delay(RETRY_MS)
            } catch (e: Exception) {
                delay(RETRY_MS)
            }
        }
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    companion object {
        const val POLL_MS = 6_000L
        const val RETRY_MS = 20_000L

        fun wanted(ev: Event, kind: String) = when (kind) {
            "unknown" -> ev.unknownFaces > 0
            "people" -> ev.unknownFaces > 0 || ev.people.isNotEmpty() || "person" in ev.labels
            else -> true
        }

        fun sync(context: Context) {
            val s = Api.get(context).session
            val i = Intent(context, AlertService::class.java)
            if (s.signedIn && s.alertsOn) ContextCompat.startForegroundService(context, i)
            else context.stopService(i)
        }
    }
}

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            try { AlertService.sync(context) } catch (_: Exception) { }
        }
    }
}

object Notifications {
    const val WATCHING_ID = 1
    private const val CH_WATCHING = "watching"
    private const val CH_ALERTS = "alerts"
    const val EXTRA_EVENT = "event_id"

    fun channels(context: Context) {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CH_WATCHING, "Watching", NotificationManager.IMPORTANCE_MIN).apply {
            description = "Shown while HomeWatch checks for alerts. You can hide it."
        })
        nm.createNotificationChannel(NotificationChannel(CH_ALERTS, "Camera alerts", NotificationManager.IMPORTANCE_HIGH).apply {
            description = "People, unknown faces and other events from your cameras"
        })
    }

    private fun open(context: Context, eventId: Long?): PendingIntent {
        val i = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            if (eventId != null) putExtra(EXTRA_EVENT, eventId)
        }
        return PendingIntent.getActivity(context, (eventId ?: 0L).toInt(), i,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    }

    fun watching(context: Context, text: String): Notification =
        NotificationCompat.Builder(context, CH_WATCHING)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("HomeWatch alerts are on")
            .setContentText(text)
            .setOngoing(true)
            .setSilent(true)
            .setContentIntent(open(context, null))
            .build()

    fun updateWatching(context: Context, text: String) {
        if (allowed(context)) NotificationManagerCompat.from(context).notify(WATCHING_ID, watching(context, text))
    }

    fun event(context: Context, api: Api, ev: Event) {
        if (!allowed(context)) return
        val picture = if (ev.hasSnapshot) api.snapshotBlocking(ev.id) else null
        val title = when {
            ev.unknownFaces > 0 -> "Unknown face at ${ev.camera}"
            ev.people.isNotEmpty() -> "${ev.people.joinToString(", ")} at ${ev.camera}"
            "person" in ev.labels -> "Person at ${ev.camera}"
            else -> "${ev.summary()} at ${ev.camera}"
        }
        val b = NotificationCompat.Builder(context, CH_ALERTS)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle(title)
            .setContentText(ev.summary())
            .setWhen((ev.started * 1000).toLong())
            .setShowWhen(true)
            .setAutoCancel(true)
            .setCategory(NotificationCompat.CATEGORY_EVENT)
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setContentIntent(open(context, ev.id))
        if (picture != null) {
            b.setLargeIcon(picture)
            b.setStyle(NotificationCompat.BigPictureStyle().bigPicture(picture).bigLargeIcon(null as android.graphics.Bitmap?))
        }
        NotificationManagerCompat.from(context).notify((1000 + ev.id % 100_000).toInt(), b.build())
    }

    fun signedOut(context: Context) {
        if (!allowed(context)) return
        channels(context)
        NotificationManagerCompat.from(context).notify(2, NotificationCompat.Builder(context, CH_ALERTS)
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("HomeWatch signed this phone out")
            .setContentText("Alerts are off. Open the app to sign in again.")
            .setAutoCancel(true)
            .setContentIntent(open(context, null))
            .build())
    }

    private fun allowed(context: Context) = Build.VERSION.SDK_INT < 33 ||
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
}
