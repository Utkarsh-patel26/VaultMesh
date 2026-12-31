package app.vaultmesh

import android.Manifest
import android.content.SharedPreferences
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect

@Composable
fun BackupScreen(host: String, back: () -> Unit, disconnect: () -> Unit) {
    val c = LocalContext.current
    val prefs = c.prefs
    var version by remember { mutableIntStateOf(0) }
    var denied by remember { mutableStateOf(false) }
    LifecycleResumeEffect(Unit) {
        version++
        val listener = SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> version++ }
        prefs.registerOnSharedPreferenceChangeListener(listener)
        onPauseOrDispose { prefs.unregisterOnSharedPreferenceChangeListener(listener) }
    }
    val enabled = remember(version) { prefs.getBoolean("enabled", false) }
    fun change(field: String, on: Boolean) {
        val edit = prefs.edit().putBoolean(field, on)
        if (field == "enabled" && on && !enabled) edit.putLong("start", System.currentTimeMillis() / 1000)
        edit.putString("status", "Waiting for the selected conditions.").apply()
        version++
        schedule(c)
    }
    val request = rememberLauncherForActivityResult(RequestMultiplePermissions()) {
        denied = !c.canReadMedia()
        if (!denied) change("enabled", true)
    }
    fun permit() {
        val permissions = mediaPermissions() + placePermission()
        request.launch(if (Build.VERSION.SDK_INT >= 33) permissions + Manifest.permission.POST_NOTIFICATIONS else permissions)
    }
    Column(Modifier.widthIn(max = 640.dp).fillMaxWidth().verticalScroll(rememberScrollState()).padding(22.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp)) {
        TextButton(back) { Text("Back to files") }
        Text("Camera backup", style = MaterialTheme.typography.headlineMedium)
        Text("Copy new photos and videos from DCIM/Camera. Files on your phone stay as they are.")
        Text("/Phone/$deviceName/Camera/${java.time.YearMonth.now()}/", color = MaterialTheme.colorScheme.primary)
        Setting("Back up camera files", enabled) { if (it) permit() else change("enabled", false) }
        Setting("Only on Wi-Fi", prefs.getBoolean("wifi", true)) { change("wifi", it) }
        Setting("Only while charging", prefs.getBoolean("charging", true)) { change("charging", it) }
        Setting("Include older photos and videos", prefs.getBoolean("older", false)) { change("older", it) }
        if (denied || enabled && !c.canReadMedia()) Text("Allow access in Android Settings, then try again.")
        if (enabled) {
            if (Build.VERSION.SDK_INT >= 34 && mediaPermissions().take(2).any {
                    c.checkSelfPermission(it) != android.content.pm.PackageManager.PERMISSION_GRANTED
                }) {
                Text("Only camera files you allow can be backed up. Add new photos and videos to your selection.")
                TextButton({ permit() }) { Text("Choose accessible photos and videos") }
            }
            Text(prefs.getString("status", "") ?: "")
            OutlinedButton({ schedule(c) }) { Text("Check now") }
        }
        HorizontalDivider()
        Text("Connection", style = MaterialTheme.typography.titleLarge)
        Text("Paired with $host")
        TextButton(disconnect) { Text("Disconnect") }
    }
}

@Composable
fun Setting(label: String, value: Boolean, change: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth().toggleable(value, role = Role.Switch, onValueChange = change)
        .padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(label, Modifier.weight(1f).padding(end = 12.dp))
        Switch(value, null)
    }
}
