package app.vaultmesh

import org.junit.Assert.*
import org.junit.Test
import java.time.ZoneOffset

class BackupTest {
    @Test fun due() {
        val p = Photo("demo", "a.jpg", 18, 123, 123, 456, true, false)
        assertTrue(p.due(123, false))
        assertFalse(p.due(124, false))
        assertTrue(p.due(999, true))
        assertFalse(p.copy(camera = false).due(0, true))
        assertFalse(p.copy(pending = true).due(0, true))
        assertFalse(p.copy(bytes = 0).due(0, true))
        assertEquals("/Phone/Test/Camera/1970-01", p.folder("Test", ZoneOffset.UTC))
    }
    @Test fun anotherPhotoWithTheSameNameAndSize() {
        val p = Photo("demo", "a.jpg", 18, 123, 123, 456, true, false)
        val row = Row("1", "/a.jpg", "a.jpg", false, 18, 456)
        assertTrue(p.isRow(row, false))  // installed again: already there
        assertFalse(p.isRow(row.copy(time = 789), false))
        assertTrue(p.isRow(row.copy(time = 789), true))
        assertFalse(p.isRow(row.copy(size = 9), true))
        assertFalse(p.isRow(row.copy(folder = true), true))
    }
    @Test fun interruption() {
        for (cut in 0..15) {
            var step = 0
            fun crash() { if (step++ == cut) throw InterruptedException() }
            val data = mutableMapOf<String, Pair<String, Boolean>>()
            val drive = mutableMapOf("a.jpg" to 77L)
            var writes = 0
            repeat(3) {
                val db = object : Ledger {
                    override fun record(id: String): Pair<String, Boolean>? {
                        crash()
                        return data[id]
                    }
                    override fun save(id: String, path: String, done: Boolean) {
                        crash()
                        data[id] = path to done
                        crash()
                    }
                }
                try {
                    storeOnce(db, "id", "a.jpg", { path, _ -> crash(); drive[path]?.let { it == 12L } }) { path ->
                        crash()
                        writes++
                        drive[path] = 12
                        crash()
                    }
                } catch (_: InterruptedException) { }
            }
            assertEquals(1, writes)
            assertEquals(2, drive.size)
            assertTrue(data.getValue("id").second)
        }
    }
}
