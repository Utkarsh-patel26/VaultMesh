package app.vaultmesh

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.AtomicFile
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

object PairStore {
    private const val alias = "VaultMesh pairing"
    private fun file(c: Context) = AtomicFile(c.noBackupFilesDir.resolve("computer"))
    private fun key(): SecretKey {
        val store = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        return store.getKey(alias, null) as? SecretKey ?: KeyGenerator.getInstance("AES", "AndroidKeyStore").run {
            init(KeyGenParameterSpec.Builder(alias, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM).setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build())
            generateKey()
        }
    }

    @Synchronized fun save(c: Context, link: String) {
        Pairing.parse(link)
        val aes = Cipher.getInstance("AES/GCM/NoPadding").apply { init(Cipher.ENCRYPT_MODE, key()) }
        val bytes = aes.iv + aes.doFinal(link.toByteArray())
        val store = file(c)
        val stream = store.startWrite()
        try {
            stream.write(bytes)
            store.finishWrite(stream)
        } catch (e: Exception) {
            store.failWrite(stream)
            throw e
        }
    }

    @Synchronized fun load(c: Context): Pairing? = runCatching {
        val bytes = file(c).readFully()
        val aes = Cipher.getInstance("AES/GCM/NoPadding")
        aes.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, bytes, 0, 12))
        Pairing.parse(String(aes.doFinal(bytes, 12, bytes.size - 12)))
    }.getOrNull()

    @Synchronized fun forget(c: Context, pair: Pairing) {
        if (load(c)?.bearer == pair.bearer) {
            file(c).delete()
            c.prefs.edit().putBoolean("enabled", false).commit()
        }
    }
}
val Context.prefs get() = getSharedPreferences("settings", Context.MODE_PRIVATE)
fun Context.door(pair: Pairing) = Door(pair) { PairStore.forget(this, pair) }
