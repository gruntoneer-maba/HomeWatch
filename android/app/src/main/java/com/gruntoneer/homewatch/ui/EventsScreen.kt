package com.gruntoneer.homewatch.ui

import android.graphics.Bitmap
import android.text.format.DateUtils
import androidx.annotation.OptIn
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Star
import androidx.compose.material.icons.outlined.Star
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.AssistChip
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import androidx.media3.ui.PlayerView
import com.gruntoneer.homewatch.Api
import com.gruntoneer.homewatch.Event
import com.gruntoneer.homewatch.SignedOutException
import kotlinx.coroutines.launch
import java.io.IOException

private val FILTERS = listOf("all" to "All", "people" to "People", "unknown" to "Unknown faces", "starred" to "Starred")

fun whenText(context: android.content.Context, ev: Event): String {
    val ms = (ev.started * 1000).toLong()
    val ago = DateUtils.getRelativeTimeSpanString(ms, System.currentTimeMillis(), DateUtils.MINUTE_IN_MILLIS)
    return "$ago · " + DateUtils.formatDateTime(context, ms, DateUtils.FORMAT_SHOW_TIME)
}

@Composable
fun Thumb(api: Api, ev: Event, modifier: Modifier) {
    var bmp by remember(ev.id) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(ev.id) {
        if (ev.hasSnapshot) bmp = try { api.snapshot(ev.id) } catch (e: IOException) { null }
    }
    Box(modifier.background(MaterialTheme.colorScheme.surfaceVariant)) {
        bmp?.let { Image(it.asImageBitmap(), null, Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
    }
}

@Composable
fun EventsScreen(api: Api, modifier: Modifier, onOpen: (Long) -> Unit, onSignedOut: () -> Unit) {
    var filter by rememberSaveable { mutableStateOf("all") }
    val events = remember(filter) { mutableStateListOf<Event>() }
    var loading by remember(filter) { mutableStateOf(false) }
    var done by remember(filter) { mutableStateOf(false) }
    var error by remember(filter) { mutableStateOf<String?>(null) }
    val scope = rememberCoroutineScope()
    val list = rememberLazyListState()

    fun more() {
        if (loading || done) return
        loading = true
        scope.launch {
            try {
                val page = api.events(before = events.lastOrNull()?.id, filter = filter)
                events.addAll(page)
                done = page.size < 30
                error = null
            } catch (e: SignedOutException) {
                onSignedOut()
            } catch (e: IOException) {
                error = e.message ?: "Can't reach HomeWatch"
            } finally {
                loading = false
            }
        }
    }

    LaunchedEffect(filter) { more() }
    val nearEnd by remember { derivedStateOf {
        val last = list.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
        last >= list.layoutInfo.totalItemsCount - 5
    } }
    LaunchedEffect(nearEnd, events.size) { if (nearEnd && events.isNotEmpty()) more() }

    Column(modifier.fillMaxSize().statusBarsPadding()) {
        Text("Events", style = MaterialTheme.typography.titleLarge, modifier = Modifier.padding(start = 16.dp, top = 12.dp))
        LazyRow(contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            items(FILTERS) { (key, label) ->
                FilterChip(selected = filter == key, onClick = { filter = key }, label = { Text(label) })
            }
        }
        if (events.isEmpty() && error != null) { Problem(error!!) { more() }; return@Column }
        if (events.isEmpty() && done) { Problem("No events here yet.") { done = false; more() }; return@Column }
        LazyColumn(state = list, contentPadding = PaddingValues(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            items(events, key = { it.id }) { ev ->
                Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).clickable { onOpen(ev.id) }
                    .background(MaterialTheme.colorScheme.surfaceContainer), verticalAlignment = Alignment.CenterVertically) {
                    Thumb(api, ev, Modifier.width(132.dp).aspectRatio(16f / 9f))
                    Column(Modifier.weight(1f).padding(horizontal = 12.dp, vertical = 8.dp)) {
                        Text(ev.summary(), style = MaterialTheme.typography.titleSmall, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            color = if (ev.unknownFaces > 0) Alert else MaterialTheme.colorScheme.onSurface)
                        Text(ev.camera, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                        Text(whenText(LocalContext.current, ev), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    if (ev.starred) Icon(Icons.Filled.Star, "Starred", Modifier.padding(end = 10.dp), tint = MaterialTheme.colorScheme.primary)
                }
            }
            if (loading) item { Box(Modifier.fillMaxWidth().padding(16.dp), contentAlignment = Alignment.Center) { CircularProgressIndicator() } }
        }
    }
}

@OptIn(UnstableApi::class)
@Composable
private fun ClipPlayer(api: Api, eventId: Long, modifier: Modifier) {
    val context = LocalContext.current
    val player = remember(eventId) {
        val http = DefaultHttpDataSource.Factory()
            .setDefaultRequestProperties(mapOf("Authorization" to api.authHeader))
            .setConnectTimeoutMs(8000)
        ExoPlayer.Builder(context).setMediaSourceFactory(DefaultMediaSourceFactory(http)).build().apply {
            setMediaItem(MediaItem.fromUri(api.url("/media/clip/$eventId")))
            prepare()
            playWhenReady = true
        }
    }
    DisposableEffect(player) { onDispose { player.release() } }
    AndroidView(factory = { PlayerView(it).apply { this.player = player; setShowNextButton(false); setShowPreviousButton(false) } },
        modifier = modifier.background(Color.Black))
}

@Composable
fun EventScreen(api: Api, id: Long, onBack: () -> Unit, onSignedOut: () -> Unit) {
    var ev by remember(id) { mutableStateOf<Event?>(null) }
    var error by remember(id) { mutableStateOf<String?>(null) }
    var confirmDelete by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(id) {
        try { ev = api.event(id) }
        catch (e: SignedOutException) { onSignedOut() }
        catch (e: IOException) { error = e.message ?: "Can't load this event" }
    }
    Column(Modifier.fillMaxSize().background(MaterialTheme.colorScheme.background).systemBarsPadding()) {
        Row(Modifier.fillMaxWidth().padding(4.dp), verticalAlignment = Alignment.CenterVertically) {
            IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back") }
            Text(ev?.camera ?: "Event", style = MaterialTheme.typography.titleMedium, modifier = Modifier.weight(1f))
            ev?.let { e ->
                IconButton(onClick = {
                    scope.launch {
                        try { ev = e.copy(starred = api.setStarred(e.id, !e.starred)) } catch (_: IOException) { }
                    }
                }) { Icon(if (e.starred) Icons.Filled.Star else Icons.Outlined.Star, if (e.starred) "Unstar" else "Star") }
                IconButton(onClick = { confirmDelete = true }) { Icon(Icons.Filled.Delete, "Delete") }
            }
        }
        val e = ev
        if (e == null) {
            if (error != null) Problem(error!!) { onBack() }
            else Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { CircularProgressIndicator() }
            return@Column
        }
        Column(Modifier.verticalScroll(rememberScrollState())) {
            if (e.hasClip) ClipPlayer(api, e.id, Modifier.fillMaxWidth().aspectRatio(16f / 9f))
            else Thumb(api, e, Modifier.fillMaxWidth().aspectRatio(16f / 9f))
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(e.summary(), style = MaterialTheme.typography.titleLarge)
                Text("${e.camera} · ${whenText(LocalContext.current, e)}", color = MaterialTheme.colorScheme.onSurfaceVariant)
                if (e.ended != null) Text("Lasted ${(e.ended - e.started).toInt()} s", color = MaterialTheme.colorScheme.onSurfaceVariant)
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    (e.people + e.labels).distinct().take(6).forEach { AssistChip(onClick = {}, label = { Text(it) }) }
                }
                if (e.unknownFaceIds.isNotEmpty()) {
                    Spacer(Modifier.height(4.dp))
                    Text("Unknown faces", style = MaterialTheme.typography.titleSmall)
                    Text("Name them on the HomeWatch computer, under Faces.", style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                    LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        items(e.unknownFaceIds) { fid -> Face(api, fid) }
                    }
                }
            }
        }
    }
    if (confirmDelete) AlertDialog(
        onDismissRequest = { confirmDelete = false },
        title = { Text("Delete this event?") },
        text = { Text("The clip and pictures are deleted from HomeWatch too.") },
        confirmButton = { TextButton(onClick = {
            confirmDelete = false
            scope.launch { try { api.delete(id); onBack() } catch (_: IOException) { } }
        }) { Text("Delete") } },
        dismissButton = { TextButton(onClick = { confirmDelete = false }) { Text("Cancel") } },
    )
}

@Composable
private fun Face(api: Api, id: Long) {
    var bmp by remember(id) { mutableStateOf<Bitmap?>(null) }
    LaunchedEffect(id) { bmp = try { api.unknownFace(id) } catch (e: IOException) { null } }
    Box(Modifier.size(88.dp).clip(RoundedCornerShape(10.dp)).background(MaterialTheme.colorScheme.surfaceVariant)) {
        bmp?.let { Image(it.asImageBitmap(), "Unknown face", Modifier.fillMaxSize(), contentScale = ContentScale.Crop) }
    }
}
