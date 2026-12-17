package com.dfmaa.remote;

import android.content.Context;
import android.content.SharedPreferences;

/** 本机配置存储。队列文本与任务参数可编辑，令牌由 Keystore 加密后保存。 */
final class AppStore {

    private static final String PREFS = "dfmaa_remote_prefs";
    private static final String KEY_URL = "url";
    private static final String KEY_CA_NAME = "ca_name";
    private static final String KEY_FINGERPRINT = "fingerprint";
    private static final String KEY_TOKEN_ENC = "token_enc";
    private static final String KEY_TASK_KIND = "task_kind";
    private static final String KEY_PLAN = "plan_mode";
    private static final String KEY_ENV = "env";
    private static final String KEY_LEVEL = "level";
    private static final String KEY_TECH = "queue_tech";
    private static final String KEY_WORK = "queue_work";
    private static final String KEY_MEDICAL = "queue_medical";
    private static final String KEY_ARMOR = "queue_armor";
    private static final String KEY_AUTO_EXIT = "auto_exit";
    private static final String KEY_EXIT_MIN = "exit_min";
    private static final String KEY_WAKE_LEAD = "wake_lead";
    private static final String KEY_KEEPALIVE = "keepalive";
    private static final String KEY_STASH_RETRY = "stash_retry";
    private static final String KEY_WEBHOOK = "webhook";
    private static final String KEY_PENDING_ID = "pending_start_id";
    private static final String KEY_PENDING_PAYLOAD = "pending_start_payload";

    static final String DEFAULT_TECH = "3/7可调倍率狙击镜 | -1";
    static final String DEFAULT_WORK = "9x39mm BP | -1";
    static final String DEFAULT_MEDICAL = "战地医疗箱 | -1";
    static final String DEFAULT_ARMOR = "精英防弹背心 | -1";
    static final String CA_FILE_NAME = "user_ca.pem";

    private AppStore() {
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static String getUrl(Context context) {
        return prefs(context).getString(KEY_URL, "");
    }

    static String getCaName(Context context) {
        return prefs(context).getString(KEY_CA_NAME, "");
    }

    static String getFingerprint(Context context) {
        return prefs(context).getString(KEY_FINGERPRINT, "");
    }

    static String getToken(Context context) {
        String encrypted = prefs(context).getString(KEY_TOKEN_ENC, "");
        if (encrypted.isEmpty()) {
            return "";
        }
        try {
            return TokenCrypto.decrypt(context, encrypted);
        } catch (Exception e) {
            return "";
        }
    }

    static void saveConnection(
            Context context, String url, String caName, String fingerprint, String tokenOrNull) {
        SharedPreferences.Editor editor = prefs(context).edit();
        editor.putString(KEY_URL, url);
        editor.putString(KEY_CA_NAME, caName);
        editor.putString(KEY_FINGERPRINT, fingerprint);
        if (tokenOrNull != null) {
            try {
                editor.putString(KEY_TOKEN_ENC, TokenCrypto.encrypt(context, tokenOrNull));
            } catch (Exception e) {
                throw new IllegalStateException("无法通过 Android Keystore 保存令牌", e);
            }
        }
        editor.apply();
    }

    static String getTaskKind(Context context) {
        return prefs(context).getString(KEY_TASK_KIND, "loop");
    }

    static String getPlan(Context context) {
        return prefs(context).getString(KEY_PLAN, "profit");
    }

    static String getEnv(Context context) {
        return prefs(context).getString(KEY_ENV, "prod");
    }

    static String getLevel(Context context) {
        return prefs(context).getString(KEY_LEVEL, "all");
    }

    static String getQueueText(Context context, String key) {
        String defaultValue;
        if ("tech".equals(key)) {
            defaultValue = DEFAULT_TECH;
        } else if ("work".equals(key)) {
            defaultValue = DEFAULT_WORK;
        } else if ("medical".equals(key)) {
            defaultValue = DEFAULT_MEDICAL;
        } else {
            defaultValue = DEFAULT_ARMOR;
        }
        return prefs(context).getString("queue_" + key, defaultValue);
    }

    static boolean getAutoExit(Context context) {
        return prefs(context).getBoolean(KEY_AUTO_EXIT, true);
    }

    static int getInt(Context context, String key, int defaultValue) {
        return prefs(context).getInt(key, defaultValue);
    }

    static int getExitMin(Context context) {
        return getInt(context, KEY_EXIT_MIN, 600);
    }

    static int getWakeLead(Context context) {
        return getInt(context, KEY_WAKE_LEAD, 150);
    }

    static int getKeepalive(Context context) {
        return getInt(context, KEY_KEEPALIVE, 180);
    }

    static int getStashRetry(Context context) {
        return getInt(context, KEY_STASH_RETRY, 1800);
    }

    static String getWebhook(Context context) {
        return prefs(context).getString(KEY_WEBHOOK, "");
    }

    static void saveTask(
            Context context,
            String taskKind,
            String plan,
            String env,
            String level,
            String tech,
            String work,
            String medical,
            String armor,
            boolean autoExit,
            int exitMin,
            int wakeLead,
            int keepalive,
            int stashRetry,
            String webhook) {
        prefs(context).edit()
                .putString(KEY_TASK_KIND, taskKind)
                .putString(KEY_PLAN, plan)
                .putString(KEY_ENV, env)
                .putString(KEY_LEVEL, level)
                .putString(KEY_TECH, tech)
                .putString(KEY_WORK, work)
                .putString(KEY_MEDICAL, medical)
                .putString(KEY_ARMOR, armor)
                .putBoolean(KEY_AUTO_EXIT, autoExit)
                .putInt(KEY_EXIT_MIN, exitMin)
                .putInt(KEY_WAKE_LEAD, wakeLead)
                .putInt(KEY_KEEPALIVE, keepalive)
                .putInt(KEY_STASH_RETRY, stashRetry)
                .putString(KEY_WEBHOOK, webhook)
                .apply();
    }

    /**
     * 保存尚未确认结果的启动请求。重试必须复用 request_id 与 payload，
     * 这样即使第一次请求其实已在远端生效，也不会重复启动第二个任务。
     */
    static void savePendingStart(Context context, String requestId, String payloadJson) {
        prefs(context).edit()
                .putString(KEY_PENDING_ID, requestId)
                .putString(KEY_PENDING_PAYLOAD, payloadJson)
                .commit();
    }

    static String getPendingStartId(Context context) {
        String id = prefs(context).getString(KEY_PENDING_ID, "");
        String payload = prefs(context).getString(KEY_PENDING_PAYLOAD, "");
        return id.isEmpty() || payload.isEmpty() ? null : id;
    }

    static String getPendingStartPayload(Context context) {
        String id = prefs(context).getString(KEY_PENDING_ID, "");
        String payload = prefs(context).getString(KEY_PENDING_PAYLOAD, "");
        return id.isEmpty() || payload.isEmpty() ? null : payload;
    }

    static void clearPendingStart(Context context) {
        prefs(context).edit()
                .remove(KEY_PENDING_ID)
                .remove(KEY_PENDING_PAYLOAD)
                .commit();
    }
}
