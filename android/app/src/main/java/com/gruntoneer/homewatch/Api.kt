package com.gruntoneer.homewatch

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.util.LruCache
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

class SignedOutException : IOException("Signed out")
class ApiException(message: String) : IOException(message)

data class Camera(
    val slug: String, val name: String, val enabled: Boolean,
    val status: String, val recording: Boolean,
)

data class Event(
    val id: Long, val camera: String, val cameraSlug: String?, val started: Double, val ended: Double?,
    val labels: List<String>, val people: List<String>, val unknownFaces: Int,
    val starred: Boolean, val hasClip: Boolean, val hasSnapshot: Boolean,
    val unknownFaceIds: List<Long> = emptyList(),
) {
    /** "Ana, unknown face, car" - what the event is about, most important first. */
    fun summary(): String {
        val parts = mutableListOf<String>()
        parts += people
        if (unknownFaces > 0) parts += if (unknownFaces == 1) "unknown face" else "$unknownFaces unknown faces"
        parts += labels.filter { it != "person" || (people.isEmpty() && unknownFaces == 0) }
        return parts.joinToString(", ").replaceFirstChar { it.uppercase() }.ifEmpty { "Movement" }
    }
}

data class Overview(val serverName: String, val version: String, val cameras: List<Camera>,
                    val todayEvents: Int, val todayUnknown: Int)

/** Where HomeWatch is and the key this phone signed in with (kept encrypted on the phone). */
class Session(context: Context) {
    private val prefs = EncryptedSharedPreferences.create(
        context, "session",
        MasterKey.Builder(context).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )

    var server: String
        get() = prefs.getString("server", "") ?: ""
        set(v) = prefs.edit().putString("server", v).apply()
    var token: String
        get() = prefs.getString("token", "") ?: ""
        set(v) = prefs.edit().putString("token", v).apply()
    var serverName: String
        get() = prefs.getString("server_name", "HomeWatch") ?: "HomeWatch"
        set(v) = prefs.edit().putString("server_name", v).apply()
    var alertsOn: Boolean
        get() = prefs.getBoolean("alerts_on", false)
        set(v) = prefs.edit().putBoolean("alerts_on", v).apply()
    /** "people", "unknown" or "all" */
    var alertKind: String
        get() = prefs.getString("alert_kind", "people") ?: "people"
        set(v) = prefs.edit().putString("alert_kind", v).apply()
    var lastAlertId: Long
        get() = prefs.getLong("last_alert", -1)
        set(v) = prefs.edit().putLong("last_alert", v).apply()
    var columns: Int
        get() = prefs.getInt("columns", 2)
        set(v) = prefs.edit().putInt("columns", v).apply()

    val signedIn get() = server.isNotBlank() && token.isNotBlank()

    fun signOut() {
        prefs.edit().remove("token").putBoolean("alerts_on", false).putLong("last_alert", -1).apply()
    }
}

class Api private constructor(context: Context) {
    val session = Session(context.applicationContext)

    private val http = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()
    private val thumbs = object : LruCache<String, Bitmap>(24 * 1024 * 1024) {
        override fun sizeOf(key: String, value: Bitmap) = value.byteCount
    }

    val authHeader get() = "Bearer ${session.token}"
    fun url(path: String) = session.server.trimEnd('/') + path

    // ------------------------------------------------------------------ plumbing
    private fun request(path: String, body: JSONObject? = null, auth: Boolean = true, base: String? = null): ByteArray {
        val b = Request.Builder().url((base ?: session.server).trimEnd('/') + path)
        if (auth) b.header("Authorization", authHeader)
        if (body != null) b.post(body.toString().toRequestBody("application/json".toMediaType()))
        http.newCall(b.build()).execute().use { r ->
            val bytes = r.body?.bytes() ?: ByteArray(0)
            if (r.code == 401 && auth) throw SignedOutException()
            if (!r.isSuccessful) {
                val msg = try { JSONObject(String(bytes)).optString("error") } catch (e: Exception) { "" }
                throw ApiException(msg.ifBlank { "HomeWatch answered ${r.code}" })
            }
            return bytes
        }
    }

    private suspend fun json(path: String, body: JSONObject? = null): JSONObject =
        withContext(Dispatchers.IO) { JSONObject(String(request(path, body))) }

    // ------------------------------------------------------------------ sign in
    suspend fun signIn(address: String, user: String, password: String, device: String) = withContext(Dispatchers.IO) {
        val server = normalise(address)
        val body = JSONObject().put("username", user).put("password", password).put("device", device)
        val res = try {
            JSONObject(String(request("/api/m/login", body, auth = false, base = server)))
        } catch (e: ApiException) {
            throw e
        } catch (e: IOException) {
            throw ApiException("Can't reach HomeWatch at $server. Check the address, and that Tailscale is on.")
        }
        session.server = server
        session.token = res.getString("token")
        session.serverName = res.getJSONObject("server").optString("name", "HomeWatch")
        session.lastAlertId = -1
    }

