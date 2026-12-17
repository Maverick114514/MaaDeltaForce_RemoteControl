package com.dfmaa.remote;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ConnectException;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.security.cert.Certificate;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.Collection;
import java.util.Locale;
import java.util.UUID;
import java.util.regex.Pattern;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLException;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.TrustManager;
import javax.net.ssl.TrustManagerFactory;
import javax.net.ssl.X509TrustManager;

/** DFMAA 远端 Agent HTTP(S) 协议的最小 Android 客户端（仅使用系统 API，无第三方依赖）。 */
final class AgentApi {

    static final int PROTOCOL_VERSION = 1;
    private static final int MAX_REQUEST_BYTES = 64 * 1024;
    private static final int MAX_RESPONSE_BYTES = 4 * 1024 * 1024;
    private static final int MAX_ERROR_MESSAGE = 300;
    private static final Pattern REQUEST_ID = Pattern.compile("^[A-Za-z0-9._-]{1,64}$");

    private AgentApi() {
    }

    static final class ApiException extends Exception {
        final String code;
        final int httpStatus;
        /**
         * 为 true 表示请求可能已在远端生效（网络错误、2xx 后响应损坏等）。
         * 对 start_job 必须保留 pending 请求并用同一 request_id 重试。
         */
        final boolean mayStillRun;

        ApiException(String code, String message, int httpStatus, boolean mayStillRun) {
            super(truncate(message == null || message.isEmpty() ? code : message));
            this.code = code == null || code.isEmpty() ? "remote_failed" : code;
            this.httpStatus = httpStatus;
            this.mayStillRun = mayStillRun;
        }

        String display() {
            return code + ": " + getMessage();
        }
    }

    private static String truncate(String text) {
        return text.length() <= MAX_ERROR_MESSAGE ? text : text.substring(0, MAX_ERROR_MESSAGE - 1) + "…";
    }

