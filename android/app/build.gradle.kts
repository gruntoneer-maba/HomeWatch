plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Set by the GitHub workflow from the release number (e.g. 0.2.0.38 -> versionCode 38).
val hwVersionName = (findProperty("hwVersionName") as String?) ?: "0.2.0-dev"
val hwVersionCode = ((findProperty("hwVersionCode") as String?) ?: "1").toInt()

android {
    namespace = "com.gruntoneer.homewatch"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.gruntoneer.homewatch"
        minSdk = 26
        targetSdk = 35
        versionCode = hwVersionCode
        versionName = hwVersionName
    }

    signingConfigs {
        // A key kept with the code so every build can update the last one. Swap in your own
        // key (HW_KEYSTORE_* environment variables) before sharing the app with anyone else.
        create("sideload") {
            val custom = System.getenv("HW_KEYSTORE_FILE")
            storeFile = if (custom.isNullOrBlank()) file("sideload.keystore") else file(custom)
            storePassword = System.getenv("HW_KEYSTORE_PASSWORD") ?: "android"
            keyAlias = System.getenv("HW_KEY_ALIAS") ?: "androiddebugkey"
            keyPassword = System.getenv("HW_KEY_PASSWORD") ?: "android"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("sideload")
        }
        debug {
            signingConfig = signingConfigs.getByName("sideload")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

dependencies {
    val composeBom = platform("androidx.compose:compose-bom:2024.12.01")
    implementation(composeBom)
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.foundation:foundation")
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.material:material-icons-core")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.lifecycle:lifecycle-runtime-ktx:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
    implementation("androidx.security:security-crypto:1.1.0-alpha06")
    implementation("androidx.media3:media3-exoplayer:1.5.0")
    implementation("androidx.media3:media3-ui:1.5.0")
}
