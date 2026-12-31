package app.vaultmesh

import android.Manifest.permission.*
import android.content.ContentUris
import android.content.Context
import android.content.pm.PackageManager
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.Build
import android.provider.MediaStore
import androidx.work.*
import kotlinx.coroutines.*
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.IOException
import java.time.Instant
import java.time.YearMonth
import java.time.ZoneId
import java.util.concurrent.TimeUnit

data class Photo(val uri: String, val name: String, val bytes: Long, val added: Long,
                 val taken: Long, val modified: Long, val camera: Boolean, val pending: Boolean) {
    fun due(start: Long, older: Boolean) = camera && !pending && bytes > 0 && (older || added >= start)
    /** Another photo can have the same name and size. Its date tells them apart, unless this phone wrote down the name. */
    fun isRow(row: Row, recorded: Boolean) = !row.folder && row.size == bytes && (recorded || row.time == modified)
    fun folder(device: String, zone: ZoneId = ZoneId.systemDefault()): String {
        val month = YearMonth.from(Instant.ofEpochSecond(if (taken > 0) taken else added).atZone(zone))
        return "/Phone/$device/Camera/$month"
    }
}

interface Ledger {
    fun record(id: String): Pair<String, Boolean>?
    fun save(id: String, path: String, done: Boolean)
}

// Remember the actual destination before any request that could commit a file.
// "ours" says whether the file there is this one: null means that the name is free.
fun storeOnce(db: Ledger, id: String, path: String, ours: (String, Boolean) -> Boolean?,
               send: (String) -> Unit) {
    val saved = db.record(id)
    if (saved?.second == true) return
    var target = saved?.first ?: path
    var suffix = 0
    while (true) {
        val there = ours(target, target == saved?.first)
        if (there == true) break
        if (there == null) {
            db.save(id, target, false)
            send(target)
            break
        }
        val stem = path.substringBeforeLast('.').takeIf { it.contains('/') && path.substringAfterLast('/').contains('.') }
        val tag = " (${sha256(id.toByteArray()).take(10)}-${++suffix})"
        target = if (stem == null) path + tag else stem + tag + "." + path.substringAfterLast('.')
    }
    db.save(id, target, true)
}

private class History(c: Context) : SQLiteOpenHelper(c, "camera.db", null, 1), Ledger {
    override fun onCreate(db: SQLiteDatabase) =
        db.execSQL("CREATE TABLE photos (id TEXT PRIMARY KEY, path TEXT NOT NULL, done INTEGER NOT NULL)")
    override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit
    override fun record(id: String) =
        readableDatabase.rawQuery("SELECT path,done FROM photos WHERE id=?", arrayOf(id)).use {
            if (it.moveToFirst()) it.getString(0) to (it.getInt(1) == 1) else null
        }
    override fun save(id: String, path: String, done: Boolean) {
        writableDatabase.execSQL("INSERT OR REPLACE INTO photos VALUES(?,?,?)", arrayOf<Any>(id, path, if (done) 1 else 0))
    }
}

fun mediaPermissions() = when {
    Build.VERSION.SDK_INT >= 34 -> arrayOf(READ_MEDIA_IMAGES, READ_MEDIA_VIDEO, READ_MEDIA_VISUAL_USER_SELECTED)
    Build.VERSION.SDK_INT >= 33 -> arrayOf(READ_MEDIA_IMAGES, READ_MEDIA_VIDEO)
    else -> arrayOf(READ_EXTERNAL_STORAGE)
}
/** Android removes the place from photos unless the app may see it, and a backup must not lose it. */
fun placePermission() = if (Build.VERSION.SDK_INT >= 29) arrayOf(ACCESS_MEDIA_LOCATION) else emptyArray()

private fun Context.original(uri: android.net.Uri): java.io.InputStream = try {
    val whole = Build.VERSION.SDK_INT >= 29 && checkSelfPermission(ACCESS_MEDIA_LOCATION) == PackageManager.PERMISSION_GRANTED
    contentResolver.openInputStream(if (whole) MediaStore.setRequireOriginal(uri) else uri) ?: throw SourceFailure()
} catch (e: SourceFailure) { throw e }
catch (e: Exception) { throw SourceFailure(e) }

fun Context.canReadMedia() = mediaPermissions().any { checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED }

private inline fun Context.cameraFiles(visit: (Photo) -> Unit) {
    val modern = Build.VERSION.SDK_INT >= 29
    for (collection in listOf(MediaStore.Images.Media.EXTERNAL_CONTENT_URI, MediaStore.Video.Media.EXTERNAL_CONTENT_URI)) {
        val columns = mutableListOf("_id", "_display_name", "_size", "date_added", "datetaken", "date_modified")
        if (modern) columns.addAll(listOf("relative_path", "is_pending")) else columns.add("_data")
        contentResolver.query(collection, columns.toTypedArray(), null, null, "date_added DESC")?.use { cursor ->
            while (cursor.moveToNext()) {
                val raw = cursor.getString(6) ?: continue
                val folder = if (modern) raw else raw.substringBeforeLast('/')
                if (!("/" + folder.trim('/') + "/").contains("/DCIM/Camera/", ignoreCase = true)) continue
                val uri = ContentUris.withAppendedId(collection, cursor.getLong(0))
                visit(Photo(uri.toString(), cursor.getString(1) ?: continue, cursor.getLong(2), cursor.getLong(3),
                    cursor.getLong(4) / 1000, cursor.getLong(5), true, modern && cursor.getInt(7) != 0))
            }
        }
    }
}

