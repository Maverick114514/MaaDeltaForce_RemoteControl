package com.dfmaa.remote;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.Editable;
import android.text.InputType;
import android.text.TextWatcher;
import android.view.View;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.RadioGroup;
import android.widget.ScrollView;
import android.widget.Spinner;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URI;
import java.net.URISyntaxException;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Base64;
import java.util.Date;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** DFMAA Android 远端控制端：配置连接、启动/停止远端任务并读取执行日志与状态。 */
public class MainActivity extends Activity {

    private static final int TAB_CONTROL = 0;
    private static final int TAB_CONNECTION = 1;
    private static final int TAB_TASK = 2;
    private static final int TAB_LOGS = 3;
    private static final int REQUEST_CA = 41;
    private static final int MAX_CA_BYTES = 256 * 1024;
    private static final String[] LEVEL_VALUES = {"all", "1", "2", "3"};
    private static final String[] LEVEL_LABELS = {"全部 (all)", "收益档位 1", "收益档位 2", "收益档位 3"};
    private static final String[] TASK_KINDS = {"loop", "once", "dry", "enter"};
    private static final String[] TASK_LABELS = {"无人值守循环", "单次制造", "仅识别状态 (Dry-Run)", "自动进入特勤处"};

    private final ExecutorService io = Executors.newFixedThreadPool(3);
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private volatile boolean destroyed = false;

    // Header / tabs / panels
    private TextView topStatus;
    private Button tabControl, tabConnection, tabTask, tabLogs;
    private View panelControl, panelConnection, panelTask, panelLogs;
    private int currentTab = TAB_CONTROL;

    // Control
    private TextView tvTaskSummary, tvTaskParams, tvRemoteState, tvRemoteJob, tvRemoteDetail, tvReceipt, tvPending;
    private Button btnStart, btnStop, btnRefresh, btnRetryStart, btnAbandonStart, btnOpenLogs;
    private View pendingBox;

    // Connection
    private EditText editUrl, editCa, editFingerprint, editToken;
    private Button btnPickCa, btnFetchFingerprint, btnGenerateToken, btnToggleToken, btnSaveConnection, btnTestConnection;
    private TextView tvTokenState, tvConnResult;

    // Task
    private RadioGroup taskGroup, planGroup, envGroup;
    private Spinner spinnerLevel;
    private EditText editTech, editWork, editMedical, editArmor, editExitMin, editWakeLead, editKeepalive, editStashRetry, editWebhook;
    private Switch swAutoExit;
    private Button btnSaveTask;
    private TextView tvTaskState;

    // Logs
    private Spinner spinnerLogJob;
    private Button btnLogsRefresh, btnLogsOlder, btnLogsClear;
    private Switch swLogsAuto;
    private TextView tvLogsMeta, tvLogs;
    private ScrollView logsScroll;

    // Runtime state
    private boolean tokenVisible = false;
    private boolean connected = false;
    private boolean busyKnown = false;
    private boolean statusPolling = false;
    private boolean statusInFlight = false;
    private boolean startInFlight = false;
    private boolean stopInFlight = false;
    private boolean testInFlight = false;
    private boolean logsInFlight = false;
    private String currentRunState = "idle";
    private String currentJobId = null;
    private JSONObject currentJob = null;
    private String lastAnnouncedTerminal = null;
    private String lastStatusFailure = null;
    private String lastLogSpinnerText = "";
    private String pendingId = null;
    private String pendingPayload = null;
    private String pendingReason = "";

    // Receipts (startup/refresh/stop/terminal summaries only; logs are in the Logs tab)
    private final List<String> receiptLines = new ArrayList<>();
    private static final int MAX_RECEIPTS = 8;

    // Logs buffers
    private final LinkedHashMap<Integer, String> logLines = new LinkedHashMap<>();
    private String logJobId = null;
    private Integer logNextSeq = null;

    private interface Call<T> {
        T run() throws Exception;
    }

    private interface Done<T> {
        void ok(T value);

        void fail(AgentApi.ApiException error);
    }

    private static final class ConnectionConfig {
        final String url;
        final String token;
        final File caFile;
        final String fingerprint;

        ConnectionConfig(String url, String token, File caFile, String fingerprint) {
            this.url = url;
            this.token = token;
            this.caFile = caFile;
            this.fingerprint = fingerprint;
        }
    }

    private static final class TaskInput {
        String kind, plan, env, level, tech, work, medical, armor, webhook;
        boolean autoExit;
        int exitMin, wakeLead, keepalive, stashRetry;
        JSONObject taskConfig;
    }

    private final Runnable statusPollRunnable = new Runnable() {
        @Override
        public void run() {
            if (!destroyed && statusPolling) {
                refreshStatus(false);
            }
        }
    };

