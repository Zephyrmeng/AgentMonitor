package dev.agentmonitor

import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.GeneralSecurityException
import java.security.KeyStore
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

internal interface StringStorage {
    fun read(key: String): String?
    fun write(changes: Map<String, String?>, durable: Boolean = true): Boolean
}

internal class PreferenceStrings(private val preferences: SharedPreferences) : StringStorage {
    override fun read(key: String): String? = try {
        preferences.getString(key, null)
    } catch (_: ClassCastException) {
        null
    }

    override fun write(changes: Map<String, String?>, durable: Boolean): Boolean {
        val editor = preferences.edit()
        changes.forEach { (key, value) -> if (value == null) editor.remove(key) else editor.putString(key, value) }
        if (durable) return editor.commit()
        editor.apply()
        return true
    }
}

internal data class EncryptedCredential(val iv: ByteArray, val ciphertext: ByteArray)

internal interface CredentialCipher {
    fun encrypt(plaintext: ByteArray, context: ByteArray): EncryptedCredential
    fun decrypt(encrypted: EncryptedCredential, context: ByteArray): ByteArray
}

internal class AesGcmCredentialCipher(private val key: (create: Boolean) -> SecretKey) : CredentialCipher {
    override fun encrypt(plaintext: ByteArray, context: ByteArray): EncryptedCredential {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key(true))
        cipher.updateAAD(context)
        return EncryptedCredential(cipher.iv, cipher.doFinal(plaintext))
    }

    override fun decrypt(encrypted: EncryptedCredential, context: ByteArray): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(false), GCMParameterSpec(128, encrypted.iv))
        cipher.updateAAD(context)
        return cipher.doFinal(encrypted.ciphertext)
    }
}

internal object AndroidCredentialKey {
    private const val ALIAS = "agentmonitor.viewer.aes.v1"

    @Synchronized
    fun get(create: Boolean): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        (keyStore.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        if (!create) throw GeneralSecurityException("Viewer key unavailable")
        return KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore").apply {
            init(
                KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                    .setKeySize(256)
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .build(),
            )
        }.generateKey()
    }
}

internal sealed interface CredentialRead {
    data class Value(val token: String) : CredentialRead
    data object Missing : CredentialRead
    data object ReadError : CredentialRead
}

internal class SecureCredentialStore(
    private val storage: StringStorage,
    private val cipher: CredentialCipher = AesGcmCredentialCipher(AndroidCredentialKey::get),
) {
    private val encoder = Base64.getEncoder()
    private val decoder = Base64.getDecoder()

    @Synchronized
    fun save(reference: String, token: String): Boolean {
        if (token.isEmpty() || isCollectorToken(token) || token.any { it.code !in 33..126 }) return false
        return try {
            val encrypted = cipher.encrypt(token.toByteArray(), reference.toByteArray())
            val packed = encoder.encodeToString(encrypted.iv) + "." + encoder.encodeToString(encrypted.ciphertext)
            storage.write(mapOf(reference to packed)) && read(reference) == token
        } catch (_: Exception) {
            false
        }
    }

    @Synchronized
    fun readChecked(reference: String): CredentialRead {
        val raw = storage.read(reference) ?: return CredentialRead.Missing
        val parts = raw.split('.', limit = 2).takeIf { it.size == 2 } ?: return CredentialRead.ReadError
        return try {
            val sealed = EncryptedCredential(decoder.decode(parts[0]), decoder.decode(parts[1]))
            val token = cipher.decrypt(sealed, reference.toByteArray()).decodeToString(throwOnInvalidSequence = true)
            if (token.isNotEmpty() && !isCollectorToken(token) && token.all { ch -> ch.code in 33..126 }) {
                CredentialRead.Value(token)
            } else CredentialRead.ReadError
        } catch (_: Exception) {
            CredentialRead.ReadError
        }
    }

    @Synchronized
    fun read(reference: String): String? = (readChecked(reference) as? CredentialRead.Value)?.token

    @Synchronized
    fun remove(reference: String) {
        storage.write(mapOf(reference to null))
    }
}
