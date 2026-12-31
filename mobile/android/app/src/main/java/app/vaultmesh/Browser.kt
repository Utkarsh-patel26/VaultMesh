package app.vaultmesh

import android.Manifest
import android.net.Uri
import android.os.Build
import android.text.format.Formatter
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts.*
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.outlined.*
import androidx.compose.material3.*
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.work.WorkManager
import kotlinx.coroutines.*
import org.json.JSONArray
import java.text.DateFormat
import java.util.Date

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun Browser(door: Door, incoming: List<Uri>, clear: () -> Unit, disconnect: () -> Unit) {
    val c = LocalContext.current
    val focus = LocalFocusManager.current
    val scope = rememberCoroutineScope()
    var path by rememberSaveable { mutableStateOf("/") }
    var query by rememberSaveable { mutableStateOf("") }
    var search by rememberSaveable { mutableStateOf("") }
    var rows by remember { mutableStateOf<List<Row>>(emptyList()) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var dialog by remember { mutableStateOf("") }
    var selected by remember { mutableStateOf<Row?>(null) }
    var viewing by remember { mutableStateOf<Row?>(null) }
    var name by remember { mutableStateOf("") }
    var locked by remember { mutableStateOf(false) }
    var readOnly by remember { mutableStateOf(false) }
    var nonce by remember { mutableIntStateOf(0) }
    var uploads by remember(incoming) { mutableStateOf(incoming) }
    var busy by remember { mutableStateOf("") }
    val snack = remember { SnackbarHostState() }
    val jobs by WorkManager.getInstance(c).getWorkInfosByTagFlow(OUTBOX)
        .collectAsStateWithLifecycle(initialValue = emptyList())
    val pending = jobs.firstOrNull { !it.state.isFinished }
    val notifications = rememberLauncherForActivityResult(RequestPermission()) {}
    val picker = rememberLauncherForActivityResult(OpenMultipleDocuments()) { if (it.isNotEmpty()) uploads = it }
    val listState = rememberLazyListState()
    fun task(label: String, work: suspend () -> Unit) {
        if (busy.isNotEmpty()) return
        busy = label
        error = ""
        scope.launch {
            try { work() } catch (e: Exception) { error = problem(e) }
            finally { busy = "" }
        }
    }
    val save = rememberLauncherForActivityResult(CreateDocument("*/*")) { uri ->
        val row = selected
        if (uri != null && row != null) task("Saving to phone…") {
            try { door.download(row) { requireNotNull(c.contentResolver.openOutputStream(uri)) } }
            catch (e: Exception) {  // half a file would look like a whole one
                runCatching { android.provider.DocumentsContract.deleteDocument(c.contentResolver, uri) }
                throw e
            }
            scope.launch { snack.showSnackbar("Saved to phone") }
        }
    }
    fun browse(to: String) { path = to; search = ""; query = ""; focus.clearFocus() }
    fun back() {
        when {
            viewing != null -> viewing = null
            dialog.isNotEmpty() -> { if (dialog == "Backup") nonce++; dialog = "" }
            search.isNotEmpty() || query.isNotEmpty() -> browse(path)
            path != "/" -> browse(path.substringBeforeLast('/').ifEmpty { "/" })
        }
    }
    fun open(row: Row) {
        when {
            row.folder -> browse(row.path)
            row.mime.startsWith("image/") || row.mime.startsWith("video/") -> viewing = row
            else -> task("Opening…") { door.openExternal(c, row) }
        }
    }
    BackHandler(viewing != null || dialog != "" || path != "/" || query != "" || search != "") { back() }
    LaunchedEffect(path, search, nonce, jobs.count { it.state.isFinished }) {
        loading = true
        error = ""
        rows = emptyList()
        try {
            val state = withContext(Dispatchers.IO) { door.state() }
            locked = state.optBoolean("locked") || state.optJSONObject("vault")?.optBoolean("locked") == true
            readOnly = state.optBoolean("read_only") || state.optJSONObject("drive")?.optBoolean("read_only") == true
            if (locked) error = "Unlock the vault on your computer."
            else rows = withContext(Dispatchers.IO) { door.list(path, search) }
            listState.scrollToItem(0)
        } catch (e: CancellationException) { throw e }
        catch (e: Exception) { error = problem(e) }
        finally { loading = false }
    }
    viewing?.let { row ->
        Viewer(door, row, { viewing = null }, {
            viewing = null
            task("Opening…") { door.openExternal(c, row) }
        })
        return
    }
    if (dialog == "Backup") {
        BackupScreen(door.pair.host, { dialog = ""; nonce++ }, { dialog = "Disconnect" })
        return
    }
    val writable = !readOnly && !locked && busy.isEmpty()
    Scaffold(modifier = Modifier.widthIn(max = 850.dp).fillMaxSize(), snackbarHost = { SnackbarHost(snack) },
        contentWindowInsets = WindowInsets(0), bottomBar = {
            Surface(tonalElevation = 2.dp) {
                Row(Modifier.fillMaxWidth().padding(12.dp).height(IntrinsicSize.Min),
                    verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    if (uploads.isEmpty()) {
                        OutlinedButton({ name = ""; dialog = "New folder" }, Modifier.weight(1f).fillMaxHeight(), enabled = writable) {
                            Icon(Icons.Outlined.CreateNewFolder, null)
                            Spacer(Modifier.width(8.dp))
                            Text("New folder")
                        }
                        Button({ picker.launch(arrayOf("*/*")) }, Modifier.weight(1f).fillMaxHeight(), enabled = writable) {
                            Icon(Icons.Outlined.FileUpload, null)
                            Spacer(Modifier.width(8.dp))
                            Text("Upload")
                        }
                    } else {
                        TextButton({ uploads = emptyList(); clear() }) { Text("Cancel") }
                        Button({
                            if (Build.VERSION.SDK_INT >= 33) notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
                            val destination = path
                            val files = uploads
                            task("Preparing files…") {
                                withContext(Dispatchers.IO) {
                                    queue(c.applicationContext, door.pair.pin, destination, files)
                                }
                                uploads = emptyList()
                                clear()
                            }
                        }, Modifier.weight(1f), enabled = writable && search.isEmpty()) {
                            Text("Send ${uploads.size} here")
                        }
                    }
                }
            }
        }) { padding ->
        Column(Modifier.fillMaxSize().padding(padding).padding(horizontal = 16.dp)) {
            Row(Modifier.padding(vertical = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                if (path != "/" || search.isNotEmpty()) IconButton({ back() }) {
                    Icon(Icons.AutoMirrored.Outlined.ArrowBack, "Go back")
                }
                Column(Modifier.weight(1f)) {
                    Text("VaultMesh", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.primary)
                    Text(if (search.isNotEmpty()) "Search results" else if (path == "/") "My files" else path.substringAfterLast('/'),
                        style = MaterialTheme.typography.headlineMedium, maxLines = 2, overflow = TextOverflow.Ellipsis,
                        fontWeight = FontWeight.Bold)
                }
                IconButton({ nonce++ }) { Icon(Icons.Outlined.Refresh, "Refresh") }
                IconButton({ dialog = "Backup" }) { Icon(Icons.Outlined.Settings, "Backup and connection") }
            }
            OutlinedTextField(query, { query = it; if (it.isEmpty()) search = "" }, Modifier.fillMaxWidth(),
                placeholder = { Text("Search all files") }, singleLine = true, shape = RoundedCornerShape(18.dp),
                leadingIcon = { Icon(Icons.Outlined.Search, null) },
                trailingIcon = { if (query.isNotEmpty()) IconButton({ browse(path) }) { Icon(Icons.Outlined.Close, "Clear search") } },
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                keyboardActions = KeyboardActions(onSearch = { search = query.trim(); focus.clearFocus() }))
            Text(when {
                readOnly -> "Read-only drive"
                uploads.isNotEmpty() -> "Choose a destination · $path"
                path != "/" && search.isEmpty() -> path
                rows.size == 1 -> "1 item  ·  ${door.pair.host}"
                else -> "${rows.size} items  ·  ${door.pair.host}"
            }, Modifier.padding(vertical = 12.dp), style = MaterialTheme.typography.bodyMedium, maxLines = 2,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            if (pending != null || busy.isNotEmpty() || loading) {
                if (busy.isNotEmpty()) Text(busy)
                pending?.let { Text(it.progress.getString("message") ?: "Upload queued") }
                val percent = pending?.progress?.getInt("percent", -1) ?: -1
                if (percent >= 0) LinearProgressIndicator({ percent / 100f }, Modifier.fillMaxWidth())
                else LinearProgressIndicator(Modifier.fillMaxWidth())
            }
            if (error.isNotEmpty()) {
                Text(error, color = MaterialTheme.colorScheme.error)
                TextButton({ nonce++ }) { Text("Try again") }
            }
            PullToRefreshBox(loading, { nonce++ }, Modifier.weight(1f).fillMaxWidth()) {
                LazyColumn(state = listState, modifier = Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    if (rows.isEmpty() && !loading && error.isEmpty()) item {
                        Column(Modifier.fillMaxWidth().padding(36.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            Icon(Icons.Outlined.FolderOpen, null, Modifier.size(52.dp))
                            Text(if (search.isNotEmpty()) "No matching files" else "This folder is empty")
                        }
                    }
                    items(rows, key = { it.id }) { row ->
                        FileLine(row, writable, { open(row) }) { action ->
                            selected = row
                            name = row.name
                            when (action) {
                                "Save to phone" -> save.launch(row.name)
                                "Open with" -> task("Opening…") { door.openExternal(c, row) }
                                else -> dialog = action
                            }
                        }
                    }
                    item { Spacer(Modifier.height(12.dp)) }
                }
            }
        }
    }
    if (dialog.isNotEmpty()) {
        val mode = dialog
        val row = selected
        val edit = mode in listOf("New folder", "Rename")
        val parent = if (mode == "Rename") row!!.path.substringBeforeLast('/') else path
        AlertDialog(onDismissRequest = { dialog = "" }, title = { Text(mode) }, text = {
            if (edit) OutlinedTextField(name, { name = it }, label = { Text("Name") }, singleLine = true)
            else Text(if (mode == "Disconnect") "Remove the pairing and turn off camera backup? Your files stay on the drive."
                else "Move “${row?.name}” to the trash? You can restore it on your computer.")
        }, dismissButton = { TextButton({ dialog = "" }) { Text("Cancel") } },
            confirmButton = {
                TextButton({
                    dialog = ""
                    if (mode == "Disconnect") disconnect()
                    else task("Updating…") {
                        withContext(Dispatchers.IO) {
                            when (mode) {
                                "New folder" -> door.action("mkdir", "path" to join(path, name))
                                "Rename" -> door.action("move", "src" to row!!.path, "dst" to join(parent, name))
                                else -> door.action("delete", "paths" to JSONArray().put(row!!.path))
                            }
                        }
                        nonce++
                        if (mode == "Move to trash") scope.launch {
                            if (snack.showSnackbar("Moved to trash", "Undo") == SnackbarResult.ActionPerformed)
                                task("Restoring…") {
                                    withContext(Dispatchers.IO) { door.action("restore", "id" to row!!.id) }
                                    nonce++
                                }
                        }
                    }
                }, enabled = !edit || runCatching { join(parent, name) }.isSuccess) {
                    Text(if (edit) "Save" else mode)
                }
            })
    }
}

@Composable
private fun FileLine(row: Row, writable: Boolean, open: () -> Unit, choose: (String) -> Unit) {
    var menu by remember { mutableStateOf(false) }
    val icon = when {
        row.folder -> Icons.Outlined.Folder
        row.mime.startsWith("image/") -> Icons.Outlined.Image
        row.mime.startsWith("video/") -> Icons.Outlined.Movie
        else -> Icons.Outlined.Description
    }
    Surface(shape = RoundedCornerShape(13.dp)) {
        Row(Modifier.fillMaxWidth().clickable(onClick = open).padding(start = 14.dp, top = 8.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Icon(icon, if (row.folder) "Folder" else null, Modifier.size(30.dp),
                tint = if (row.folder) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.secondary)
            Column(Modifier.padding(horizontal = 14.dp).weight(1f)) {
                Text(row.name, maxLines = 2, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Medium)
                val size = if (row.folder) "" else Formatter.formatShortFileSize(LocalContext.current, row.size) + "  ·  "
                Text(size + DateFormat.getDateInstance().format(Date(row.time * 1000)),
                    style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Box {
                if (writable || !row.folder) IconButton({ menu = true }) {
                    Icon(Icons.Outlined.MoreVert, "Options for ${row.name}")
                }
                DropdownMenu(menu, { menu = false }) {
                    val options = buildList {
                        if (!row.folder) { add("Open with"); add("Save to phone") }
                        if (writable) { add("Rename"); add("Move to trash") }
                    }
                    options.forEach { option -> DropdownMenuItem({ Text(option) }, {
                        menu = false
                        choose(option)
                    }) }
                }
            }
        }
    }
}