    private final Runnable logPollRunnable = new Runnable() {
        @Override
        public void run() {
            if (destroyed) {
                return;
            }
            if (currentTab == TAB_LOGS && swLogsAuto.isChecked() && connected) {
                boolean forceFull = logNextSeq == null || logJobId == null
                        || (currentJobId != null && !currentJobId.equals(logJobId));
                loadLogs(forceFull, forceFull ? 500 : 200, false);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        bindViews();

        String savedCa = AppStore.getCaName(this);
        editUrl.setText(AppStore.getUrl(this));
        if (!savedCa.isEmpty() && new File(getFilesDir(), savedCa).isFile()) {
            editCa.setText(savedCa);
        }
        editFingerprint.setText(AppStore.getFingerprint(this));
        pendingId = AppStore.getPendingStartId(this);
        pendingPayload = AppStore.getPendingStartPayload(this);
        if (pendingId == null || pendingPayload == null) {
            pendingId = null;
            pendingPayload = null;
        }

        setupConnectionViews();
        setupTaskViews();
        setupControlViews();
        setupLogViews();
        setupTabs();

        updateTokenState();
        updateReceipts();
        updatePendingUi();
        updateButtons();
        updateIdleTopStatus();
        showTab(TAB_CONTROL);
        setConnResult("请先保存连接配置，再点击「建立连接」同步远端状态；连接本身不会启动任务。", R.color.muted);
    }

    private void bindViews() {
        topStatus = findViewById(R.id.top_status);
        tabControl = findViewById(R.id.tab_control);
        tabConnection = findViewById(R.id.tab_connection);
        tabTask = findViewById(R.id.tab_task);
        tabLogs = findViewById(R.id.tab_logs);
        panelControl = findViewById(R.id.panel_control);
        panelConnection = findViewById(R.id.panel_connection);
        panelTask = findViewById(R.id.panel_task);
        panelLogs = findViewById(R.id.panel_logs);

        tvTaskSummary = findViewById(R.id.tv_task_summary);
        tvTaskParams = findViewById(R.id.tv_task_params);
        tvRemoteState = findViewById(R.id.tv_remote_state);
        tvRemoteJob = findViewById(R.id.tv_remote_job);
        tvRemoteDetail = findViewById(R.id.tv_remote_detail);
        tvReceipt = findViewById(R.id.tv_receipt);
        tvPending = findViewById(R.id.tv_pending);
        btnStart = findViewById(R.id.btn_start);
        btnStop = findViewById(R.id.btn_stop);
        btnRefresh = findViewById(R.id.btn_refresh);
        btnRetryStart = findViewById(R.id.btn_retry_start);
        btnAbandonStart = findViewById(R.id.btn_abandon_start);
        btnOpenLogs = findViewById(R.id.btn_open_logs);
        pendingBox = findViewById(R.id.pending_box);

        editUrl = findViewById(R.id.edit_url);
        editCa = findViewById(R.id.edit_ca);
        editFingerprint = findViewById(R.id.edit_fingerprint);
        editToken = findViewById(R.id.edit_token);
        btnPickCa = findViewById(R.id.btn_pick_ca);
        btnFetchFingerprint = findViewById(R.id.btn_fetch_fingerprint);
        btnGenerateToken = findViewById(R.id.btn_generate_token);
        btnToggleToken = findViewById(R.id.btn_toggle_token);
        btnSaveConnection = findViewById(R.id.btn_save_connection);
        btnTestConnection = findViewById(R.id.btn_test_connection);
        tvTokenState = findViewById(R.id.tv_token_state);
        tvConnResult = findViewById(R.id.tv_conn_result);

        taskGroup = findViewById(R.id.task_group);
        planGroup = findViewById(R.id.plan_group);
        envGroup = findViewById(R.id.env_group);
        spinnerLevel = findViewById(R.id.spinner_level);
        editTech = findViewById(R.id.edit_tech);
        editWork = findViewById(R.id.edit_work);
        editMedical = findViewById(R.id.edit_medical);
        editArmor = findViewById(R.id.edit_armor);
        swAutoExit = findViewById(R.id.sw_auto_exit);
        editExitMin = findViewById(R.id.edit_exit_min);
        editWakeLead = findViewById(R.id.edit_wake_lead);
        editKeepalive = findViewById(R.id.edit_keepalive);
        editStashRetry = findViewById(R.id.edit_stash_retry);
        editWebhook = findViewById(R.id.edit_webhook);
        btnSaveTask = findViewById(R.id.btn_save_task);
        tvTaskState = findViewById(R.id.tv_task_state);

        spinnerLogJob = findViewById(R.id.spinner_log_job);
        btnLogsRefresh = findViewById(R.id.btn_logs_refresh);
        btnLogsOlder = findViewById(R.id.btn_logs_older);
        btnLogsClear = findViewById(R.id.btn_logs_clear);
        swLogsAuto = findViewById(R.id.sw_logs_auto);
        tvLogsMeta = findViewById(R.id.tv_logs_meta);
        tvLogs = findViewById(R.id.tv_logs);
        logsScroll = findViewById(R.id.logs_scroll);
    }

    // ------------------------------------------------------------------ tabs
    private void setupTabs() {
        tabControl.setOnClickListener(v -> showTab(TAB_CONTROL));
        tabConnection.setOnClickListener(v -> showTab(TAB_CONNECTION));
        tabTask.setOnClickListener(v -> showTab(TAB_TASK));
        tabLogs.setOnClickListener(v -> showTab(TAB_LOGS));
    }

    private void showTab(int tab) {
        currentTab = tab;
        panelControl.setVisibility(tab == TAB_CONTROL ? View.VISIBLE : View.GONE);
        panelConnection.setVisibility(tab == TAB_CONNECTION ? View.VISIBLE : View.GONE);
        panelTask.setVisibility(tab == TAB_TASK ? View.VISIBLE : View.GONE);
        panelLogs.setVisibility(tab == TAB_LOGS ? View.VISIBLE : View.GONE);

        Button[] tabs = {tabControl, tabConnection, tabTask, tabLogs};
        for (int i = 0; i < tabs.length; i++) {
            boolean selected = i == tab;
            tabs[i].setBackgroundResource(selected ? R.drawable.bg_tab_selected : android.R.color.transparent);
            tabs[i].setTextColor(getColor(selected ? R.color.accent : R.color.muted));
        }
        mainHandler.removeCallbacks(logPollRunnable);
        if (tab == TAB_LOGS) {
            scheduleLogPoll(0);
        }
    }

    // ------------------------------------------------------------- connection
    private void setupConnectionViews() {
        btnPickCa.setOnClickListener(v -> pickCaFile());
        btnFetchFingerprint.setOnClickListener(v -> fetchFingerprint());
        btnGenerateToken.setOnClickListener(v -> generateToken());
        btnToggleToken.setOnClickListener(v -> {
            tokenVisible = !tokenVisible;
            applyTokenTransformation();
        });
        btnSaveConnection.setOnClickListener(v -> {
            ConnectionConfig cfg = collectConnection(true);
            if (cfg != null) {
                invalidateConnection("连接配置已保存。请点击「建立连接」同步远端状态。");
            }
        });
        btnTestConnection.setOnClickListener(v -> testConnection());

        TextWatcher connectionWatcher = new TextWatcher() {
            @Override
            public void beforeTextChanged(CharSequence s, int start, int count, int after) {
            }

            @Override
            public void onTextChanged(CharSequence s, int start, int before, int count) {
            }

            @Override
            public void afterTextChanged(Editable s) {
                if (connected || busyKnown || statusPolling || currentJob != null) {
                    invalidateConnection("连接配置已修改，请重新点击「建立连接」。");
                }
            }
        };
        editUrl.addTextChangedListener(connectionWatcher);
        editCa.addTextChangedListener(connectionWatcher);
        editFingerprint.addTextChangedListener(connectionWatcher);
        editToken.addTextChangedListener(connectionWatcher);
    }

    private void invalidateConnection(String message) {
        boolean hadState = connected || busyKnown || statusPolling || currentJob != null;
        statusPolling = false;
        mainHandler.removeCallbacks(statusPollRunnable);
        mainHandler.removeCallbacks(logPollRunnable);
        connected = false;
        busyKnown = false;
        currentRunState = "idle";
        currentJob = null;
        currentJobId = null;
        lastStatusFailure = null;
        if (!message.isEmpty()) {
            setConnResult(message, R.color.muted);
        }
        if (hadState || !message.isEmpty()) {
            updateRemoteStateCard();
            updateLogSpinner();
        }
        updateButtons();
        updateIdleTopStatus();
    }

    private void applyTokenTransformation() {
        int variation = tokenVisible
                ? InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                : InputType.TYPE_TEXT_VARIATION_PASSWORD;
        editToken.setInputType(InputType.TYPE_CLASS_TEXT | variation);
        editToken.setSelection(editToken.getText().length());
        btnToggleToken.setText(tokenVisible ? "隐藏令牌" : "显示令牌");
    }

    private void updateTokenState() {
        String stored = AppStore.getToken(this);
        if (stored.isEmpty()) {
            tvTokenState.setText("尚未保存令牌。请填写与远端 Agent 的 remote_agent_token 相同的令牌。");
            editToken.setHint("远端 Agent 令牌（至少 24 位）");
        } else {
            tvTokenState.setText("已保存令牌（" + stored.length() + " 个字符）。输入新令牌可替换；随机生成后需保存连接才会覆盖。");
            editToken.setHint("已保存令牌；输入新令牌可替换");
        }
    }

    private void generateToken() {
        byte[] random = new byte[32];
        new SecureRandom().nextBytes(random);
        String token = Base64.getUrlEncoder().withoutPadding().encodeToString(random);
        editToken.setText(token);
        tokenVisible = true;
        applyTokenTransformation();
        showToast("已生成令牌。请保存连接，并在远端 user_config.yaml 中设置同一个 remote_agent_token。");
    }

    private ConnectionConfig collectConnection(boolean saveAndClearToken) {
        String url;
        try {
            url = AgentApi.normalizeBaseUrl(editUrl.getText().toString());
        } catch (AgentApi.ApiException e) {
            setConnResult("连接配置错误：" + e.display(), R.color.red);
            return null;
        }
        String typedToken = editToken.getText().toString();
        String token = typedToken.isEmpty() ? AppStore.getToken(this) : typedToken;
        try {
            AgentApi.validateToken(token);
        } catch (AgentApi.ApiException e) {
            setConnResult("令牌错误：" + e.display(), R.color.red);
            return null;
        }
        String fpRaw = editFingerprint.getText().toString().trim();
        String fingerprint = "";
        if (!fpRaw.isEmpty()) {
            try {
                fingerprint = AgentApi.normalizeFingerprint(fpRaw);
            } catch (AgentApi.ApiException e) {
                setConnResult("证书指纹错误：" + e.display(), R.color.red);
                return null;
            }
        }
        String caName = editCa.getText().toString().trim();
        File caFile = null;
        if (!fingerprint.isEmpty() && !caName.isEmpty()) {
            setConnResult("证书指纹与 CA 证书只能填写一种；推荐使用证书指纹。", R.color.red);
            return null;
        }
        if (!fingerprint.isEmpty() && url.toLowerCase(Locale.ROOT).startsWith("http://")) {
            setConnResult("http:// 连接不能使用证书指纹；只有 https:// 地址才能固定证书。", R.color.red);
            return null;
        }
        if (!caName.isEmpty()) {
            if (!AppStore.CA_FILE_NAME.equals(caName)) {
                setConnResult("CA 证书只能通过「选择」导入 PEM 文件；清空此栏可改用系统证书。", R.color.red);
                return null;
            }
            caFile = new File(getFilesDir(), caName);
            if (!caFile.isFile()) {
                setConnResult("CA 证书文件不存在，请重新选择或清空此栏。", R.color.red);
                return null;
            }
        }
        if (saveAndClearToken) {
            try {
                AppStore.saveConnection(
                        this, url, caName, fingerprint, typedToken.isEmpty() ? null : typedToken);
            } catch (Exception e) {
                setConnResult("保存连接失败：无法通过 Android Keystore 保护令牌。", R.color.red);
                return null;
            }
            editUrl.setText(url);
            editFingerprint.setText(fingerprint);
            editCa.setText(caName);
            editToken.setText("");
            updateTokenState();
            connected = false;
            updateIdleTopStatus();
        }
        return new ConnectionConfig(url, token, caFile, fingerprint);
    }

    private ConnectionConfig savedConnectionConfig() throws AgentApi.ApiException {
        String url = AgentApi.normalizeBaseUrl(AppStore.getUrl(this));
        String token = AppStore.getToken(this);
        AgentApi.validateToken(token);
        String fpRaw = AppStore.getFingerprint(this).trim();
        String fingerprint = "";
        if (!fpRaw.isEmpty()) {
            fingerprint = AgentApi.normalizeFingerprint(fpRaw);
        }
        String caName = AppStore.getCaName(this);
        File caFile = null;
        if (!fingerprint.isEmpty() && !caName.isEmpty()) {
            throw new AgentApi.ApiException(
                    "tls_config_error", "已保存的证书指纹与 CA 证书只能保留一种，请重新保存连接", 0, false);
        }
        if (!fingerprint.isEmpty() && url.toLowerCase(Locale.ROOT).startsWith("http://")) {
            throw new AgentApi.ApiException("tls_config_error", "http:// 连接不能使用证书指纹", 0, false);
        }
        if (!caName.isEmpty()) {
            if (!AppStore.CA_FILE_NAME.equals(caName)) {
                throw new AgentApi.ApiException("tls_config_error", "已保存的 CA 证书配置无效，请重新选择", 0, false);
            }
            caFile = new File(getFilesDir(), caName);
            if (!caFile.isFile()) {
                throw new AgentApi.ApiException("tls_config_error", "已保存的 CA 证书文件不存在，请重新选择", 0, false);
            }
        }
        return new ConnectionConfig(url, token, caFile, fingerprint);
    }

    private boolean isConfigured() {
        return !AppStore.getUrl(this).isEmpty() && !AppStore.getToken(this).isEmpty();
    }

    private void testConnection() {
        if (testInFlight) {
            return;
        }
        ConnectionConfig cfg = collectConnection(true);
        if (cfg == null) {
            return;
        }
        invalidateConnection("");
        testInFlight = true;
        updateButtons();
        setTopStatus("连接中…", R.color.amber);
        setConnResult("正在建立连接并同步远端状态（不会启动任务）…", R.color.muted);
        runIo(() -> AgentApi.ping(cfg.url, cfg.token, cfg.caFile, cfg.fingerprint), new Done<JSONObject>() {
            @Override
            public void ok(JSONObject pingResult) {
                final String device = pingResult.optString("device_name", "未知设备");
                runIo(() -> AgentApi.getStatus(cfg.url, cfg.token, cfg.caFile, cfg.fingerprint),
                        new Done<JSONObject>() {
                            @Override
                            public void ok(JSONObject statusResult) {
                                testInFlight = false;
                                connected = true;
                                applyStatus(statusResult);
                                String state = currentRunState;
                                boolean started = currentJob != null && currentJob.optBoolean("started", false);
                                String stateText = stateLabel(state, started);
                                if (busyKnown) {
                                    setTopStatus("已连接 · 运行中", R.color.amber);
                                    setConnResult("已连接：设备 " + device + " · 远端状态：" + stateText
                                            + "。已同步当前任务并禁用启动，避免重复下发；可查看日志或停止任务。",
                                            R.color.green);
                                    appendReceipt("已建立连接并同步远端状态：任务运行中（已禁用启动，避免重复下发）。");
                                } else {
                                    setTopStatus("已连接", R.color.green);
                                    setConnResult("已连接：设备 " + device + " · 远端状态：" + stateText
                                            + "。远端空闲，可以启动任务。", R.color.green);
                                    appendReceipt("已建立连接并同步远端状态：远端空闲，可以启动任务。");
                                }
                                updateButtons();
                            }

                            @Override
                            public void fail(AgentApi.ApiException error) {
                                finishConnectFailure(error);
                            }
                        });
            }

            @Override
            public void fail(AgentApi.ApiException error) {
                finishConnectFailure(error);
            }
        });
    }

    private void finishConnectFailure(AgentApi.ApiException error) {
        testInFlight = false;
        connected = false;
        busyKnown = false;
        statusPolling = false;
        currentRunState = "idle";
        currentJob = null;
        currentJobId = null;
        mainHandler.removeCallbacks(statusPollRunnable);
        mainHandler.removeCallbacks(logPollRunnable);
        applyTopError(error);
        if (!"network_error".equals(error.code) && !"tls_error".equals(error.code)
                && !"tls_config_error".equals(error.code) && !"unauthorized".equals(error.code)) {
            setTopStatus("连接失败", R.color.red);
        }
        setConnResult("建立连接失败：" + error.display(), R.color.red);
        appendReceipt("建立连接失败：" + error.display());
        updateRemoteStateCard();
        updateLogSpinner();
        updateButtons();
    }

    private void fetchFingerprint() {
        String url;
        try {
            url = AgentApi.normalizeBaseUrl(editUrl.getText().toString());
        } catch (AgentApi.ApiException e) {
            setConnResult("连接配置错误：" + e.display(), R.color.red);
            return;
        }
        if (!url.toLowerCase(Locale.ROOT).startsWith("https://")) {
            setConnResult("只有 https:// 地址才能读取证书指纹；回环 http 连接不需要证书指纹。", R.color.red);
            return;
        }
        btnFetchFingerprint.setEnabled(false);
        setConnResult("正在读取远端证书指纹（不会发送令牌）…", R.color.muted);
        runIo(() -> AgentApi.probeFingerprint(url, 10000), new Done<String>() {
            @Override
            public void ok(String rawFingerprint) {
                String fingerprint;
                try {
                    fingerprint = AgentApi.normalizeFingerprint(rawFingerprint);
                } catch (AgentApi.ApiException e) {
                    btnFetchFingerprint.setEnabled(true);
                    setConnResult("读取证书指纹失败：" + e.display(), R.color.red);
                    return;
                }
                showFingerprintConfirm(url, fingerprint);
            }

            @Override
            public void fail(AgentApi.ApiException error) {
                btnFetchFingerprint.setEnabled(true);
                setConnResult("读取证书指纹失败：" + error.display(), R.color.red);
            }
        });
    }

    private void showFingerprintConfirm(String url, String fingerprint) {
        new AlertDialog.Builder(this)
                .setTitle("确认远端证书指纹")
                .setMessage("请与远端 Agent 启动终端打印的「TLS 证书指纹（SHA-256）」逐段核对：\n\n"
                        + fingerprint + "\n\n目标：" + url
                        + "\n\n只有完全一致时才点击「信任并填入」。")
                .setPositiveButton("信任并填入", (dialog, which) -> {
                    btnFetchFingerprint.setEnabled(true);
                    editFingerprint.setText(fingerprint);
                    boolean clearedCa = !editCa.getText().toString().trim().isEmpty();
                    if (clearedCa) {
                        editCa.setText("");
                    }
                    setConnResult("已填入证书指纹" + (clearedCa ? "并清空 CA 栏（二选一）" : "")
                            + "；请点击「保存连接」后生效。", R.color.green);
                })
                .setNegativeButton("取消", (dialog, which) -> {
                    btnFetchFingerprint.setEnabled(true);
                    setConnResult("已取消信任该证书指纹，未修改当前设置。", R.color.muted);
                })
                .setOnCancelListener(dialog -> {
                    btnFetchFingerprint.setEnabled(true);
                    setConnResult("已取消信任该证书指纹，未修改当前设置。", R.color.muted);
                })
                .show();
    }

    private void pickCaFile() {
        Intent intent = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.setType("*/*");
        intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{
                "application/x-pem-file", "application/x-x509-ca-cert", "text/plain", "application/octet-stream"
        });
        startActivityForResult(intent, REQUEST_CA);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQUEST_CA || resultCode != RESULT_OK || data == null || data.getData() == null) {
            return;
        }
        final Uri uri = data.getData();
        setConnResult("正在导入 CA 证书…", R.color.muted);
        runIo(() -> {
            byte[] bytes = readUriLimited(uri, MAX_CA_BYTES);
            File target = new File(getFilesDir(), AppStore.CA_FILE_NAME);
            File temp = new File(getFilesDir(), AppStore.CA_FILE_NAME + ".tmp");
            try (FileOutputStream out = new FileOutputStream(temp)) {
                out.write(bytes);
            }
            AgentApi.validateCaFile(temp);
            if (target.exists() && !target.delete()) {
                throw new AgentApi.ApiException("tls_config_error", "无法替换已有 CA 证书", 0, false);
            }
            if (!temp.renameTo(target)) {
                temp.delete();
                throw new AgentApi.ApiException("tls_config_error", "无法保存 CA 证书", 0, false);
            }
            return AppStore.CA_FILE_NAME;
        }, new Done<String>() {
            @Override
            public void ok(String caName) {
                editCa.setText(caName);
                editFingerprint.setText("");
                setConnResult("已导入 CA 证书并清空证书指纹（二选一），保存连接后生效。", R.color.green);
            }

            @Override
            public void fail(AgentApi.ApiException error) {
                setConnResult("导入 CA 证书失败：" + error.display(), R.color.red);
            }
        });
    }

