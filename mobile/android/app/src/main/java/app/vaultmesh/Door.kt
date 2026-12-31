package app.vaultmesh

import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.io.IOException
import java.io.InputStream
import java.net.URI
import java.net.URLDecoder
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.net.ssl.*

class Pairing private constructor(val host: String, val port: Int, val pin: String, internal val bearer: String) {
    val base = HttpUrl.Builder().scheme("https").host(host).port(port).build()

    companion object {
        fun parse(raw: String): Pairing {
            require(raw.length <= 2048)
            val uri = URI(raw.trim())
            require(uri.scheme == "vaultmesh" && uri.rawAuthority == "pair" && uri.path.isEmpty() && uri.fragment == null)
            val entries = requireNotNull(uri.rawQuery).split("&")
            require(entries.size == 4)
            val args = entries.associate { it.substringBefore("=") to URLDecoder.decode(it.substringAfter("=", ""), "UTF-8") }
            val host = args.getValue("host")
            val port = args.getValue("port")
            val pin = args.getValue("pin").lowercase()
            val key = args.getValue("key")
            require(host.split(".").let { parts -> parts.size == 4 && parts.all {
                it.toIntOrNull()?.let { n -> n in 0..255 && it == n.toString() } == true
            } } || (':' in host && host.matches(Regex("[a-fA-F0-9:]+"))))
            require(port.matches(Regex("[0-9]{1,5}")) && port.toInt() in 1..65535)
            require(pin.matches(Regex("[0-9a-f]{64}")) && key.matches(Regex("[a-zA-Z0-9_-]{1,512}")))
            return Pairing(host, port.toInt(), pin, key)
        }
    }
}

fun sha256(bytes: ByteArray) = MessageDigest.getInstance("SHA-256").digest(bytes)
    .joinToString("") { "%02x".format(it) }

class Pin(private val expected: String) : X509TrustManager {
    override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
    override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) {
        throw CertificateException()
    }
    override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
        if (chain.isEmpty() || sha256(chain.first().encoded) != expected) throw CertificateException("Certificate changed")
    }
}

class HttpFailure(val status: Int) : IOException("HTTP $status")

/** The file on the phone cannot be read. Trying the connection again would not help. */
class SourceFailure(cause: Throwable? = null) : IOException("The file on the phone could not be read", cause)

/** Android reports a dropped connection as an SSLException too, so only a refused certificate counts. */
fun wrongComputer(e: Throwable) = e is SSLPeerUnverifiedException ||
    generateSequence(e) { it.cause }.take(10).any { it is CertificateException }

data class Row(val id: String, val path: String, val name: String, val folder: Boolean, val size: Long, val time: Long) {
    constructor(json: JSONObject) : this(json.getString("id"), json.getString("path"), json.getString("name"),
        json.getBoolean("dir"), json.getLong("size"), json.optDouble("mtime", 0.0).toLong())
}
fun join(folder: String, name: String): String {
    require(name.isNotBlank() && name !in setOf(".", "..") && name.none { it == '/' || it == '\\' || it.code < 32 })
    return folder.trimEnd('/') + "/" + name
}

class Door(val pair: Pairing, val rejected: () -> Unit = {}) {
    private val trust = Pin(pair.pin)
    @Volatile private var invalid = false
    val client = OkHttpClient.Builder()
        .sslSocketFactory(SSLContext.getInstance("TLS").apply { init(null, arrayOf(trust), null) }.socketFactory, trust)
        .hostnameVerifier { _, session -> sha256(session.peerCertificates.first().encoded) == pair.pin }
        .retryOnConnectionFailure(false).followRedirects(false).followSslRedirects(false)
        .connectTimeout(7, TimeUnit.SECONDS).readTimeout(90, TimeUnit.SECONDS).writeTimeout(90, TimeUnit.SECONDS)
        .addInterceptor { chain ->
            val request = chain.request()
            if (invalid) throw HttpFailure(401)
            if (request.url.scheme != "https" || request.url.host != pair.base.host ||
                request.url.port != pair.port || !request.url.encodedPath.startsWith("/api/")) throw IOException("Wrong endpoint")
            val response = chain.proceed(request.newBuilder().removeHeader("Origin")
                .header("Authorization", "Bearer " + pair.bearer).build())
            if (response.code == 401) {
                invalid = true
                rejected()
            }
            response
        }.build()

    private fun url(route: String, params: Map<String, String>) = pair.base.newBuilder()
        .addPathSegments("api/$route").apply { params.forEach { (k, v) -> addQueryParameter(k, v) } }.build()
    fun file(path: String) = url("file", mapOf("path" to path))
    fun <T> request(req: Request, read: (ResponseBody) -> T): T = client.newCall(req).execute().use {
        if (!it.isSuccessful) throw HttpFailure(it.code)
        read(requireNotNull(it.body))
    }
    private fun json(route: String, params: Map<String, String> = emptyMap(), configure: Request.Builder.() -> Unit = {}) =
        request(Request.Builder().url(url(route, params)).apply(configure).build()) { JSONObject(it.string()) }
    fun state() = json("state")
    fun list(path: String, query: String = ""): List<Row> {
        val rows = json("list", if (query.isBlank()) mapOf("path" to path) else mapOf("q" to query)).getJSONArray("rows")
        return List(rows.length()) { Row(rows.getJSONObject(it)) }.sortedWith(compareBy({ !it.folder }, { it.name.lowercase() }))
    }
    fun action(name: String, vararg fields: Pair<String, Any>) = json("do/$name") {
        post(JSONObject(fields.toMap()).toString().toRequestBody("application/json".toMediaType()))
    }
    fun upload(path: String, time: Long, total: Long, input: InputStream, keep: Boolean, progress: (Long) -> Unit): Row {
        require(total >= 0)
        val id = UUID.randomUUID().toString()
        val buffer = ByteArray(1024 * 1024)
        var offset = 0L
        do {
            val length = minOf(buffer.size.toLong(), total - offset).toInt()
            var n = 0
            while (n < length) {
                val got = try { input.read(buffer, n, length - n) } catch (e: IOException) { throw SourceFailure(e) }
                if (got <= 0) throw SourceFailure()
                n += got
            }
            val params = mutableMapOf("path" to path, "mtime" to time.toString(), "id" to id,
                "at" to offset.toString(), "size" to total.toString())
            if (keep) params["keep"] = "1"
            if (offset + n == total && input.read() != -1) throw SourceFailure()
            val answer = try {
                json("file", params) { put(buffer.toRequestBody(null, 0, n)) }
            } catch (e: HttpFailure) {
                // The computer restarted and no longer knows the first pieces. Sending from the start works.
                if (offset > 0 && e.status in setOf(400, 409)) throw IOException("Upload interrupted", e)
                throw e
            }
            offset += n
            if (offset == total) {
                val row = Row(answer)
                if (row.size != total) throw IOException("Check the stored size")
                progress(offset)
                return row
            }
            if (answer.optLong("got", -1) != offset) throw IOException("Upload interrupted")
            progress(offset)
        } while (true)
    }
}