    suspend fun signOut() {
        try { json("/api/m/logout", JSONObject()) } catch (_: IOException) { }
        session.signOut()
        thumbs.evictAll()
    }

    // ------------------------------------------------------------------ data
    suspend fun overview(): Overview {
        val o = json("/api/m/overview")
        val cams = o.getJSONArray("cameras").objects().map {
            Camera(it.getString("slug"), it.getString("name"), it.optBoolean("enabled", true),
                it.optString("status"), it.optBoolean("recording"))
        }
        val s = o.getJSONObject("server")
        session.serverName = s.optString("name", "HomeWatch")
        val t = o.getJSONObject("today")
        return Overview(s.optString("name"), s.optString("version"), cams, t.optInt("events"), t.optInt("unknown"))
    }

    suspend fun events(before: Long? = null, filter: String = "all", camera: String? = null, limit: Int = 30): List<Event> {
        val q = StringBuilder("/api/m/events?limit=$limit")
        if (before != null) q.append("&before=$before")
        if (camera != null) q.append("&camera=").append(java.net.URLEncoder.encode(camera, "UTF-8"))
        when (filter) {
            "people" -> q.append("&label=person")
            "unknown" -> q.append("&unknown=1")
            "starred" -> q.append("&starred=1")
        }
        return json(q.toString()).getJSONArray("events").objects().map(::event)
    }

    suspend fun event(id: Long): Event = event(json("/api/m/events/$id").getJSONObject("event"))

    suspend fun setStarred(id: Long, starred: Boolean): Boolean =
        json("/api/m/events/$id/star", JSONObject().put("starred", starred)).optBoolean("starred")

    suspend fun delete(id: Long) { json("/api/m/events/$id/delete", JSONObject()) }

    /** New events since [after]; returns (events, cursor for the next call). */
    fun alertsBlocking(after: Long?): Pair<List<Event>, Long> {
        val path = if (after == null || after < 0) "/api/m/alerts" else "/api/m/alerts?after=$after"
        val o = JSONObject(String(request(path)))
        return o.getJSONArray("events").objects().map(::event) to o.getLong("latest")
    }

    // ------------------------------------------------------------------ pictures
    suspend fun live(slug: String, width: Int?): Bitmap? = withContext(Dispatchers.IO) {
        val w = if (width != null) "?w=$width" else ""
        decode(request("/live/$slug.jpg$w"))
    }

    suspend fun snapshot(id: Long): Bitmap? = cached("snap/$id") { decode(request("/media/snapshot/$id")) }

    suspend fun unknownFace(id: Long): Bitmap? = cached("face/$id") { decode(request("/media/unknown/$id")) }

    fun snapshotBlocking(id: Long): Bitmap? = try { decode(request("/media/snapshot/$id")) } catch (e: IOException) { null }

    private suspend fun cached(key: String, load: () -> Bitmap?): Bitmap? {
        thumbs.get(key)?.let { return it }
        return withContext(Dispatchers.IO) {
            try { load()?.also { thumbs.put(key, it) } } catch (e: SignedOutException) { throw e } catch (e: IOException) { null }
        }
    }

    private fun decode(bytes: ByteArray): Bitmap? = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)

    companion object {
        @Volatile private var instance: Api? = null
        fun get(context: Context): Api = instance ?: synchronized(this) {
            instance ?: Api(context.applicationContext).also { instance = it }
        }

        /** "100.101.1.2:8080" -> "http://100.101.1.2:8080" */
        fun normalise(address: String): String {
            var a = address.trim().trimEnd('/')
            if (a.startsWith("http://") || a.startsWith("https://")) return a
            // a bare address: HomeWatch's own port unless one was given
            if (!a.contains(':')) a += ":8080"
            return "http://$a"
        }

        private fun event(o: JSONObject) = Event(
            id = o.getLong("id"), camera = o.optString("camera"),
            cameraSlug = if (o.isNull("camera_slug")) null else o.optString("camera_slug"),
            started = o.optDouble("started"), ended = if (o.isNull("ended")) null else o.optDouble("ended"),
            labels = o.optJSONArray("labels").strings(), people = o.optJSONArray("people").strings(),
            unknownFaces = o.optInt("unknown_faces"), starred = o.optBoolean("starred"),
            hasClip = o.optBoolean("has_clip"), hasSnapshot = o.optBoolean("has_snapshot"),
            unknownFaceIds = o.optJSONArray("unknown_face_ids")?.let { a -> (0 until a.length()).map { a.getLong(it) } } ?: emptyList(),
        )
    }
}

private fun JSONArray.objects(): List<JSONObject> = (0 until length()).map { getJSONObject(it) }
private fun JSONArray?.strings(): List<String> = if (this == null) emptyList() else (0 until length()).map { getString(it) }