    private byte[] readUriLimited(Uri uri, int maxBytes) throws IOException {
        InputStream input = getContentResolver().openInputStream(uri);
        if (input == null) {
            throw new IOException("无法打开所选文件");
        }
        try (InputStream in = input) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int total = 0;
            int read;
            while ((read = in.read(buffer)) != -1) {
                total += read;
                if (total > maxBytes) {
                    throw new IOException("CA 证书文件过大（上限 256KB）");
                }
                out.write(buffer, 0, read);
            }
            return out.toByteArray();
        }
    }

    // ------------------------------------------------------------------- task
    private void setupTaskViews() {
        ArrayAdapter<String> levelAdapter = new ArrayAdapter<>(
                this, android.R.layout.simple_spinner_item, LEVEL_LABELS);
        levelAdapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinnerLevel.setAdapter(levelAdapter);

        String kind = AppStore.getTaskKind(this);
        int kindIndex = indexOf(TASK_KINDS, kind);
        int[] kindRadioIds = {R.id.rb_task_loop, R.id.rb_task_once, R.id.rb_task_dry, R.id.rb_task_enter};
        taskGroup.check(kindRadioIds[Math.max(0, kindIndex)]);
        planGroup.check("queue".equals(AppStore.getPlan(this)) ? R.id.rb_plan_queue : R.id.rb_plan_profit);
        envGroup.check("dev".equals(AppStore.getEnv(this)) ? R.id.rb_env_dev : R.id.rb_env_prod);
        spinnerLevel.setSelection(Math.max(0, indexOf(LEVEL_VALUES, AppStore.getLevel(this))));

        editTech.setText(AppStore.getQueueText(this, "tech"));
        editWork.setText(AppStore.getQueueText(this, "work"));
        editMedical.setText(AppStore.getQueueText(this, "medical"));
        editArmor.setText(AppStore.getQueueText(this, "armor"));
        swAutoExit.setChecked(AppStore.getAutoExit(this));
        editExitMin.setText(String.valueOf(AppStore.getExitMin(this)));
        editWakeLead.setText(String.valueOf(AppStore.getWakeLead(this)));
        editKeepalive.setText(String.valueOf(AppStore.getKeepalive(this)));
        editStashRetry.setText(String.valueOf(AppStore.getStashRetry(this)));
        editWebhook.setText(AppStore.getWebhook(this));

        RadioGroup.OnCheckedChangeListener summaryListener =
                (group, checkedId) -> updateTaskSummary();
        taskGroup.setOnCheckedChangeListener(summaryListener);
        planGroup.setOnCheckedChangeListener(summaryListener);
        envGroup.setOnCheckedChangeListener(summaryListener);
        spinnerLevel.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override
            public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                updateTaskSummary();
            }

            @Override
            public void onNothingSelected(AdapterView<?> parent) {
            }
        });
        swAutoExit.setOnCheckedChangeListener((buttonView, isChecked) -> updateTaskSummary());
        btnSaveTask.setOnClickListener(v -> {
            try {
                TaskInput input = collectTaskInput();
                saveTaskInput(input);
                setTaskState("任务配置已保存（本机）。启动远端任务时会再次校验并随指令包发送。", R.color.green);
                updateTaskSummary();
                showToast("任务配置已保存");
            } catch (IllegalArgumentException e) {
                setTaskState(e.getMessage(), R.color.red);
            }
        });
        updateTaskSummary();
    }

    private int selectedTaskIndex() {
        int checked = taskGroup.getCheckedRadioButtonId();
        if (checked == R.id.rb_task_once) {
            return 1;
        }
        if (checked == R.id.rb_task_dry) {
            return 2;
        }
        if (checked == R.id.rb_task_enter) {
            return 3;
        }
        return 0;
    }

    private String selectedPlan() {
        return planGroup.getCheckedRadioButtonId() == R.id.rb_plan_queue ? "queue" : "profit";
    }

    private String selectedEnv() {
        return envGroup.getCheckedRadioButtonId() == R.id.rb_env_dev ? "dev" : "prod";
    }

    private String selectedLevel() {
        int position = spinnerLevel.getSelectedItemPosition();
        return position >= 0 && position < LEVEL_VALUES.length ? LEVEL_VALUES[position] : "all";
    }

    private void updateTaskSummary() {
        int index = selectedTaskIndex();
        String kindLabel = TASK_LABELS[index];
        boolean enter = index == 3;
        String planLabel = "profit".equals(selectedPlan()) ? "规划模式" : "队列模式";
        String envLabel = "dev".equals(selectedEnv()) ? "测试 (dev)" : "正式 (prod)";
        String levelLabel = selectedLevel().equals("all") ? "全部档位" : "档位 " + selectedLevel();
        tvTaskSummary.setText(kindLabel + " · " + (enter ? "单次导航" : planLabel) + " · " + envLabel
                + " · " + (enter ? "无需档位" : levelLabel));
        tvTaskParams.setText("自动退游：" + (swAutoExit.isChecked() ? "开启" : "关闭")
                + " · 保活 " + textOrDash(editKeepalive) + "s · 唤醒提前 " + textOrDash(editWakeLead)
                + "s · 满仓重试 " + textOrDash(editStashRetry) + "s");
    }

    private String textOrDash(EditText edit) {
        String text = edit.getText().toString().trim();
        return text.isEmpty() ? "—" : text;
    }

    private TaskInput collectTaskInput() {
        TaskInput input = new TaskInput();
        input.kind = TASK_KINDS[selectedTaskIndex()];
        input.plan = selectedPlan();
        input.env = selectedEnv();
        input.level = selectedLevel();
        input.tech = editTech.getText().toString();
        input.work = editWork.getText().toString();
        input.medical = editMedical.getText().toString();
        input.armor = editArmor.getText().toString();
        input.autoExit = swAutoExit.isChecked();
        input.exitMin = parseBound(editExitMin, "退游最短等待", 0, 86400);
        input.wakeLead = parseBound(editWakeLead, "唤醒提前量", 0, 86400);
        input.keepalive = parseBound(editKeepalive, "保活间隔", 30, 1800);
        input.stashRetry = parseBound(editStashRetry, "满仓重试间隔", 60, 7200);
        input.webhook = editWebhook.getText().toString().trim();
        if (input.webhook.length() > 2048) {
            throw new IllegalArgumentException("通知 Webhook 过长（最多 2048 字符）");
        }
        if (!input.webhook.isEmpty()) {
            try {
                URI uri = new URI(input.webhook);
                String scheme = uri.getScheme();
                String host = uri.getHost();
                if (scheme == null || host == null || host.isEmpty()
                        || !(scheme.equalsIgnoreCase("http") || scheme.equalsIgnoreCase("https"))) {
                    throw new IllegalArgumentException("通知 Webhook 只支持 http/https 且需要主机名");
                }
            } catch (URISyntaxException e) {
                throw new IllegalArgumentException("通知 Webhook 不是合法 URL");
            }
        }
        try {
            JSONObject config = new JSONObject();
            config.put("tech", QueueParser.parse(input.tech, "技术中心 (tech)"));
            config.put("work", QueueParser.parse(input.work, "工作台 (work)"));
            config.put("medical", QueueParser.parse(input.medical, "医疗室 (medical)"));
            config.put("armor", QueueParser.parse(input.armor, "防具台 (armor)"));
            config.put("auto_exit_cloud_on_wait", input.autoExit);
            config.put("cloud_exit_min_wait", input.exitMin);
            config.put("cloud_wake_lead_seconds", input.wakeLead);
            config.put("cloud_keepalive_interval", input.keepalive);
            config.put("stash_full_retry_interval", input.stashRetry);
            config.put("notify_webhook_url", input.webhook);
            input.taskConfig = config;
        } catch (JSONException e) {
            throw new IllegalArgumentException("无法编码任务配置");
        }
        return input;
    }

    private int parseBound(EditText edit, String label, int min, int max) {
        String text = edit.getText().toString().trim();
        if (text.isEmpty()) {
            throw new IllegalArgumentException(label + "不能为空");
        }
        int value;
        try {
            value = Integer.parseInt(text);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(label + "必须是整数");
        }
        if (value < min || value > max) {
            throw new IllegalArgumentException(label + "必须在 " + min + "~" + max + " 之间");
        }
        return value;
    }

    private void saveTaskInput(TaskInput input) {
        AppStore.saveTask(this, input.kind, input.plan, input.env, input.level,
                input.tech, input.work, input.medical, input.armor,
                input.autoExit, input.exitMin, input.wakeLead, input.keepalive, input.stashRetry,
                input.webhook);
    }

    private JSONObject buildStartPayload(TaskInput input) {
        try {
            String task;
            boolean dryRun = false;
            boolean profit = "profit".equals(input.plan);
            if ("enter".equals(input.kind)) {
                task = "EnterBlackSiteEntry";
            } else if ("loop".equals(input.kind)) {
                task = profit ? "BlackSiteProfitLoopEntry" : "BlackSiteCraftLoopEntry";
            } else if ("dry".equals(input.kind)) {
                task = profit ? "BlackSiteProfitCraftEntry" : "BlackSiteAutoCraftEntry";
                dryRun = true;
            } else {
                task = profit ? "BlackSiteProfitCraftEntry" : "BlackSiteAutoCraftEntry";
            }
            JSONObject payload = new JSONObject();
            payload.put("task", task);
            payload.put("env", input.env);
            payload.put("level", input.level);
            payload.put("profit", false);
            payload.put("loop", false);
            payload.put("no_auto_exit", false);
            payload.put("no_auto_launch", false);
            payload.put("dry_run", dryRun);
            payload.put("config_version", 1);
            payload.put("task_config", input.taskConfig);
            return payload;
        } catch (JSONException e) {
            throw new IllegalArgumentException("无法构造启动指令");
        }
    }

    // ---------------------------------------------------------------- control
    private void setupControlViews() {
        btnStart.setOnClickListener(v -> onStartClicked());
        btnRetryStart.setOnClickListener(v -> onRetryPendingStart());
        btnAbandonStart.setOnClickListener(v -> confirmAbandonPending());
        btnStop.setOnClickListener(v -> confirmStop());
        btnRefresh.setOnClickListener(v -> refreshStatus(true));
        btnOpenLogs.setOnClickListener(v -> showTab(TAB_LOGS));
    }

    private String taskLabelForKind(String kind) {
        int index = indexOf(TASK_KINDS, kind);
        return index >= 0 ? TASK_LABELS[index] : kind;
    }

    private void onStartClicked() {
        if (startInFlight) {
            return;
        }
        if (pendingId != null) {
            appendReceipt("存在尚未确认结果的启动请求，请先在「重试启动」或「放弃」中处理。");
            showToast("请先处理未确认的启动请求");
            return;
        }
        if (!connected) {
            setConnResult("请先点击「建立连接」并同步远端状态，再启动远端任务。", R.color.amber);
            appendReceipt("启动已拦截：尚未建立连接或连接配置已修改。");
            updateButtons();
            return;
        }
        if (busyKnown) {
            appendReceipt("启动已拦截：远端当前有任务运行，不能重复下发任务。");
            showToast("远端当前有任务运行，已禁用启动以避免重复下发");
            updateButtons();
            return;
        }
        TaskInput input;
        try {
            input = collectTaskInput();
        } catch (IllegalArgumentException e) {
            setTaskState(e.getMessage(), R.color.red);
            showTab(TAB_TASK);
            return;
        }
        try {
            saveTaskInput(input);
        } catch (Exception e) {
            setTaskState("保存任务配置失败", R.color.red);
            return;
        }
        JSONObject payload;
        try {
            payload = buildStartPayload(input);
        } catch (IllegalArgumentException e) {
            appendReceipt(e.getMessage());
            return;
        }
        ConnectionConfig cfg;
        try {
            cfg = savedConnectionConfig();
        } catch (AgentApi.ApiException e) {
            setConnResult("连接配置错误：" + e.display(), R.color.red);
            applyTopError(e);
            showTab(TAB_CONNECTION);
            return;
        }
        String requestId = UUID.randomUUID().toString();
        pendingId = requestId;
        pendingPayload = payload.toString();
        pendingReason = "";
        AppStore.savePendingStart(this, pendingId, pendingPayload);
        updatePendingUi();
        appendReceipt("正在请求启动远端任务：" + TASK_LABELS[selectedTaskIndex()]);
        sendStartRequest(cfg, requestId, pendingPayload);
    }

    private void onRetryPendingStart() {
        if (startInFlight) {
            return;
        }
        if (pendingId == null || pendingPayload == null) {
            return;
        }
        if (!connected || busyKnown) {
            setConnResult(!connected
                    ? "请先点击「建立连接」同步远端状态，再重试启动请求。"
                    : "远端当前有任务运行，不能重复下发启动请求。", R.color.amber);
            updateButtons();
            return;
        }
        ConnectionConfig cfg;
        try {
            cfg = savedConnectionConfig();
        } catch (AgentApi.ApiException e) {
            setConnResult("连接配置错误：" + e.display(), R.color.red);
            applyTopError(e);
            showTab(TAB_CONNECTION);
            return;
        }
        appendReceipt("重试启动请求（沿用原请求 ID，不会重复启动任务）");
        sendStartRequest(cfg, pendingId, pendingPayload);
    }

    private void confirmAbandonPending() {
        if (pendingId == null || startInFlight) {
            return;
        }
        new AlertDialog.Builder(this)
                .setTitle("放弃未确认的启动请求？")
                .setMessage("只会清除本机记录，不会向远端发送停止命令。若任务其实已经启动，请刷新状态确认并在需要时停止任务。")
                .setNegativeButton("取消", null)
                .setPositiveButton("放弃", (dialog, which) -> {
                    AppStore.clearPendingStart(this);
                    pendingId = null;
                    pendingPayload = null;
                    pendingReason = "";
                    updatePendingUi();
                    updateButtons();
                    appendReceipt("已清除未确认的启动请求记录（未停止远端任务）。");
                    if (connected) {
                        refreshStatus(false);
                    }
                })
                .show();
    }

    private void sendStartRequest(ConnectionConfig cfg, String requestId, String payloadJson) {
        if (startInFlight) {
            return;
        }
        startInFlight = true;
        updateButtons();
        runIo(() -> {
            JSONObject payload = new JSONObject(payloadJson);
            return AgentApi.startJob(cfg.url, cfg.token, cfg.caFile, cfg.fingerprint, payload, requestId);
        }, new Done<JSONObject>() {
            @Override
            public void ok(JSONObject result) {
                startInFlight = false;
                AppStore.clearPendingStart(MainActivity.this);
                pendingId = null;
                pendingPayload = null;
                pendingReason = "";
                connected = true;
                setTopStatus("已连接", R.color.green);
                String jobId = result.optString("job_id", "");
                String state = result.optString("state", "running");
                if (!jobId.isEmpty()) {
                    currentJobId = jobId;
                }
                currentRunState = state;
                busyKnown = "running".equals(state) || "stopping".equals(state);
                if ("failed".equals(state)) {
                    appendReceipt("远端启动失败：runner 进程未能启动" + (jobId.isEmpty() ? "" : "（" + jobId + "）"));
                } else {
                    appendReceipt("任务已启动：" + jobId + "（" + stateLabel(state, false) + "）");
                }
                statusPolling = busyKnown;
                lastAnnouncedTerminal = null;
                updatePendingUi();
                updateButtons();
                updateRemoteStateCard();
                updateLogSpinner();
                if (statusPolling) {
                    scheduleStatusPoll(1500);
                }
                refreshStatus(false);
            }

            @Override
            public void fail(AgentApi.ApiException error) {
                startInFlight = false;
                if (error.mayStillRun) {
                    pendingReason = "启动请求结果未知（" + error.display()
                            + "）。任务可能已在远端启动；重试会沿用同一请求 ID，避免重复启动。";
                    updatePendingUi();
                    appendReceipt("启动结果未知：" + error.display() + "；任务可能仍在运行。");
                } else {
                    AppStore.clearPendingStart(MainActivity.this);
                    pendingId = null;
                    pendingPayload = null;
                    pendingReason = "";
                    updatePendingUi();
                    appendReceipt("远端启动失败：" + error.display());
                }
                applyTopError(error);
                updateButtons();
                if ("job_conflict".equals(error.code) && connected) {
                    refreshStatus(false);
                }
            }
        });
    }

    private void updatePendingUi() {
        boolean has = pendingId != null && pendingPayload != null;
        pendingBox.setVisibility(has ? View.VISIBLE : View.GONE);
        if (has) {
            if (pendingReason.isEmpty()) {
                tvPending.setText("上次启动请求的结果尚未确认。重试会沿用同一请求 ID，避免重复启动；如确认远端未启动，可放弃后重新发起。");
            } else {
                tvPending.setText(pendingReason);
            }
        }
        if (!has) {
            pendingReason = "";
        }
    }

    private void confirmStop() {
        new AlertDialog.Builder(this)
                .setTitle("停止远端任务？")
                .setMessage("将请求远端 Agent 停止当前任务，并等待远端确认进入停止状态。")
                .setNegativeButton("取消", null)
                .setPositiveButton("停止任务", (dialog, which) -> requestStop())
                .show();
    }

    private void requestStop() {
        if (stopInFlight) {
            return;
        }
        if (!connected) {
            appendReceipt("停止已拦截：请先建立连接并同步远端状态。");
            updateButtons();
            return;
        }
        ConnectionConfig cfg;
        try {
            cfg = savedConnectionConfig();
        } catch (AgentApi.ApiException e) {
            appendReceipt("停止请求失败：" + e.display());
            applyTopError(e);
            return;
        }
        stopInFlight = true;
        updateButtons();
        tvRemoteDetail.setText("正在请求远端停止任务…");
        runIo(() -> AgentApi.stopJob(cfg.url, cfg.token, cfg.caFile, cfg.fingerprint), new Done<JSONObject>() {
            @Override
            public void ok(JSONObject result) {
                stopInFlight = false;
                connected = true;
                setTopStatus("已连接", R.color.green);
                String state = result.optString("state", "stopping");
                if ("idle".equals(state) || isTerminal(state)) {
                    appendReceipt("远端当前没有需要停止的任务（状态：" + stateLabel(state, true) + "）。");
                    statusPolling = false;
                } else {
                    appendReceipt("已请求远端停止任务，等待远端确认终态…");
                    statusPolling = true;
                    scheduleStatusPoll(1000);
                }
                updateButtons();
                refreshStatus(false);
            }

            @Override
            public void fail(AgentApi.ApiException error) {
                stopInFlight = false;
                appendReceipt("停止请求失败：" + error.display());
                applyTopError(error);
                updateButtons();
                if (statusPolling) {
                    scheduleStatusPoll(5000);
                }
            }
        });
    }

    private void refreshStatus(boolean userInitiated) {
        if (statusInFlight) {
            if (!userInitiated && statusPolling) {
                scheduleStatusPoll(500);
            }
            return;
        }
        if (!connected) {
            if (userInitiated) {
                setConnResult("请先点击「建立连接」同步远端状态。", R.color.amber);
            }
            updateButtons();
            return;
        }
        ConnectionConfig cfg;
        try {
            cfg = savedConnectionConfig();
        } catch (AgentApi.ApiException e) {
            if (userInitiated) {
                appendReceipt("刷新状态失败：" + e.display());
                applyTopError(e);
            }
            if (!userInitiated) {
                updateIdleTopStatus();
            }
            return;
        }
        statusInFlight = true;
        updateButtons();
        if (userInitiated) {
            tvRemoteDetail.setText("正在刷新远端状态…");
        }
        runIo(() -> AgentApi.getStatus(cfg.url, cfg.token, cfg.caFile, cfg.fingerprint), new Done<JSONObject>() {
            @Override
            public void ok(JSONObject result) {
                statusInFlight = false;
                connected = true;
                if (lastStatusFailure != null) {
                    lastStatusFailure = null;
                    appendReceipt("已恢复与远端 Agent 的连接。");
                }
                setTopStatus("已连接", R.color.green);
                applyStatus(result);
                updateButtons();
            }

            @Override
            public void fail(AgentApi.ApiException error) {
                statusInFlight = false;
                applyTopError(error);
                String display = error.display();
                if (userInitiated) {
                    appendReceipt("刷新状态失败：" + display);
                } else if (!display.equals(lastStatusFailure)) {
                    appendReceipt("状态查询失败：" + display);
                }
                lastStatusFailure = display;
                tvRemoteDetail.setText("无法连接远端 Agent：" + display);
                updateButtons();
                if (statusPolling) {
                    scheduleStatusPoll(5000);
                }
            }
        });
    }

    private void applyStatus(JSONObject status) {
        String state = status.optString("state", "idle");
        boolean busy = status.optBoolean("busy", "running".equals(state) || "stopping".equals(state));
        JSONObject job = status.optJSONObject("job");
        currentRunState = state;
        busyKnown = busy;
        currentJob = job;
        currentJobId = job == null ? null : jsonString(job, "job_id");
        statusPolling = busy;
        updateRemoteStateCard();
        updateLogSpinner();

        if (busy) {
            scheduleStatusPoll(2000);
        }
        if (isTerminal(state) && job != null) {
            String key = currentJobId + ":" + state;
            if (!key.equals(lastAnnouncedTerminal)) {
                lastAnnouncedTerminal = key;
                if ("succeeded".equals(state)) {
                    appendReceipt("远端任务已完成（" + currentJobId + "）；请到日志页查看结果。");
                } else if ("failed".equals(state)) {
                    String error = jsonString(job, "error");
                    appendReceipt("远端任务失败（" + currentJobId + "）："
                            + (error.isEmpty() ? "退出码 " + job.optInt("exit_code", -1) : error));
                } else {
                    appendReceipt("远端任务已停止（" + currentJobId + "）。");
                }
            }
            if (currentTab == TAB_LOGS && swLogsAuto.isChecked()) {
                scheduleLogPoll(600);
            }
        }
    }

    private void updateRemoteStateCard() {
        String state = currentRunState;
        boolean started = currentJob != null && currentJob.optBoolean("started", false);
        tvRemoteState.setText(stateLabel(state, started));
        int colorRes;
        if ("running".equals(state)) {
            colorRes = R.color.accent;
        } else if ("stopping".equals(state)) {
            colorRes = R.color.amber;
        } else if ("succeeded".equals(state)) {
            colorRes = R.color.green;
        } else if ("failed".equals(state)) {
            colorRes = R.color.red;
        } else if ("stopped".equals(state)) {
            colorRes = R.color.amber;
        } else {
            colorRes = R.color.muted;
        }
        tvRemoteState.setTextColor(getColor(colorRes));

        String host = hostFromUrl(AppStore.getUrl(this));
        StringBuilder jobLine = new StringBuilder("设备：").append(host);
        StringBuilder detail = new StringBuilder();
        if (currentJob != null) {
            String jobId = jsonString(currentJob, "job_id");
            String task = jsonString(currentJob, "task");
            String env = jsonString(currentJob, "env");
            jobLine.append(" · 任务 ").append(shortId(jobId));
            detail.append("任务入口：").append(task).append(" · 环境：").append(env).append("\n");
            detail.append("启动确认：").append(currentJob.optBoolean("started", false)
                    ? "已确认输出 STARTED（进入运行循环）" : "尚未确认进入运行循环").append("\n");
            String error = jsonString(currentJob, "error");
            if (!error.isEmpty()) {
                detail.append("错误：").append(error);
            } else if (isTerminal(state)) {
                int exitCode = currentJob.optInt("exit_code", Integer.MIN_VALUE);
                detail.append("退出码：").append(exitCode == Integer.MIN_VALUE ? "—" : String.valueOf(exitCode));
            } else if ("running".equals(state)) {
                detail.append("远端状态：运行中");
            } else if ("stopping".equals(state)) {
                detail.append("远端状态：正在停止，等待确认终态");
            } else {
                detail.append("远端状态：").append(stateLabel(state, started));
            }
        } else {
            detail.append(state.equals("idle") ? "尚未连接或远端当前空闲，尚无任务记录。"
                    : "远端当前状态：" + stateLabel(state, false));
        }
        tvRemoteJob.setText(jobLine.toString());
        tvRemoteDetail.setText(detail.toString());
    }

    // ------------------------------------------------------------------- logs
    private void setupLogViews() {
        swLogsAuto.setChecked(true);
        spinnerLogJob.setEnabled(false);
        updateLogSpinner();
        btnLogsRefresh.setOnClickListener(v -> {
            if (logsInFlight) {
                return;
            }
            boolean forceFull = logNextSeq == null || logJobId == null
                    || (currentJobId != null && !currentJobId.equals(logJobId));
            loadLogs(forceFull, forceFull ? 500 : 200, true);
        });
        btnLogsOlder.setOnClickListener(v -> {
            if (!logsInFlight) {
                loadLogs(true, 1000, true);
            }
        });
        btnLogsClear.setOnClickListener(v -> {
            clearLogsLocal();
            tvLogsMeta.setText("已清空本机日志显示（不影响远端 Agent 保存的日志）。");
            if (currentTab == TAB_LOGS) {
                scheduleLogPoll(0);
            }
        });
        swLogsAuto.setOnCheckedChangeListener((buttonView, isChecked) -> {
            if (currentTab == TAB_LOGS) {
                scheduleLogPoll(0);
            } else {
                mainHandler.removeCallbacks(logPollRunnable);
            }
        });
    }

    private void updateLogSpinner() {
        String displayId = currentJobId != null ? currentJobId : logJobId;
        boolean started = currentJob != null && currentJob.optBoolean("started", false);
        String item = displayId == null || displayId.isEmpty()
                ? "暂无任务"
                : displayId + " · " + stateLabel(currentRunState, started);
        if (item.equals(lastLogSpinnerText)) {
            return;
        }
        lastLogSpinnerText = item;
        ArrayAdapter<String> adapter = new ArrayAdapter<>(
                this, android.R.layout.simple_spinner_item, new String[]{item});
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        spinnerLogJob.setAdapter(adapter);
    }

    private void clearLogsLocal() {
        logLines.clear();
        logJobId = null;
        logNextSeq = null;
        tvLogs.setText("暂无日志。");
    }

    private void loadLogs(boolean forceFull, int tail, boolean showProgress) {
        if (logsInFlight) {
            return;
        }
        if (!connected) {
            setLogsMeta("请先点击「建立连接」同步远端状态后再读取日志。", R.color.amber);
            return;
        }
        ConnectionConfig cfg;
        try {
            cfg = savedConnectionConfig();
        } catch (AgentApi.ApiException e) {
            setLogsMeta("无法读取日志：" + e.display(), R.color.red);
            applyTopError(e);
            return;
        }
        boolean incremental = !forceFull && logNextSeq != null && logJobId != null
                && (currentJobId == null || currentJobId.equals(logJobId));
        final Integer sinceSeq = incremental ? logNextSeq : null;
        final int requestTail = incremental ? Math.max(1, tail) : Math.max(1, tail);
        if (showProgress) {
            setLogsMeta("正在读取远端日志…", R.color.muted);
        }
        logsInFlight = true;
        updateButtons();
        runIo(() -> AgentApi.getLogs(cfg.url, cfg.token, cfg.caFile, cfg.fingerprint, requestTail, sinceSeq),
                new Done<JSONObject>() {
                    @Override
                    public void ok(JSONObject result) {
                        logsInFlight = false;
                        connected = true;
                        setTopStatus("已连接", R.color.green);
                        updateButtons();
                        applyLogs(result, incremental);
                        if (currentTab == TAB_LOGS) {
                            scheduleLogPoll(2000);
                        }
                    }

                    @Override
                    public void fail(AgentApi.ApiException error) {
                        logsInFlight = false;
                        updateButtons();
                        setLogsMeta("日志读取失败：" + error.display(), R.color.red);
                        applyTopError(error);
                        if (currentTab == TAB_LOGS && swLogsAuto.isChecked() && shouldRetry(error)) {
                            scheduleLogPoll(5000);
                        }
                    }
                });
    }

    private void applyLogs(JSONObject result, boolean incrementalRequest) {
        Object rawJobId = result.opt("job_id");
        String jobId = rawJobId instanceof String ? (String) rawJobId : "";
        boolean available = result.optBoolean("logs_available", true);
        if (!available) {
            setLogsMeta("远端 Agent 未提供该任务的日志（logs_available=false）。", R.color.amber);
            if (logLines.isEmpty()) {
                tvLogs.setText("日志不可用。");
            }
            return;
        }
        if (jobId.isEmpty()) {
            clearLogsLocal();
            tvLogs.setText("远端当前没有任务日志。");
            tvLogsMeta.setText("远端当前没有任务或尚未产生日志。");
            return;
        }
        if (!incrementalRequest) {
            // 无 since_seq 的响应是最新 tail 条日志的权威快照：用它替换本机显示。
            logLines.clear();
            logJobId = jobId;
            logNextSeq = null;
        } else if (logJobId != null && !jobId.equals(logJobId)) {
            // 远端任务已经切换：不能用旧任务的游标继续请求，本轮日志重新累积。
            logLines.clear();
            logJobId = jobId;
            logNextSeq = null;
        } else if (logJobId == null) {
            logJobId = jobId;
        }

        JSONArray lines = result.optJSONArray("lines");
        if (lines != null) {
            for (int i = 0; i < lines.length(); i++) {
                JSONObject line = lines.optJSONObject(i);
                if (line == null) {
                    continue;
                }
                int seq = line.optInt("seq", -1);
                if (seq >= 1 && !logLines.containsKey(seq)) {
                    logLines.put(seq, line.optString("text", ""));
                }
            }
        }
        logNextSeq = result.optInt("next_seq", logNextSeq == null ? 0 : logNextSeq);
        boolean truncated = result.optBoolean("truncated", false);
        renderLogs(truncated);
    }

    private void renderLogs(boolean truncated) {
        StringBuilder builder = new StringBuilder();
        for (Map.Entry<Integer, String> entry : logLines.entrySet()) {
            builder.append(entry.getValue()).append('\n');
        }
        if (builder.length() == 0) {
            builder.append("（该任务暂无日志行）");
        }
        tvLogs.setText(builder.toString().trim());
        StringBuilder meta = new StringBuilder();
        meta.append("任务 ").append(shortId(logJobId))
                .append(" · 已显示 ").append(logLines.size()).append(" 行");
        if (logNextSeq != null) {
            meta.append(" · next_seq=").append(logNextSeq);
        }
        if (truncated) {
            meta.append(" · 日志较多，较早部分已截断");
        }
        if (currentRunState.equals("running") || currentRunState.equals("stopping")) {
            meta.append(" · 任务进行中，自动刷新会继续追加");
        }
        tvLogsMeta.setText(meta.toString());
        tvLogsMeta.setTextColor(getColor(truncated ? R.color.amber : R.color.muted));
        logsScroll.post(() -> logsScroll.fullScroll(View.FOCUS_DOWN));
    }

    private void scheduleLogPoll(long delay) {
        mainHandler.removeCallbacks(logPollRunnable);
        if (!destroyed && currentTab == TAB_LOGS && swLogsAuto.isChecked() && connected) {
            mainHandler.postDelayed(logPollRunnable, Math.max(0, delay));
        }
    }

    private boolean shouldRetry(AgentApi.ApiException error) {
        return error.mayStillRun || error.httpStatus >= 500;
    }

    private void setLogsMeta(String text, int colorRes) {
        tvLogsMeta.setText(text);
        tvLogsMeta.setTextColor(getColor(colorRes));
    }

    // -------------------------------------------------------------- lifecycle
    @Override
    protected void onResume() {
        super.onResume();
        if (connected && isConfigured()) {
            refreshStatus(false);
        } else {
            updateIdleTopStatus();
        }
        if (currentTab == TAB_LOGS && connected) {
            scheduleLogPoll(0);
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        mainHandler.removeCallbacks(statusPollRunnable);
        mainHandler.removeCallbacks(logPollRunnable);
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        mainHandler.removeCallbacks(statusPollRunnable);
        mainHandler.removeCallbacks(logPollRunnable);
        io.shutdownNow();
        super.onDestroy();
    }

    // --------------------------------------------------------------- helpers
    private <T> void runIo(Call<T> call, Done<T> done) {
        io.execute(() -> executeCall(call, done));
    }

    private <T> void executeCall(Call<T> call, Done<T> done) {
        try {
            T value = call.run();
            mainHandler.post(() -> {
                if (!destroyed) {
                    done.ok(value);
                }
            });
        } catch (AgentApi.ApiException error) {
            mainHandler.post(() -> {
                if (!destroyed) {
                    done.fail(error);
                }
            });
        } catch (Exception error) {
            AgentApi.ApiException wrapped = new AgentApi.ApiException(
                    "internal_error", "本机错误：" + safeMessage(error), 0, false);
            mainHandler.post(() -> {
                if (!destroyed) {
                    done.fail(wrapped);
                }
            });
        }
    }

    private String safeMessage(Throwable error) {
        String message = error.getMessage();
        if (message == null || message.isEmpty()) {
            message = error.getClass().getSimpleName();
        }
        return message.length() <= 200 ? message : message.substring(0, 199) + "…";
    }

    private void scheduleStatusPoll(long delay) {
        mainHandler.removeCallbacks(statusPollRunnable);
        if (!destroyed && statusPolling) {
            mainHandler.postDelayed(statusPollRunnable, delay);
        }
    }

    private void setConnectionInputsEnabled(boolean enabled) {
        editUrl.setEnabled(enabled);
        editCa.setEnabled(enabled);
        editFingerprint.setEnabled(enabled);
        editToken.setEnabled(enabled);
        btnPickCa.setEnabled(enabled);
        btnFetchFingerprint.setEnabled(enabled);
        btnGenerateToken.setEnabled(enabled);
        btnToggleToken.setEnabled(enabled);
    }

    private void updateButtons() {
        boolean hasPending = pendingId != null && pendingPayload != null;
        setConnectionInputsEnabled(!testInFlight && !startInFlight && !stopInFlight);
        btnStart.setEnabled(connected && !startInFlight && !hasPending && !busyKnown);
        btnStop.setEnabled(connected && !stopInFlight && busyKnown);
        btnRefresh.setEnabled(connected && !statusInFlight);
        btnRetryStart.setEnabled(connected && !busyKnown && !startInFlight && hasPending);
        btnAbandonStart.setEnabled(!startInFlight && hasPending);
        btnTestConnection.setEnabled(!testInFlight);
        btnSaveConnection.setEnabled(!testInFlight && !startInFlight && !stopInFlight);
        btnSaveTask.setEnabled(true);
        btnLogsRefresh.setEnabled(connected && !logsInFlight);
        btnLogsOlder.setEnabled(connected && !logsInFlight);
        btnLogsClear.setEnabled(true);
    }

    private void updateReceipts() {
        if (receiptLines.isEmpty()) {
            tvReceipt.setText("暂无回执。");
            return;
        }
        StringBuilder builder = new StringBuilder();
        for (int i = 0; i < receiptLines.size(); i++) {
            if (i > 0) {
                builder.append('\n');
            }
            builder.append(receiptLines.get(i));
        }
        tvReceipt.setText(builder.toString());
    }

    private void appendReceipt(String message) {
        String timestamp = new SimpleDateFormat("HH:mm:ss", Locale.getDefault()).format(new Date());
        receiptLines.add("[" + timestamp + "] " + message);
        while (receiptLines.size() > MAX_RECEIPTS) {
            receiptLines.remove(0);
        }
        updateReceipts();
    }

    private void setTaskState(String text, int colorRes) {
        tvTaskState.setText(text);
        tvTaskState.setTextColor(getColor(colorRes));
    }

    private void setConnResult(String text, int colorRes) {
        tvConnResult.setText(text);
        tvConnResult.setTextColor(getColor(colorRes));
    }

    private void setTopStatus(String text, int colorRes) {
        topStatus.setText(text);
        topStatus.setTextColor(getColor(colorRes));
    }

    private void updateIdleTopStatus() {
        if (pendingId != null) {
            setTopStatus("待确认", R.color.amber);
        } else if (!isConfigured()) {
            setTopStatus("未配置", R.color.muted);
        } else if (!connected) {
            setTopStatus("未连接", R.color.muted);
        } else if (busyKnown) {
            setTopStatus("已连接 · 运行中", R.color.amber);
        } else {
            setTopStatus("已连接", R.color.green);
        }
    }

    private void applyTopError(AgentApi.ApiException error) {
        if ("network_error".equals(error.code) || "tls_error".equals(error.code)
                || "tls_config_error".equals(error.code)) {
            invalidateConnection("");
            setTopStatus("连接失败", R.color.red);
        } else if ("unauthorized".equals(error.code)) {
            invalidateConnection("");
            setTopStatus("认证失败", R.color.red);
        } else {
            setTopStatus("请求失败", R.color.red);
        }
    }

    private static boolean isTerminal(String state) {
        return "succeeded".equals(state) || "failed".equals(state) || "stopped".equals(state);
    }

    private static String stateLabel(String state, boolean started) {
        switch (state) {
            case "running":
                return started ? "运行中" : "启动中";
            case "stopping":
                return "正在停止";
            case "succeeded":
                return "已完成";
            case "failed":
                return "失败";
            case "stopped":
                return "已停止";
            case "idle":
                return "空闲";
            default:
                return state == null || state.isEmpty() ? "未知" : state;
        }
    }

    /** 读取可能为 JSON null 的字符串字段；Android 的 optString 会把 null 变成 "null"。 */
    private static String jsonString(JSONObject object, String key) {
        if (object == null || object.isNull(key)) {
            return "";
        }
        String value = object.optString(key, "");
        return "null".equals(value) ? "" : value;
    }

    private static String shortId(String id) {
        if (id == null || id.isEmpty()) {
            return "—";
        }
        return id.length() <= 14 ? id : id.substring(0, 8) + "…" + id.substring(id.length() - 4);
    }

    private static String hostFromUrl(String raw) {
        if (raw == null || raw.isEmpty()) {
            return "未配置";
        }
        try {
            URI uri = new URI(raw);
            String host = uri.getHost();
            if (host == null) {
                return "—";
            }
            return uri.getPort() == -1 ? host : host + ":" + uri.getPort();
        } catch (Exception e) {
            return "—";
        }
    }

    private static int indexOf(String[] values, String target) {
        for (int i = 0; i < values.length; i++) {
            if (values[i].equals(target)) {
                return i;
            }
        }
        return -1;
    }

    private void showToast(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }
}
