package app.vaultmesh

import okhttp3.Request
import org.json.JSONArray
import org.junit.Assert.*
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import java.util.UUID

class DemoTest {
    @Test fun loopbackPhone() {
        val log = System.getenv("VAULTMESH_DEMO_LOG")
        assumeTrue(log != null)
        val line = File(log!!).readLines().first { it.contains("vaultmesh://pair") }
            .substringAfter("vaultmesh://pair")
        val pair = Pairing.parse("vaultmesh://pair" + line.replace("host=10.0.2.2", "host=127.0.0.1"))
        require(pair.host == "127.0.0.1" && pair.bearer == "fake_android_pairing_only")
        val door = Door(pair)
        assertEquals("ready", door.state().getString("status"))
        assertTrue(door.list("/").any { it.name == "Welcome.txt" })
        val folder = "/Demo " + UUID.randomUUID().toString().take(6)
        door.action("mkdir", "path" to folder)
        val path = "$folder/sample.bin"
        val bytes = ByteArray(2160700) { (it % 79).toByte() }
        val row = door.upload(path, 1777777777, bytes.size.toLong(), bytes.inputStream(), true) {}
        assertTrue(door.list("/", "sample.bin").any { it.id == row.id })
        val req = Request.Builder().url(door.file(path)).header("Range", "bytes=1222222-1333333").build()
        assertArrayEquals(bytes.copyOfRange(1222222, 1333334), door.request(req) { it.bytes() })
        val renamed = "$folder/renamed.bin"
        door.action("move", "src" to path, "dst" to renamed)
        door.action("delete", "paths" to JSONArray().put(renamed))
        assertTrue(door.list(folder).isEmpty())
        door.action("restore", "id" to row.id)
        assertEquals("renamed.bin", door.list(folder).single().name)
        door.action("delete", "paths" to JSONArray().put(folder))
    }
}
