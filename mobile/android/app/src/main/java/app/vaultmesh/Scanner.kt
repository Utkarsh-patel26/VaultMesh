package app.vaultmesh

import android.graphics.ImageFormat
import androidx.camera.core.*
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.zxing.*
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import java.util.concurrent.Executors

@Composable
fun Scanner(modifier: Modifier, onLink: (String?) -> Unit) {
    val context = LocalContext.current
    val owner = LocalLifecycleOwner.current
    val view = remember { PreviewView(context) }
    val callback by rememberUpdatedState(onLink)
    AndroidView(factory = { view }, modifier = modifier)
    DisposableEffect(owner) {
        val main = ContextCompat.getMainExecutor(context)
        val worker = Executors.newSingleThreadExecutor()
        val future = ProcessCameraProvider.getInstance(context)
        var active = true
        var provider: ProcessCameraProvider? = null
        future.addListener({
            if (active) runCatching {
                val camera = future.get()
                provider = camera
                val preview = Preview.Builder().build().apply { surfaceProvider = view.surfaceProvider }
                val analysis = ImageAnalysis.Builder().setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST).build()
                analysis.setAnalyzer(worker) { image ->
                    try {
                        if (image.format == ImageFormat.YUV_420_888) {
                            val y = image.planes.first()
                            val data = ByteArray(y.buffer.remaining()).also { y.buffer.get(it) }
                            val pixels = PlanarYUVLuminanceSource(data, y.rowStride, image.height,
                                0, 0, image.width, image.height, false)
                            val link = QRCodeReader().decode(BinaryBitmap(HybridBinarizer(pixels))).text
                            main.execute { if (active) callback(link) }
                        }
                    } catch (_: ReaderException) {
                        // Most frames do not contain a complete code.
                    } finally {
                        image.close()
                    }
                }
                camera.bindToLifecycle(owner, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
            }.onFailure { callback(null) }
        }, main)
        onDispose {
            active = false
            provider?.unbindAll()
            worker.shutdown()
        }
    }
}
