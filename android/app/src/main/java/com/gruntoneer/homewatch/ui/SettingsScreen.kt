package com.gruntoneer.homewatch.ui

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.gruntoneer.homewatch.AlertService
import com.gruntoneer.homewatch.Api
import com.gruntoneer.homewatch.BuildConfig
import kotlinx.coroutines.launch

private val KINDS = listOf(
    "unknown" to "Unknown faces only",
    "people" to "Any person (known or unknown)",
    "all" to "Everything the cameras detect",
)

@Composable
fun SettingsScreen(api: Api, modifier: Modifier, onSignedOut: () -> Unit) {
    val context = LocalContext.current
    val s = api.session
    var alertsOn by remember { mutableStateOf(s.alertsOn) }
    var kind by remember { mutableStateOf(s.alertKind) }
    val scope = rememberCoroutineScope()

    fun setAlerts(on: Boolean) {
        alertsOn = on
        s.alertsOn = on
        AlertService.sync(context)
    }
    val askPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        setAlerts(granted)
    }

    Column(modifier.fillMaxSize().statusBarsPadding().verticalScroll(rememberScrollState()).padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("Settings", style = MaterialTheme.typography.titleLarge)

        Text("Alerts", style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.primary)
        Row(Modifier.fillMaxWidth().clickable { if (alertsOn) setAlerts(false) else turnOn(context, { askPermission.launch(it) }, { setAlerts(it) }) },
            verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text("Notify me on this phone")
                Text("HomeWatch checks for new events every few seconds while this is on.",
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Switch(checked = alertsOn, onCheckedChange = { if (it) turnOn(context, { askPermission.launch(it) }, { setAlerts(it) }) else setAlerts(false) })
        }
        if (alertsOn) {
            Column {
                Text("Notify me about", style = MaterialTheme.typography.labelLarge)
                KINDS.forEach { (key, label) ->
                    Row(Modifier.fillMaxWidth().selectable(kind == key) { kind = key; s.alertKind = key },
                        verticalAlignment = Alignment.CenterVertically) {
                        RadioButton(selected = kind == key, onClick = null)
                        Text(label, Modifier.padding(start = 8.dp, top = 10.dp, bottom = 10.dp))
                    }
                }
            }
            TextButton(onClick = {
                context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
            }) { Text("Alerts late? Let HomeWatch run in the background") }
        }

        HorizontalDivider()
        Text("Connection", style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.primary)
        Text(s.serverName, style = MaterialTheme.typography.bodyLarge)
        Text(s.server, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        TextButton(onClick = {
            context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(s.server)))
        }) { Text("Open the full HomeWatch page in the browser") }
        OutlinedButton(onClick = {
            scope.launch {
                api.signOut()
                AlertService.sync(context)
                onSignedOut()
            }
        }) { Text("Sign out of this phone") }

        HorizontalDivider()
        Text("HomeWatch for Android ${BuildConfig.VERSION_NAME}", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text("Provided as is, without warranty. Use with care.", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

private fun turnOn(context: android.content.Context, ask: (String) -> Unit, set: (Boolean) -> Unit) {
    if (Build.VERSION.SDK_INT >= 33 &&
        ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
    ) ask(Manifest.permission.POST_NOTIFICATIONS) else set(true)
}
