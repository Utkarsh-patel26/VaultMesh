package app.vaultmesh

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageDecoder
import android.graphics.Matrix
import android.os.Build
import androidx.exifinterface.media.ExifInterface
import android.net.Uri
import android.webkit.MimeTypeMap
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.FileProvider
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.common.PlaybackException
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.ui.PlayerView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Request
import java.io.File
import java.io.OutputStream
import java.io.IOException
import java.util.UUID

val Row.mime: String get() = MimeTypeMap.getSingleton()
    .getMimeTypeFromExtension(name.substringAfterLast('.', "").lowercase()) ?: "application/octet-stream"

fun problem(e: Throwable): String = if (wrongComputer(e))
    "The certificate does not match. Check the computer before pairing again." else when (e) {
    is HttpFailure -> when (e.status) {
        401 -> "This pairing no longer works. Pair again."
        403 -> "Check write access on your computer."
        404 -> "That file moved. Refresh the folder."
        409 -> "Choose a different name and try again."
        423 -> "Unlock the vault on your computer."
        429 -> "Wait a minute before trying again."
        else -> "Check the folder and try again."
    }
    is SourceFailure -> "This file can't be read on your phone. Check it and try again."
    is SecurityException -> "Allow file access and try again."
    is IOException -> "Can't reach your computer. Check that it’s on and connected to this network."
    else -> "Check the file and try again."
}

suspend fun Door.download(row: Row, output: () -> OutputStream) = withContext(Dispatchers.IO) {
    request(Request.Builder().url(file(row.path)).build()) { body ->
        body.byteStream().use { source ->
            output().use { sink ->
                if (source.copyTo(sink) != row.size) throw IOException("Incomplete download")
            }
        }
    }
}

suspend fun Door.openExternal(c: Context, row: Row) {
    val opened = File(c.cacheDir, "opened")
    val yesterday = System.currentTimeMillis() - 24 * 3600 * 1000
    opened.listFiles()?.filter { it.lastModified() < yesterday }?.forEach { it.deleteRecursively() }
    val folder = File(opened, UUID.randomUUID().toString()).apply { mkdirs() }
    val file = File(folder, row.name)
    require(file.canonicalFile.parentFile == folder.canonicalFile)
    try { download(row) { file.outputStream() } }
    catch (e: Exception) { folder.deleteRecursively(); throw e }
    val uri = FileProvider.getUriForFile(c, "app.vaultmesh.files", file)
    c.startActivity(Intent.createChooser(Intent(Intent.ACTION_VIEW).apply {
        setDataAndType(uri, row.mime)
        addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
    }, "Open with"))
}

/** At most 2400 pixels wide or high, and the way up the camera was held. */
fun picture(file: File): Bitmap {
    if (Build.VERSION.SDK_INT >= 28) return ImageDecoder.decodeBitmap(ImageDecoder.createSource(file)) { decoder, info, _ ->
        decoder.setTargetSampleSize(sample(info.size.width, info.size.height))
    }
    val options = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(file.path, options)
    val image = requireNotNull(BitmapFactory.decodeFile(file.path,
        BitmapFactory.Options().apply { inSampleSize = sample(options.outWidth, options.outHeight) }))
    val turn = ExifInterface(file.path).rotationDegrees
    return if (turn == 0) image else Bitmap.createBitmap(image, 0, 0, image.width, image.height,
        Matrix().apply { postRotate(turn.toFloat()) }, true)
}
private fun sample(width: Int, height: Int): Int {
    var by = 1
    while (maxOf(width, height) / by > 2400) by *= 2
    return by
}

@androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
@Composable
fun Viewer(door: Door, row: Row, back: () -> Unit, external: () -> Unit) {
    val c = LocalContext.current
    var error by remember { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize().padding(16.dp)) {
        Text(row.name, style = MaterialTheme.typography.titleMedium, maxLines = 2)
        Row {
            TextButton(onClick = back) { Text("Back") }
            TextButton(onClick = external) { Text("Open with") }
        }
        if (error != null) Text(error!!, color = MaterialTheme.colorScheme.error)
        else if (row.mime.startsWith("video/")) {
            val player = remember(row) {
                val factory = OkHttpDataSource.Factory(door.client)
                val media = MediaItem.fromUri(Uri.parse(door.file(row.path).toString()))
                ExoPlayer.Builder(c).build().apply {
                    addListener(object : Player.Listener {
                        override fun onPlayerError(e: PlaybackException) {
                            error = "Check your connection or open the film with another player."
                        }
                    })
                    setMediaSource(ProgressiveMediaSource.Factory(factory).createMediaSource(media))
                    prepare()
                    playWhenReady = true
                }
            }
            AndroidView(factory = { PlayerView(it).apply { this.player = player } }, modifier = Modifier.fillMaxSize())
            LifecycleResumeEffect(player) { onPauseOrDispose { player.pause() } }
            DisposableEffect(player) { onDispose { player.release() } }
        } else {
            var image by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
            LaunchedEffect(row) {
                try {
                    image = withContext(Dispatchers.IO) {
                        val file = File.createTempFile("preview", null, c.cacheDir)
                        try {
                            door.download(row) { file.outputStream() }
                            picture(file)
                        } finally { file.delete() }
                    }
                } catch (e: Exception) { error = problem(e) }
            }
            image?.let { Image(it.asImageBitmap(), row.name, Modifier.fillMaxSize()) } ?: CircularProgressIndicator()
        }
    }
}