    /** 与桌面端客户端一致：只接受 http(s)、禁止 URL 凭据/查询/片段，非回环主机必须使用 https。 */
    static String normalizeBaseUrl(String raw) throws ApiException {
        if (raw == null || raw.trim().isEmpty()) {
            throw new ApiException("invalid_request", "缺少远端 Agent URL", 0, false);
        }
        String trimmed = raw.trim();
        while (trimmed.endsWith("/")) {
            trimmed = trimmed.substring(0, trimmed.length() - 1);
        }
        URI uri;
        try {
            uri = new URI(trimmed);
        } catch (URISyntaxException e) {
            throw new ApiException("invalid_request", "远端 Agent URL 格式不正确", 0, false);
        }
        String scheme = uri.getScheme();
        if (scheme == null) {
            throw new ApiException("invalid_request", "远端 Agent URL 缺少 http/https 协议", 0, false);
        }
        scheme = scheme.toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) {
            throw new ApiException("invalid_request", "远端 Agent URL 只支持 http/https", 0, false);
        }
        if (uri.getRawUserInfo() != null) {
            throw new ApiException("invalid_request", "远端 Agent URL 不能包含用户名或密码", 0, false);
        }
        if (uri.getRawQuery() != null || uri.getRawFragment() != null) {
            throw new ApiException("invalid_request", "远端 Agent URL 不能包含查询参数或片段", 0, false);
        }
        String host = uri.getHost();
        if (host == null || host.isEmpty()) {
            throw new ApiException("invalid_request", "远端 Agent URL 缺少主机名", 0, false);
        }
        if (host.startsWith("[") && host.endsWith("]")) {
            host = host.substring(1, host.length() - 1);
        }
        int port = uri.getPort();
        if (port == 0 || port > 65535) {
            throw new ApiException("invalid_request", "远端 Agent URL 端口无效", 0, false);
        }
        String lowerHost = host.toLowerCase(Locale.ROOT);
        boolean loopback = lowerHost.equals("localhost") || lowerHost.equals("127.0.0.1") || lowerHost.equals("::1");
        if (scheme.equals("http") && !loopback) {
            throw new ApiException("invalid_request", "非回环地址必须使用 https://", 0, false);
        }
        if (uri.getRawPath() != null && uri.getRawPath().endsWith("/v1/commands")) {
            throw new ApiException("invalid_request", "URL 只需填写 Agent 根地址，不要包含 /v1/commands", 0, false);
        }
        return trimmed;
    }

    static void validateToken(String token) throws ApiException {
        if (token == null || token.length() < 24) {
            throw new ApiException("invalid_request", "令牌长度至少为 24 个字符", 0, false);
        }
        for (int i = 0; i < token.length(); i++) {
            char ch = token.charAt(i);
            if (Character.isWhitespace(ch) || Character.isISOControl(ch)) {
                throw new ApiException("invalid_request", "令牌不能包含空白或控制字符", 0, false);
            }
        }
    }

    static void validateCaFile(File caFile) throws ApiException {
        buildSslContext(caFile);
    }

    /** 与桌面端一致：SHA-256 指纹可带冒号/连字符，可带 sha256: 前缀；返回大写冒号分隔格式。 */
    static String normalizeFingerprint(String raw) throws ApiException {
        if (raw == null) {
            throw new ApiException("invalid_request", "证书指纹不能为空", 0, false);
        }
        String text = raw.trim();
        if (text.toLowerCase(Locale.ROOT).startsWith("sha256:")) {
            text = text.substring(7).trim();
        }
        String compact = text.replace(":", " ").replace("-", " ").replaceAll("\\s+", "");
        if (compact.length() != 64 || !compact.matches("[0-9a-fA-F]{64}")) {
            throw new ApiException("invalid_request",
                    "证书指纹必须是 SHA-256（64 个十六进制字符，可带冒号分隔）", 0, false);
        }
        String upper = compact.toUpperCase(Locale.ROOT);
        StringBuilder builder = new StringBuilder(95);
        for (int i = 0; i < upper.length(); i += 2) {
            if (i > 0) {
                builder.append(':');
            }
            builder.append(upper, i, i + 2);
        }
        return builder.toString();
    }

    private static byte[] hexToBytes(String fingerprint) {
        String compact = fingerprint.replace(":", "");
        byte[] result = new byte[compact.length() / 2];
        for (int i = 0; i < result.length; i++) {
            result[i] = (byte) Integer.parseInt(compact.substring(i * 2, i * 2 + 2), 16);
        }
        return result;
    }

    /** 证书指纹固定：只信任与固定 SHA-256 完全一致的服务器证书（证书即身份）。 */
    private static SSLContext buildPinSslContext(String fingerprint) throws ApiException {
        final byte[] expected = hexToBytes(normalizeFingerprint(fingerprint));
        try {
            X509TrustManager pinManager = new X509TrustManager() {
                @Override
                public void checkClientTrusted(X509Certificate[] chain, String authType)
                        throws CertificateException {
                    throw new CertificateException("客户端证书不受信任");
                }

                @Override
                public void checkServerTrusted(X509Certificate[] chain, String authType)
                        throws CertificateException {
                    if (chain == null || chain.length == 0) {
                        throw new CertificateException("服务器未提供证书");
                    }
                    try {
                        byte[] actual = MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded());
                        if (!MessageDigest.isEqual(actual, expected)) {
                            throw new CertificateException("服务器证书指纹与固定值不一致");
                        }
                    } catch (CertificateException e) {
                        throw e;
                    } catch (Exception e) {
                        throw new CertificateException("无法校验服务器证书指纹");
                    }
                }

                @Override
                public X509Certificate[] getAcceptedIssuers() {
                    return new X509Certificate[0];
                }
            };
            SSLContext context = SSLContext.getInstance("TLS");
            context.init(null, new TrustManager[]{pinManager}, new SecureRandom());
            return context;
        } catch (Exception e) {
            throw new ApiException("tls_config_error", "无法初始化证书指纹校验", 0, false);
        }
    }

    /**
     * 与远端完成 TLS 握手并返回服务器证书 SHA-256 指纹。
     * 仅用于首次信任前读取指纹，不发送任何 HTTP 数据或令牌；因此握手阶段不校验证书链。
     */
    static String probeFingerprint(String baseUrl, int timeoutMs) throws ApiException {
        String normalized = normalizeBaseUrl(baseUrl);
        if (!normalized.toLowerCase(Locale.ROOT).startsWith("https://")) {
            throw new ApiException("invalid_request", "只有 https:// 地址才能读取证书指纹", 0, false);
        }
        URL url;
        try {
            url = new URL(normalized);
        } catch (Exception e) {
            throw new ApiException("invalid_request", "远端 Agent URL 格式不正确", 0, false);
        }
        String host = url.getHost();
        int port = url.getPort() == -1 ? 443 : url.getPort();
        try {
            SSLContext probeContext = SSLContext.getInstance("TLS");
            probeContext.init(null, new TrustManager[]{new X509TrustManager() {
                @Override
                public void checkClientTrusted(X509Certificate[] chain, String authType) {
                }

                @Override
                public void checkServerTrusted(X509Certificate[] chain, String authType) {
                }

                @Override
                public X509Certificate[] getAcceptedIssuers() {
                    return new X509Certificate[0];
                }
            }}, new SecureRandom());
            try (SSLSocket socket = (SSLSocket) probeContext.getSocketFactory().createSocket()) {
                socket.connect(new InetSocketAddress(host, port), Math.max(1000, timeoutMs));
                socket.setSoTimeout(Math.max(1000, timeoutMs));
                socket.startHandshake();
                Certificate[] chain = socket.getSession().getPeerCertificates();
                if (chain == null || chain.length == 0 || !(chain[0] instanceof X509Certificate)) {
                    throw new ApiException("probe_failed", "远端未提供有效的 TLS 证书", 0, false);
                }
                byte[] digest = MessageDigest.getInstance("SHA-256").digest(chain[0].getEncoded());
                StringBuilder builder = new StringBuilder(95);
                for (int i = 0; i < digest.length; i++) {
                    if (i > 0) {
                        builder.append(':');
                    }
                    builder.append(String.format(Locale.ROOT, "%02X", digest[i] & 0xff));
                }
                return builder.toString();
            }
        } catch (ApiException e) {
            throw e;
        } catch (SocketTimeoutException e) {
            throw new ApiException("probe_failed", "读取远端证书指纹超时", 0, false);
        } catch (SSLException e) {
            throw new ApiException("probe_failed", "TLS 握手失败，无法读取证书指纹", 0, false);
        } catch (Exception e) {
            throw new ApiException("probe_failed", "读取远端证书指纹失败", 0, false);
        }
    }

    private static SSLContext buildSslContext(File caFile) throws ApiException {
        if (caFile == null || !caFile.isFile()) {
            throw new ApiException("tls_config_error", "CA 证书文件不存在，请重新选择", 0, false);
        }
        try {
            CertificateFactory factory = CertificateFactory.getInstance("X.509");
            Collection<? extends Certificate> certificates;
            try (InputStream input = new FileInputStream(caFile)) {
                certificates = factory.generateCertificates(input);
            }
            if (certificates.isEmpty()) {
                throw new ApiException("tls_config_error", "CA 证书文件不包含有效证书", 0, false);
            }
            KeyStore keyStore = KeyStore.getInstance(KeyStore.getDefaultType());
            keyStore.load(null, null);
            int index = 0;
            for (Certificate certificate : certificates) {
                keyStore.setCertificateEntry("ca-" + (index++), certificate);
            }
            TrustManagerFactory trustManagerFactory =
                    TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());
            trustManagerFactory.init(keyStore);
            SSLContext sslContext = SSLContext.getInstance("TLS");
            sslContext.init(null, trustManagerFactory.getTrustManagers(), new SecureRandom());
            return sslContext;
        } catch (ApiException e) {
            throw e;
        } catch (Exception e) {
            throw new ApiException("tls_config_error", "CA 证书无效或无法读取", 0, false);
        }
    }

    private static String newRequestId() {
        return UUID.randomUUID().toString();
    }

    private static JSONObject request(
            String baseUrl,
            String token,
            File caFile,
            String fingerprint,
            String command,
            JSONObject payload,
            String requestId) throws ApiException {
        String normalized = normalizeBaseUrl(baseUrl);
        if (token != null) {
            validateToken(token);
        }
        String pin = fingerprint == null ? "" : fingerprint.trim();
        if (!pin.isEmpty()) {
            pin = normalizeFingerprint(pin);
        }
        if (caFile != null && !pin.isEmpty()) {
            throw new ApiException("tls_config_error", "证书指纹与 CA 证书只能填写一种", 0, false);
        }
        if (!pin.isEmpty() && !normalized.toLowerCase(Locale.ROOT).startsWith("https://")) {
            throw new ApiException("tls_config_error", "http:// 连接不能使用证书指纹", 0, false);
        }
        if (requestId == null) {
            requestId = newRequestId();
        }
        if (!REQUEST_ID.matcher(requestId).matches()) {
            throw new ApiException("invalid_request", "request_id 格式无效", 0, false);
        }
        JSONObject envelope = new JSONObject();
        try {
            envelope.put("version", PROTOCOL_VERSION);
            envelope.put("request_id", requestId);
            envelope.put("command", command);
            envelope.put("payload", payload == null ? new JSONObject() : payload);
        } catch (JSONException e) {
            throw new ApiException("invalid_request", "无法构造请求 JSON", 0, false);
        }
        byte[] body = envelope.toString().getBytes(StandardCharsets.UTF_8);
        if (body.length > MAX_REQUEST_BYTES) {
            throw new ApiException("invalid_request", "请求体超过 64KB 大小限制，请缩短队列或参数", 0, false);
        }

        HttpURLConnection connection = null;
        try {
            URL url = new URL(normalized + "/v1/commands");
            connection = (HttpURLConnection) url.openConnection();
            connection.setRequestMethod("POST");
            connection.setInstanceFollowRedirects(false);
            connection.setConnectTimeout(10000);
            connection.setReadTimeout(15000);
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            connection.setRequestProperty("Accept", "application/json");
            if (token != null) {
                connection.setRequestProperty("Authorization", "Bearer " + token);
            }
            if (connection instanceof HttpsURLConnection) {
                HttpsURLConnection https = (HttpsURLConnection) connection;
                if (!pin.isEmpty()) {
                    SSLContext sslContext = buildPinSslContext(pin);
                    https.setSSLSocketFactory(sslContext.getSocketFactory());
                    // SSLSocketFactory 已强制只接受固定指纹的证书，证书本身即身份；
                    // 固定指纹模式不依赖证书 SAN 与访问地址（如穿透域名/IP）一致。
                    https.setHostnameVerifier((hostname, session) -> true);
                } else if (caFile != null) {
                    SSLContext sslContext = buildSslContext(caFile);
                    https.setSSLSocketFactory(sslContext.getSocketFactory());
                    https.setHostnameVerifier(HttpsURLConnection.getDefaultHostnameVerifier());
                } else {
                    https.setHostnameVerifier(HttpsURLConnection.getDefaultHostnameVerifier());
                }
            }
            try (OutputStream output = connection.getOutputStream()) {
                output.write(body);
                output.flush();
            }

            int status = connection.getResponseCode();
            InputStream input = (status >= 200 && status < 300)
                    ? connection.getInputStream()
                    : connection.getErrorStream();
            byte[] raw = input == null ? new byte[0] : readLimited(input, MAX_RESPONSE_BYTES);
            if (input != null) {
                try {
                    input.close();
                } catch (IOException ignored) {
                }
            }

            JSONObject response = null;
            if (raw.length > 0) {
                try {
                    response = new JSONObject(new String(raw, StandardCharsets.UTF_8));
                } catch (JSONException ignored) {
                    response = null;
                }
            }
            if (response == null) {
                if (status < 200 || status >= 300) {
                    throw new ApiException("http_" + status, "远端 Agent 返回 HTTP " + status, status, false);
                }
                throw new ApiException("protocol_error", "远端 Agent 响应不是合法的 JSON 对象", status, true);
            }
            Object okValue = response.opt("ok");
            if (!(okValue instanceof Boolean)) {
                if (status < 200 || status >= 300) {
                    throw new ApiException("http_" + status, "远端 Agent 返回 HTTP " + status, status, false);
                }
                throw new ApiException("protocol_error", "远端 Agent 响应缺少合法的 ok 字段", status, true);
            }
            boolean ok = (Boolean) okValue;
            if (status < 200 || status >= 300 || !ok) {
                String code = "http_" + status;
                String message = "远端 Agent 返回 HTTP " + status;
                JSONObject error = response.optJSONObject("error");
                if (error != null) {
                    String rawCode = error.optString("code", "");
                    String rawMessage = error.optString("message", "");
                    if (!rawCode.isEmpty()) {
                        code = rawCode;
                    }
                    if (!rawMessage.isEmpty()) {
                        message = rawMessage;
                    }
                }
                throw new ApiException(code, truncate(message), status, false);
            }
            if (response.optInt("version", -1) != PROTOCOL_VERSION) {
                throw new ApiException("protocol_error", "远端 Agent 协议版本不受支持", status, true);
            }
            if (!requestId.equals(response.optString("request_id", ""))) {
                throw new ApiException("protocol_error", "远端 Agent 响应的 request_id 不匹配", status, true);
            }
            Object resultValue = response.opt("result");
            if (!(resultValue instanceof JSONObject)) {
                throw new ApiException("protocol_error", "远端 Agent 响应缺少 result 对象", status, true);
            }
            return (JSONObject) resultValue;
        } catch (ApiException e) {
            throw e;
        } catch (SocketTimeoutException e) {
            throw new ApiException("network_error", "请求远端 Agent 超时", 0, true);
        } catch (SSLException e) {
            throw new ApiException("tls_error", "TLS 证书或主机名校验失败", 0, true);
        } catch (UnknownHostException e) {
            throw new ApiException("network_error", "无法解析远端 Agent 主机名", 0, true);
        } catch (ConnectException e) {
            throw new ApiException("network_error", "无法连接远端 Agent（连接被拒绝或不可达）", 0, true);
        } catch (IOException e) {
            throw new ApiException("network_error", "与远端 Agent 通信失败: " + safeMessage(e), 0, true);
        } finally {
            if (connection != null) {
                connection.disconnect();
            }
        }
    }

    private static String safeMessage(Throwable error) {
        String message = error.getMessage();
        return message == null || message.isEmpty() ? error.getClass().getSimpleName() : truncate(message);
    }

    private static byte[] readLimited(InputStream input, int maxBytes) throws IOException, ApiException {
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int total = 0;
        int read;
        while ((read = input.read(buffer)) != -1) {
            total += read;
            if (total > maxBytes) {
                throw new ApiException("protocol_error", "远端 Agent 响应过大", 0, true);
            }
            output.write(buffer, 0, read);
        }
        return output.toByteArray();
    }

    static JSONObject ping(String baseUrl, String token, File caFile, String fingerprint) throws ApiException {
        return request(baseUrl, token, caFile, fingerprint, "ping", new JSONObject(), null);
    }

    /**
     * 首次配对：不携带令牌，请求远端 Agent 用户在控制台确认同一配对码。
     * 成功后返回包含客户端令牌的 result，由调用方用 Keystore 加密保存。
     */
    static JSONObject pairRequest(
            String baseUrl, File caFile, String fingerprint, String deviceName, String pairCode)
            throws ApiException {
        String normalizedCode = pairCode == null ? "" : pairCode.trim().toUpperCase(Locale.ROOT);
        if (!normalizedCode.matches("^[A-Z0-9]{4}-[A-Z0-9]{4}$")) {
            throw new ApiException("invalid_request", "配对码格式应为 XXXX-XXXX", 0, false);
        }
        String normalizedName = deviceName == null ? "" : deviceName.trim();
        if (normalizedName.isEmpty()) {
            normalizedName = "Android";
        }
        if (normalizedName.length() > 64) {
            normalizedName = normalizedName.substring(0, 64);
        }
        JSONObject payload = new JSONObject();
        try {
            payload.put("device_name", normalizedName);
            payload.put("pair_code", normalizedCode);
        } catch (JSONException e) {
            throw new ApiException("invalid_request", "无法构造配对请求", 0, false);
        }
        JSONObject result = request(
                baseUrl, null, caFile, fingerprint, "pair_request", payload, null);
        String token = result.optString("token", "");
        String name = result.optString("device_name", "");
        try {
            validateToken(token);
        } catch (ApiException e) {
            throw new ApiException("protocol_error", "配对响应缺少有效令牌", 0, true);
        }
        if (name.isEmpty()) {
            throw new ApiException("protocol_error", "配对响应缺少设备名称", 0, true);
        }
        return result;
    }

    static JSONObject startJob(
            String baseUrl, String token, File caFile, String fingerprint,
            JSONObject payload, String requestId)
            throws ApiException {
        return request(baseUrl, token, caFile, fingerprint, "start_job", payload, requestId);
    }

    static JSONObject getStatus(
            String baseUrl, String token, File caFile, String fingerprint) throws ApiException {
        return request(baseUrl, token, caFile, fingerprint, "get_status", new JSONObject(), null);
    }

    static JSONObject stopJob(
            String baseUrl, String token, File caFile, String fingerprint) throws ApiException {
        return request(baseUrl, token, caFile, fingerprint, "stop_job", new JSONObject(), null);
    }

    static JSONObject getLogs(
            String baseUrl, String token, File caFile, String fingerprint,
            int tail, Integer sinceSeq) throws ApiException {
        JSONObject payload = new JSONObject();
        try {
            payload.put("tail", tail);
            if (sinceSeq != null) {
                payload.put("since_seq", sinceSeq.intValue());
            }
        } catch (JSONException e) {
            throw new ApiException("invalid_request", "无法构造日志请求", 0, false);
        }
        return request(baseUrl, token, caFile, fingerprint, "get_logs", payload, null);
    }
}
