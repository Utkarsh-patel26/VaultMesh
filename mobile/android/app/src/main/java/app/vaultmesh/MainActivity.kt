package app.vaultmesh

import android.Manifest
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts.*
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import kotlinx.coroutines.*

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        val incoming = when (intent.action) {
            Intent.ACTION_SEND -> listOfNotNull(intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM))
            Intent.ACTION_SEND_MULTIPLE -> intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
            else -> emptyList()
        }.filter { it.scheme == "content" && it.authority != "app.vaultmesh.files" }
        setContent {
            val dark = isSystemInDarkTheme()
            val colors = if (dark) darkColorScheme(
                background = Color(0xff101a24), surface = Color(0xff192633), surfaceVariant = Color(0xff22323f),
                primary = Color(0xfff0b43c), onPrimary = Color(0xff1d1604), secondary = Color(0xff7fd1ae),
                onSurface = Color(0xffdde7ea), onSurfaceVariant = Color(0xffb6c8d2), error = Color(0xffff8a75)
            ) else lightColorScheme(
                background = Color(0xffdfe7e8), surface = Color(0xfff6f9f9), surfaceVariant = Color(0xffe8efef),
                primary = Color(0xff1f6f8b), secondary = Color(0xff1f6e4c), onSurface = Color(0xff1c2b33),
                onSurfaceVariant = Color(0xff506470), error = Color(0xffa8321c)
            )
            MaterialTheme(colorScheme = colors) {
                var pair by remember { mutableStateOf<Pairing?>(null) }
                var ready by remember { mutableStateOf(false) }
                var revoked by remember { mutableStateOf(false) }
                var shared by remember { mutableStateOf(incoming) }
                LifecycleResumeEffect(Unit) {
                    val job = CoroutineScope(Dispatchers.Main).launch {
                        val saved = withContext(Dispatchers.IO) { PairStore.load(applicationContext) }
                        if (saved == null && pair != null) revoked = true
                        if (saved?.bearer != pair?.bearer) pair = saved
                        ready = true
                    }
                    onPauseOrDispose { job.cancel() }
                }
                Surface(color = colors.background, modifier = Modifier.fillMaxSize()) {
                    Box(Modifier.fillMaxSize().safeDrawingPadding().imePadding(), contentAlignment = Alignment.TopCenter) {
                        val active = pair
                        when {
                            !ready -> CircularProgressIndicator()
                            active == null -> PairScreen(revoked) { pair = it; revoked = false }
                            else -> key(active) {
                                val scope = rememberCoroutineScope()
                                val door = remember {
                                    Door(active) {
                                        PairStore.forget(applicationContext, active)
                                        scope.launch { revoked = true; pair = null }
                                    }
                                }
                                Browser(door, shared, { shared = emptyList(); intent = Intent() }) {
                                    scope.launch {
                                        withContext(Dispatchers.IO) {
                                            PairStore.forget(applicationContext, active)
                                            schedule(applicationContext)
                                        }
                                        pair = null
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PairScreen(revoked: Boolean, connected: (Pairing) -> Unit) {
    val context = LocalContext.current
    var link by remember { mutableStateOf("") }
    var error by remember { mutableStateOf(if (revoked) "This pairing has expired. Pair again." else "") }
    var busy by remember { mutableStateOf(false) }
    var scan by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    val camera = rememberLauncherForActivityResult(RequestPermission()) {
        if (it) scan = true else error = "Allow the camera in Settings or paste the link below."
    }
    fun connect(text: String) {
        if (busy) return
        scan = false
        busy = true
        error = ""
        scope.launch {
            val parsed = runCatching { Pairing.parse(text) }.getOrNull()
            if (parsed == null) {
                error = "Use the full pairing link from VaultMesh."
            } else try {
                withContext(Dispatchers.IO) {
                    Door(parsed).state()
                    PairStore.save(context, text)
                }
                link = ""
                connected(parsed)
            } catch (e: Exception) { error = problem(e) }
            busy = false
        }
    }
    BackHandler(scan) { scan = false }
    Column(Modifier.widthIn(max = 500.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp)) {
        Spacer(Modifier.height(22.dp))
        Icon(Icons.Outlined.Devices, null, Modifier.size(50.dp), tint = MaterialTheme.colorScheme.primary)
        Text("VaultMesh", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
        Text("Pair with your computer", style = MaterialTheme.typography.titleLarge)
        Text("Connect to the same network. Open VaultMesh on your computer and show the phone pairing code.")
        if (scan) {
            Scanner(Modifier.fillMaxWidth().aspectRatio(1f)) { result ->
                scan = false
                if (result != null) connect(result) else error = "Camera unavailable. Paste a pairing link instead."
            }
            TextButton({ scan = false }) { Text("Stop scanning") }
        } else {
            Button({ camera.launch(Manifest.permission.CAMERA) }, Modifier.fillMaxWidth().heightIn(min = 52.dp), enabled = !busy) {
                Icon(Icons.Outlined.QrCodeScanner, null)
                Spacer(Modifier.width(10.dp))
                Text("Scan QR code")
            }
            HorizontalDivider()
            OutlinedTextField(link, { link = it }, label = { Text("Paste pairing link") },
                singleLine = true, visualTransformation = PasswordVisualTransformation(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password), modifier = Modifier.fillMaxWidth())
            OutlinedButton({ connect(link) }, Modifier.fillMaxWidth(), enabled = !busy && link.isNotBlank()) {
                Text(if (busy) "Connecting…" else "Pair with link")
            }
        }
        if (error.isNotEmpty()) Text(error, color = MaterialTheme.colorScheme.error)
        Surface(shape = RoundedCornerShape(16.dp)) {
            Text("Only scan a code from a computer you trust. Keep the link private.",
                Modifier.padding(16.dp), style = MaterialTheme.typography.bodyMedium)
        }
    }
}
