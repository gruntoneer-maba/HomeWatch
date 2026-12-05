package com.gruntoneer.homewatch.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val Teal = Color(0xFF0F5C5C)
val Mint = Color(0xFF7FD1B9)
val Cream = Color(0xFFE8F4F0)
val Alert = Color(0xFFE5484D)

private val Dark = darkColorScheme(
    primary = Mint, onPrimary = Color(0xFF00201A),
    primaryContainer = Teal, onPrimaryContainer = Cream,
    secondary = Color(0xFFB1CCC4), onSecondary = Color(0xFF1C3530),
    background = Color(0xFF0D1413), onBackground = Color(0xFFDDE4E1),
    surface = Color(0xFF0D1413), onSurface = Color(0xFFDDE4E1),
    surfaceVariant = Color(0xFF1B2523), onSurfaceVariant = Color(0xFFBFC9C5),
    surfaceContainer = Color(0xFF161F1D), surfaceContainerHigh = Color(0xFF1F2927),
    error = Color(0xFFFFB4AB),
)

private val Light = lightColorScheme(
    primary = Teal, onPrimary = Color.White,
    primaryContainer = Color(0xFFB4EEDD), onPrimaryContainer = Color(0xFF00201A),
    secondary = Color(0xFF4A635D),
    background = Color(0xFFF5FBF8), onBackground = Color(0xFF161D1B),
    surface = Color(0xFFF5FBF8), onSurface = Color(0xFF161D1B),
    surfaceVariant = Color(0xFFDBE5E0), onSurfaceVariant = Color(0xFF3F4946),
    surfaceContainer = Color(0xFFEAF0ED), surfaceContainerHigh = Color(0xFFE4EAE7),
)

@Composable
fun HomeWatchTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = if (isSystemInDarkTheme()) Dark else Light, content = content)
}
