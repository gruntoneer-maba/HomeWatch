package com.gruntoneer.homewatch.ui

import android.graphics.Bitmap
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.SegmentedButton
import androidx.compose.material3.SegmentedButtonDefaults
import androidx.compose.material3.SingleChoiceSegmentedButtonRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import com.gruntoneer.homewatch.Api
import com.gruntoneer.homewatch.Overview
import com.gruntoneer.homewatch.SignedOutException
import kotlinx.coroutines.delay
import java.io.IOException

/** A camera picture that refreshes every [everyMs] while the app is on screen. */
@Composable
fun LivePicture(api: Api, slug: String, width: Int?, everyMs: Long, onSignedOut: () -> Unit,
                modifier: Modifier = Modifier, contentScale: ContentScale = ContentScale.Crop) {
    var bmp by remember(slug) { mutableStateOf<Bitmap?>(null) }
    var failed by remember(slug) { mutableStateOf(false) }
    val owner = LocalLifecycleOwner.current
    LaunchedEffect(slug, width, everyMs) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                try {
                    api.live(slug, width)?.let { bmp = it; failed = false }
                } catch (e: SignedOutException) {
                    onSignedOut(); return@repeatOnLifecycle
                } catch (e: IOException) {
                    failed = true
                }
                delay(if (failed) 3000 else everyMs)
            }
        }
    }
    Box(modifier.background(Color.Black), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = contentScale) }
        if (bmp == null && !failed) CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp, color = Color.White)
        if (failed && bmp == null) Text("No picture", color = Color.White.copy(alpha = .7f))
    }
}

@Composable
fun LiveScreen(api: Api, modifier: Modifier, onOpen: (String, String) -> Unit, onSignedOut: () -> Unit) {
    var overview by remember { mutableStateOf<Overview?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }
    var columns by remember { mutableIntStateOf(api.session.columns) }
    val owner = LocalLifecycleOwner.current
    LaunchedEffect(reload) {
        owner.lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                try { overview = api.overview(); error = null }
                catch (e: SignedOutException) { onSignedOut(); return@repeatOnLifecycle }
                catch (e: IOException) { error = e.message ?: "Can't reach HomeWatch" }
                delay(10_000)
            }
        }
    }
    Column(modifier.fillMaxSize().statusBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(api.session.serverName, style = MaterialTheme.typography.titleLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                overview?.let { o ->
                    val online = o.cameras.count { it.status == "online" }
                    val enabled = o.cameras.count { it.enabled }
                    Text("$online of $enabled cameras online · ${o.todayEvents} events today",
                        style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            SingleChoiceSegmentedButtonRow {
                listOf(1, 2, 3).forEachIndexed { i, n ->
                    SegmentedButton(selected = columns == n, onClick = { columns = n; api.session.columns = n },
                        shape = SegmentedButtonDefaults.itemShape(i, 3), icon = {}) { Text("$n") }
                }
            }
        }
        val o = overview
        when {
            o == null && error != null -> Problem(error!!) { reload++ }
            o == null -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
            o.cameras.none { it.enabled } -> Problem("No cameras yet. Add them on the HomeWatch computer.") { reload++ }
            else -> LazyVerticalGrid(GridCells.Fixed(columns), contentPadding = PaddingValues(12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                items(o.cameras.filter { it.enabled }, key = { it.slug }) { cam ->
                    Column(Modifier.clip(RoundedCornerShape(12.dp)).clickable { onOpen(cam.slug, cam.name) }) {
                        Box {
                            LivePicture(api, cam.slug, width = if (columns == 1) 960 else 480,
                                everyMs = if (columns == 1) 700L else 1500L, onSignedOut = onSignedOut,
                                modifier = Modifier.fillMaxWidth().aspectRatio(16f / 9f))
                            if (cam.recording) Box(Modifier.padding(8.dp).size(10.dp).clip(CircleShape).background(Alert))
                        }
                        Row(Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceContainer).padding(horizontal = 10.dp, vertical = 6.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Box(Modifier.size(8.dp).clip(CircleShape).background(
                                if (cam.status == "online") Mint else MaterialTheme.colorScheme.outline))
                            Spacer(Modifier.size(8.dp))
                            Text(cam.name, style = MaterialTheme.typography.labelLarge, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun Problem(message: String, onRetry: () -> Unit) {
    Column(Modifier.fillMaxSize().padding(32.dp), verticalArrangement = Arrangement.Center, horizontalAlignment = Alignment.CenterHorizontally) {
        Text(message, style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurfaceVariant)
        TextButton(onClick = onRetry) {
            Icon(Icons.Filled.Refresh, null); Spacer(Modifier.size(6.dp)); Text("Try again")
        }
    }
}

@Composable
fun CameraScreen(api: Api, slug: String, name: String, onBack: () -> Unit, onSignedOut: () -> Unit) {
    var scale by remember { mutableFloatStateOf(1f) }
    var dx by remember { mutableFloatStateOf(0f) }
    var dy by remember { mutableFloatStateOf(0f) }
    Box(Modifier.fillMaxSize().background(Color.Black)) {
        LivePicture(api, slug, width = null, everyMs = 200L, onSignedOut = onSignedOut, contentScale = ContentScale.Fit,
            modifier = Modifier.fillMaxSize()
                .pointerInput(Unit) {
                    detectTransformGestures { _, pan, zoom, _ ->
                        scale = (scale * zoom).coerceIn(1f, 5f)
                        if (scale == 1f) { dx = 0f; dy = 0f } else { dx += pan.x; dy += pan.y }
                    }
                }
                .graphicsLayer(scaleX = scale, scaleY = scale, translationX = dx, translationY = dy))
        Row(Modifier.systemBarsPadding().padding(4.dp).fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = Color.White) }
            Text(name, color = Color.White, style = MaterialTheme.typography.titleMedium)
        }
    }
}