private const val PERIODIC = "camera-periodic"
private const val NOW = "camera-now"
val deviceName get() = Build.MODEL.replace(Regex("[^\\p{L}\\p{N} _-]"), "_").trim().ifEmpty { "Android" }

fun schedule(c: Context) {
    val wm = WorkManager.getInstance(c)
    if (!c.prefs.getBoolean("enabled", false)) {
        wm.cancelUniqueWork(PERIODIC)
        wm.cancelUniqueWork(NOW)
        return
    }
    val requirements = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED)
        .setRequiresCharging(c.prefs.getBoolean("charging", true)).build()
    val work = PeriodicWorkRequestBuilder<CameraWorker>(15, TimeUnit.MINUTES)
        .setConstraints(requirements).setInitialDelay(15, TimeUnit.MINUTES)
        .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES).build()
    wm.enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.UPDATE, work)
    wm.enqueueUniqueWork(NOW, ExistingWorkPolicy.REPLACE, OneTimeWorkRequestBuilder<CameraWorker>()
        .setConstraints(requirements).setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 1, TimeUnit.MINUTES).build())
}

class CameraWorker(context: Context, params: WorkerParameters) : Transfer(context, params) {
    companion object { private val lock = Mutex() }
    private val settings = c.prefs
    private fun wifi(): Boolean {
        val cm = c.getSystemService(ConnectivityManager::class.java)
        return cm.getNetworkCapabilities(cm.activeNetwork)?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
    }
    private fun allowed() = !settings.getBoolean("wifi", true) || wifi()
    private fun status(message: String) { settings.edit().putString("status", message).apply() }

    override suspend fun doWork() = withContext(Dispatchers.IO) {
        lock.withLock { runBackup() }
    }

    private suspend fun runBackup(): Result {
        if (!settings.getBoolean("enabled", false)) return Result.success()
        if (!c.canReadMedia()) {
            status("Allow photo and video access to continue.")
            return Result.success()
        }
        if (!allowed()) {
            status("Waiting for Wi-Fi.")
            return Result.retry()
        }
        val pair = PairStore.load(c) ?: return Result.success()
        val door = c.door(pair)
        val start = settings.getLong("start", Long.MAX_VALUE)
        val older = settings.getBoolean("older", false)
        var count = 0
        var unread = 0
        var begun = false
        try {
            status("Checking camera files…")
            History(c).use { db ->
                c.cameraFiles { photo ->
                    if (isStopped || !settings.getBoolean("enabled", false)) throw CancellationException()
                    if (!photo.due(start, older)) return@cameraFiles
                    val id = sha256("${pair.pin}|${photo.uri}|${photo.added}|${photo.name}|${photo.bytes}".toByteArray())
                    if (db.record(id)?.second == true) return@cameraFiles
                    if (!begun) {
                        begun = true
                        begin("Backing up camera")
                    }
                    val path = join(photo.folder(deviceName), photo.name)
                    val listings = mutableMapOf<String, List<Row>>()
                    try { storeOnce(db, id, path, { target, recorded ->
                        val folder = target.substringBeforeLast('/')
                        val items = listings.getOrPut(folder) {
                            try { door.list(folder) } catch (e: HttpFailure) {
                                if (e.status == 404) emptyList() else throw e
                            }
                        }
                        items.firstOrNull { it.name.equals(target.substringAfterLast('/'), true) }
                            ?.let { photo.isRow(it, recorded) }
                    }) { target ->
                        if (!allowed()) throw IOException()
                        val stream = c.original(android.net.Uri.parse(photo.uri))
                        stream.use {
                            door.upload(target, photo.modified, photo.bytes, it, false) { bytes ->
                                if (!allowed()) throw IOException()
                                update("Camera backup · file ${count + 1}", (100 * bytes / photo.bytes).toInt())
                            }
                        }
                    } } catch (_: SourceFailure) {
                        unread++  // the others must not wait for it; the next check tries it again
                        return@cameraFiles
                    }
                    count++
                    status(if (count == 1) "Backed up 1 camera file." else "Backed up $count camera files.")
                }
            }
            val at = java.text.DateFormat.getDateTimeInstance().format(java.util.Date())
            status(if (unread == 0) "Up to date · $at" else "Could not read $unread on your phone · $at")
            if (count > 0) notify("Camera backup complete")
            return Result.success()
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            status(problem(e))
            return if (retryable(e)) Result.retry() else Result.success()
        }
    }
}
