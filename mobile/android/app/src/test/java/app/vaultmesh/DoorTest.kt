package app.vaultmesh

import okhttp3.mockwebserver.*
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import org.junit.Assert.*
import org.junit.Test
import java.io.IOException
import java.security.cert.CertificateException
import javax.net.ssl.*

class DoorTest {
    private val link = "vaultmesh://pair?host=10.0.2.2&port=47616&pin=" + "a".repeat(64) + "&key=fake_demo"
    @Test fun links() {
        assertEquals("10.0.2.2", Pairing.parse(link).host)
        for (bad in listOf("", link.replace("pair", "evil"), link.replace("47616", "65536"),
            link.replace("10.0", "999.0"), link.replace("pin=", "pin=z"), link + "&key=test",
            link + "#a", link + "%0a", link.replace("vaultmesh", "https"))) {
            assertTrue(runCatching { Pairing.parse(bad) }.isFailure)
        }
    }
    @Test fun changedCertificate() {
        val one = HeldCertificate.Builder().build().certificate
        val other = HeldCertificate.Builder().build().certificate
        val pin = Pin(sha256(one.encoded))
        pin.checkServerTrusted(arrayOf(one), "RSA")
        assertThrows(CertificateException::class.java) { pin.checkServerTrusted(arrayOf(other, one), "RSA") }
    }

    private fun server(test: (MockWebServer, Door) -> Unit) {
        val cert = HeldCertificate.Builder().commonName("unrelated.example").build()
        MockWebServer().use { s ->
            s.useHttps(HandshakeCertificates.Builder().heldCertificate(cert).build().sslSocketFactory(), false)
            s.start()
            val uri = link.replace("10.0.2.2", "127.0.0.1").replace("47616", s.port.toString())
                .replace("a".repeat(64), sha256(cert.certificate.encoded))
            test(s, Door(Pairing.parse(uri)))
        }
    }
    @Test fun stoppedAfter401() = server { s, door ->
        s.enqueue(MockResponse().setResponseCode(401))
        repeat(2) { assertThrows(HttpFailure::class.java) { door.state() } }
        assertEquals(1, s.requestCount)
        val r = s.takeRequest()
        assertNull(r.getHeader("Origin"))
        assertEquals("Bearer fake_demo", r.getHeader("Authorization"))
        assertThrows(IOException::class.java) {
            Door(Pairing.parse(link.replace("10.0.2.2", "127.0.0.1").replace("47616", s.port.toString()))).state()
        }
    }

    @Test fun droppedConnectionsAreTriedAgain() {
        // Android words a reset connection like this. It says nothing about the certificate.
        val dropped = SSLException("Read error: I/O error during system call, Connection reset by peer")
        assertTrue(retryable(dropped))
        assertFalse(problem(dropped).contains("certificate"))
        val refused = SSLHandshakeException("handshake").apply { initCause(CertificateException("Certificate changed")) }
        for (e in listOf(refused, SSLPeerUnverifiedException("no"))) {
            assertFalse(retryable(e))
            assertTrue(problem(e).contains("certificate"))
        }
        assertFalse(retryable(SourceFailure()))
        assertFalse(retryable(HttpFailure(403)))
        assertTrue(retryable(HttpFailure(423)))
    }

    @Test fun computerRestartedBetweenPieces() = server { s, door ->
        val bytes = ByteArray(1048581)
        s.enqueue(MockResponse().setBody("""{"got":1048576}"""))
        s.enqueue(MockResponse().setResponseCode(400))
        val e = assertThrows(IOException::class.java) { door.upload("/a", 1, bytes.size.toLong(), bytes.inputStream(), true) {} }
        assertTrue(retryable(e))
        s.enqueue(MockResponse().setResponseCode(400))
        val first = assertThrows(IOException::class.java) { door.upload("/a", 1, 1, bytes.inputStream(0, 1), true) {} }
        assertFalse(retryable(first))
    }

    @Test fun answerLostAfterStoring() = server { s, door ->
        val rows = """{"rows":[{"id":"1","path":"/a (2).jpg","name":"a (2).jpg","dir":false,"size":9,"mtime":77.0}]}"""
        repeat(3) { s.enqueue(MockResponse().setBody(rows)) }
        assertTrue(arrived(door, "/a.jpg", 9, 77))
        assertFalse(arrived(door, "/a.jpg", 9, 78))
        assertFalse(arrived(door, "/b.jpg", 9, 77))
        s.enqueue(MockResponse().setResponseCode(404))
        assertFalse(arrived(door, "/new/a.jpg", 9, 77))
    }

    @Test fun pieces() = server { s, door ->
        val bytes = ByteArray(1048581) { it.toByte() }
        fun send() = door.upload("/a & b", 123, bytes.size.toLong(), bytes.inputStream(), true) {}
        s.enqueue(MockResponse().setBody("""{"got":2}"""))
        assertThrows(IOException::class.java) { send() }
        val failed = s.takeRequest().requestUrl!!
        s.enqueue(MockResponse().setBody("""{"got":1048576}"""))
        s.enqueue(MockResponse().setBody("""{"id":"ok","path":"/a","name":"a","dir":false,"size":1048581}"""))
        assertEquals(1048581L, send().size)
        val a = s.takeRequest()
        val b = s.takeRequest()
        assertNotEquals(failed.queryParameter("id"), a.requestUrl!!.queryParameter("id"))
        assertEquals(a.requestUrl!!.queryParameter("id"), b.requestUrl!!.queryParameter("id"))
        assertEquals("1048576", b.requestUrl!!.queryParameter("at"))
        assertEquals("/a & b", a.requestUrl!!.queryParameter("path"))
        assertArrayEquals(bytes, a.body.readByteArray() + b.body.readByteArray())
    }
}
