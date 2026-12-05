package com.gruntoneer.homewatch

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.List
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import com.gruntoneer.homewatch.ui.CameraScreen
import com.gruntoneer.homewatch.ui.EventScreen
import com.gruntoneer.homewatch.ui.EventsScreen
import com.gruntoneer.homewatch.ui.HomeWatchTheme
import com.gruntoneer.homewatch.ui.LiveScreen
import com.gruntoneer.homewatch.ui.SettingsScreen
import com.gruntoneer.homewatch.ui.SignInScreen

class MainActivity : ComponentActivity() {
    /** Event to open, from a tapped notification. */
    private val openEvent = mutableLongStateOf(-1L)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        readIntent(intent)
        val api = Api.get(this)
        AlertService.sync(this)
        setContent {
            HomeWatchTheme {
                var signedIn by remember { mutableStateOf(api.session.signedIn) }
                if (!signedIn) {
                    SignInScreen(api) { signedIn = true }
                } else {
                    Home(api, openEvent.longValue, onEventOpened = { openEvent.longValue = -1L },
                        onSignedOut = { signedIn = false; AlertService.sync(this) })
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        readIntent(intent)
    }

    private fun readIntent(intent: Intent?) {
        val id = intent?.getLongExtra(Notifications.EXTRA_EVENT, -1L) ?: -1L
        if (id > 0) openEvent.longValue = id
    }
}

private sealed interface Detail {
    data class Cam(val slug: String, val name: String) : Detail
    data class Ev(val id: Long) : Detail
}

@Composable
private fun Home(api: Api, openEvent: Long, onEventOpened: () -> Unit, onSignedOut: () -> Unit) {
    var tab by rememberSaveable { mutableStateOf(0) }
    var detail by remember { mutableStateOf<Detail?>(null) }
    LaunchedEffect(openEvent) {
        if (openEvent > 0) {
            detail = Detail.Ev(openEvent)
            tab = 1
            onEventOpened()
        }
    }
    BackHandler(enabled = detail != null) { detail = null }
    BackHandler(enabled = detail == null && tab != 0) { tab = 0 }

    val signedOut = { onSignedOut() }
    when (val d = detail) {
        is Detail.Cam -> { CameraScreen(api, d.slug, d.name, onBack = { detail = null }, onSignedOut = signedOut); return }
        is Detail.Ev -> { EventScreen(api, d.id, onBack = { detail = null }, onSignedOut = signedOut); return }
        null -> {}
    }
    Scaffold(bottomBar = {
        NavigationBar {
            NavItem(tab == 0, "Live", { Icon(Icons.Filled.Home, null) }) { tab = 0 }
            NavItem(tab == 1, "Events", { Icon(Icons.AutoMirrored.Filled.List, null) }) { tab = 1 }
            NavItem(tab == 2, "Settings", { Icon(Icons.Filled.Settings, null) }) { tab = 2 }
        }
    }) { pad ->
        val m = Modifier.padding(pad)
        when (tab) {
            0 -> LiveScreen(api, m, onOpen = { slug, name -> detail = Detail.Cam(slug, name) }, onSignedOut = signedOut)
            1 -> EventsScreen(api, m, onOpen = { detail = Detail.Ev(it) }, onSignedOut = signedOut)
            else -> SettingsScreen(api, m, onSignedOut = signedOut)
        }
    }
}

@Composable
private fun androidx.compose.foundation.layout.RowScope.NavItem(
    selected: Boolean, label: String, icon: @Composable () -> Unit, onClick: () -> Unit,
) = NavigationBarItem(selected = selected, onClick = onClick, icon = icon, label = { Text(label) })
