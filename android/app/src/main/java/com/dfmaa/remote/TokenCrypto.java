package com.dfmaa.remote;

import android.content.Context;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/**
 * 用 Android Keystore 中的 AES-GCM 密钥保护访问令牌。
 * 令牌不会明文写入 SharedPreferences，也不会出现在日志中。
 */
final class TokenCrypto {

    private static final String KEYSTORE = "AndroidKeyStore";
    private static final String ALIAS = "dfmaa_remote_token_key";
    private static final String TRANSFORMATION = "AES/GCM/NoPadding";
    private static final int IV_BYTES = 12;
    private static final int TAG_BITS = 128;

    private TokenCrypto() {
    }

    static String encrypt(Context context, String plainText) throws GeneralSecurityException, IOException {
        SecretKey key = getOrCreateKey();
        Cipher cipher = Cipher.getInstance(TRANSFORMATION);
        cipher.init(Cipher.ENCRYPT_MODE, key);
        byte[] iv = cipher.getIV();
        if (iv == null || iv.length != IV_BYTES) {
            throw new GeneralSecurityException("unexpected IV length");
        }
        byte[] cipherText = cipher.doFinal(plainText.getBytes(StandardCharsets.UTF_8));
        return Base64.encodeToString(iv, Base64.NO_WRAP)
                + ":"
                + Base64.encodeToString(cipherText, Base64.NO_WRAP);
    }

    static String decrypt(Context context, String encoded) throws GeneralSecurityException, IOException {
        if (encoded == null || encoded.isEmpty()) {
            return "";
        }
        String[] parts = encoded.split(":", 2);
        if (parts.length != 2) {
            throw new GeneralSecurityException("invalid token payload");
        }
        byte[] iv = Base64.decode(parts[0], Base64.NO_WRAP);
        byte[] cipherText = Base64.decode(parts[1], Base64.NO_WRAP);
        if (iv.length != IV_BYTES) {
            throw new GeneralSecurityException("invalid token IV");
        }
        SecretKey key = getKey();
        if (key == null) {
            throw new GeneralSecurityException("token key missing");
        }
        Cipher cipher = Cipher.getInstance(TRANSFORMATION);
        cipher.init(Cipher.DECRYPT_MODE, key, new GCMParameterSpec(TAG_BITS, iv));
        byte[] plain = cipher.doFinal(cipherText);
        return new String(plain, StandardCharsets.UTF_8);
    }

    private static KeyStore loadKeyStore() throws GeneralSecurityException, IOException {
        KeyStore keyStore = KeyStore.getInstance(KEYSTORE);
        keyStore.load(null);
        return keyStore;
    }

    private static SecretKey getKey() throws GeneralSecurityException, IOException {
        KeyStore keyStore = loadKeyStore();
        if (!keyStore.containsAlias(ALIAS)) {
            return null;
        }
        java.security.Key key = keyStore.getKey(ALIAS, null);
        if (!(key instanceof SecretKey)) {
            throw new GeneralSecurityException("token key type invalid");
        }
        return (SecretKey) key;
    }

    private static SecretKey getOrCreateKey() throws GeneralSecurityException, IOException {
        SecretKey existing = getKey();
        if (existing != null) {
            return existing;
        }
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE);
        KeyGenParameterSpec.Builder builder = new KeyGenParameterSpec.Builder(
                ALIAS, KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .setRandomizedEncryptionRequired(true);
        generator.init(builder.build());
        return generator.generateKey();
    }
}
