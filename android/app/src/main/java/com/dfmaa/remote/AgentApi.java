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
import java.net.SocketTimeoutException;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.net.UnknownHostException;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.security.SecureRandom;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.util.Collection;
import java.util.Locale;
import java.util.UUID;
import java.util.regex.Pattern;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLException;
import javax.net.ssl.TrustManagerFactory;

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
            String command,
            JSONObject payload,
            String requestId) throws ApiException {
        String normalized = normalizeBaseUrl(baseUrl);
        validateToken(token);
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
            connection.setRequestProperty("Authorization", "Bearer " + token);
            if (connection instanceof HttpsURLConnection) {
                HttpsURLConnection https = (HttpsURLConnection) connection;
                if (caFile != null) {
                    SSLContext sslContext = buildSslContext(caFile);
                    https.setSSLSocketFactory(sslContext.getSocketFactory());
                }
                // 始终保持证书链与主机名校验开启，禁止绕过。
                https.setHostnameVerifier(HttpsURLConnection.getDefaultHostnameVerifier());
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

    static JSONObject ping(String baseUrl, String token, File caFile) throws ApiException {
        return request(baseUrl, token, caFile, "ping", new JSONObject(), null);
    }

    static JSONObject startJob(
            String baseUrl, String token, File caFile, JSONObject payload, String requestId)
            throws ApiException {
        return request(baseUrl, token, caFile, "start_job", payload, requestId);
    }

    static JSONObject getStatus(String baseUrl, String token, File caFile) throws ApiException {
        return request(baseUrl, token, caFile, "get_status", new JSONObject(), null);
    }

    static JSONObject stopJob(String baseUrl, String token, File caFile) throws ApiException {
        return request(baseUrl, token, caFile, "stop_job", new JSONObject(), null);
    }

    static JSONObject getLogs(
            String baseUrl, String token, File caFile, int tail, Integer sinceSeq) throws ApiException {
        JSONObject payload = new JSONObject();
        try {
            payload.put("tail", tail);
            if (sinceSeq != null) {
                payload.put("since_seq", sinceSeq.intValue());
            }
        } catch (JSONException e) {
            throw new ApiException("invalid_request", "无法构造日志请求", 0, false);
        }
        return request(baseUrl, token, caFile, "get_logs", payload, null);
    }
}
