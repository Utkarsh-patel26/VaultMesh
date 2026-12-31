package app.vaultmesh

import android.app.*
import android.content.*
import android.content.pm.ServiceInfo
import android.net.Uri
import android.os.Build
import android.provider.OpenableColumns
import androidx.core.app.NotificationCompat
import androidx.core.app.NotificationManagerCompat
import androidx.work.*
import kotlinx.coroutines.*
import java.io.File
import java.io.IOException
import java.util.UUID
import java.util.concurrent.TimeUnit

const val OUTBOX = "outgoing"
private const val CHANNEL = "transfers"
fun queue(c: Context, pin: String, folder: String, files: List<Uri>) {
    val manager = WorkManager.getInstance(c)
    for (uri in files) {
        val resolver = c.contentResolver
        val name = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use {
            if (it.moveToFirst()) it.getString(0) else null
        } ?: "File-${System.currentTimeMillis()}"
        val path = join(folder, name)
        // A share grant ends with the activity. Stage a private copy before returning.
        val staged = File(c.noBackupFilesDir, "send-${UUID.randomUUID()}")
        try {
            requireNotNull(resolver.openInputStream(uri)).use { input ->
                staged.outputStream().use { output -> input.copyTo(output) }
            }
            val work = OneTimeWorkRequestBuilder<SendWorker>()
                .setInputData(workDataOf("file" to staged.name, "path" to path, "pin" to pin))
                .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
                .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, 30, TimeUnit.SECONDS)
                .addTag(OUTBOX).build()
            manager.enqueueUniqueWork(OUTBOX, ExistingWorkPolicy.APPEND_OR_REPLACE, work).result.get()
        } catch (e: Exception) {
            staged.delete()
            throw e
        }
    }
}

abstract class Transfer(c: Context, params: WorkerParameters) : CoroutineWorker(c, params) {
    protected val c = applicationContext
    private val notificationId = id.hashCode() and 0x7fffffff or 1
    private var lastUpdate = 0L

    private fun notice(text: String, progress: Int = -1): Notification {
        val channel = NotificationChannel(CHANNEL, "File transfers", NotificationManager.IMPORTANCE_LOW)
        c.getSystemService(NotificationManager::class.java).createNotificationChannel(channel)
        val launch = PendingIntent.getActivity(c, 0, Intent(c, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        return NotificationCompat.Builder(c, CHANNEL).setSmallIcon(R.drawable.transfer)
            .setContentTitle("VaultMesh").setContentText(text).setOnlyAlertOnce(true)
            .setOngoing(progress >= 0).setAutoCancel(progress < 0).setContentIntent(launch)
            .setVisibility(NotificationCompat.VISIBILITY_PRIVATE)
            .apply { if (progress >= 0) setProgress(100, progress, false) }.build()
    }

    protected suspend fun begin(text: String) {
        val notice = notice(text, 0)
        val info = if (Build.VERSION.SDK_INT >= 29)
            ForegroundInfo(notificationId, notice, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC)
        else ForegroundInfo(notificationId, notice)
        // Android may reject a foreground start for scheduled work in the background.
        try { setForeground(info) } catch (_: IllegalStateException) { }
    }

    protected fun update(text: String, percent: Int) {
        if (isStopped) throw CancellationException()
        val now = android.os.SystemClock.elapsedRealtime()
        if (percent != 100 && now - lastUpdate < 500) return
        lastUpdate = now
        setProgressAsync(workDataOf("message" to text, "percent" to percent))
        notify(text, percent)
    }

    protected fun notify(text: String, percent: Int = -1) {
        val manager = NotificationManagerCompat.from(c)
        if (manager.areNotificationsEnabled()) {
            try { manager.notify(if (percent < 0) 22 else notificationId, notice(text, percent)) }
            catch (_: SecurityException) { }
        }
    }
}

fun retryable(e: Exception) = when (e) {
    is SourceFailure -> false
    is HttpFailure -> e.status == 429 || e.status == 423 || e.status >= 500
    else -> e is IOException && !wrongComputer(e)
}

/** An earlier attempt may have been stored under a name with a number, so the name only has to begin alike. */
fun arrived(door: Door, path: String, size: Long, time: Long): Boolean {
    val stem = path.substringAfterLast('/').let { if (it.lastIndexOf('.') > 0) it.substringBeforeLast('.') else it }
    val rows = try { door.list(path.substringBeforeLast('/').ifEmpty { "/" }) } catch (e: HttpFailure) {
        if (e.status == 404) emptyList() else throw e
    }
    return rows.any { !it.folder && it.size == size && it.time == time && it.name.startsWith(stem, true) }
}

class SendWorker(context: Context, params: WorkerParameters) : Transfer(context, params) {
    override suspend fun doWork(): Result = withContext(Dispatchers.IO) {
        val staged = File(c.noBackupFilesDir, inputData.getString("file")!!)
        val path = inputData.getString("path")!!
        val pair = PairStore.load(c)
        if (pair == null || pair.pin != inputData.getString("pin") || !staged.exists()) {
            staged.delete()
            notify("Pair again and send the file again.")
            return@withContext Result.success()
        }
        try {
            begin("Uploading file")
            val door = c.door(pair)
            val size = staged.length()
            // The computer may have stored the file before its answer got lost.
            if (runAttemptCount > 0 && arrived(door, path, size, staged.lastModified() / 1000)) {
                staged.delete()
                notify("Upload complete")
                return@withContext Result.success()
            }
            staged.inputStream().use { source ->
                door.upload(path, staged.lastModified() / 1000, size, source, true) { done ->
                    val percent = (100 * done / size.coerceAtLeast(1)).toInt()
                    update("Uploading · $percent%", percent)
                }
            }
            staged.delete()
            notify("Upload complete")
            Result.success()
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) {
            if (retryable(e)) {
                notify("Upload waiting. Check your computer and connection.")
                Result.retry()
            } else {
                staged.delete()
                notify(problem(e))
                Result.success()
            }
        }
    }
}
