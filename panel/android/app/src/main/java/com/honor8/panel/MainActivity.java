package com.honor8.panel;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.ActivityManager;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Color;
import android.graphics.Typeface;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.webkit.JavascriptInterface;
import android.webkit.JsResult;
import android.webkit.URLUtil;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.view.ViewCompat;
import androidx.core.view.WindowCompat;
import androidx.core.view.WindowInsetsCompat;
import androidx.core.view.WindowInsetsControllerCompat;

public abstract class MainActivity extends Activity {
    private static final String PREFS_UI = "honor8_ui_prefs";
    private static final String KEY_THEME_NAME = "theme_name";
    private static final String KEY_IS_LIGHT = "is_light";
    private static final String KEY_BG_HEX = "bg_hex";
    private static final String KEY_APPLIED_ICON_LIGHT = "applied_icon_light";

    private SharedPreferences uiPrefs;
    private LocalRouterServer routerServer;
    private FrameLayout rootLayout;
    private WebView webView;
    private LinearLayout splashView;
    private TextView splashTitle;
    private TextView splashStatus;
    private ConnectivityManager connectivityManager;
    private ConnectivityManager.NetworkCallback networkCallback;
    private long lastBackPressMs = 0L;
    private boolean pageLoaded = false;
    private boolean desiredIconLight = false;

    @SuppressLint({"SetJavaScriptEnabled", "AddJavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        uiPrefs = getSharedPreferences(PREFS_UI, Context.MODE_PRIVATE);
        boolean systemDark = (getResources().getConfiguration().uiMode
                & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;

        // First launch follows system dark/light; subsequent launches remember the user's choice!
        String savedTheme = uiPrefs.getString(KEY_THEME_NAME, null);
        boolean initialLight;
        String initialBg;
        if (savedTheme == null) {
            initialLight = !systemDark;
            savedTheme = initialLight ? "porcelain" : "obsidian";
            initialBg = initialLight ? "#eef3fa" : "#050914";
            uiPrefs.edit()
                    .putString(KEY_THEME_NAME, savedTheme)
                    .putBoolean(KEY_IS_LIGHT, initialLight)
                    .putString(KEY_BG_HEX, initialBg)
                    .apply();
        } else {
            initialLight = uiPrefs.getBoolean(KEY_IS_LIGHT, "porcelain".equals(savedTheme));
            initialBg = uiPrefs.getString(KEY_BG_HEX, initialLight ? "#eef3fa" : "#050914");
        }
        desiredIconLight = initialLight;

        Window window = getWindow();
        WindowCompat.setDecorFitsSystemWindows(window, false);

        rootLayout = new FrameLayout(this);
        int bgColor = parseColorSafe(initialBg, initialLight ? "#eef3fa" : "#050914");
        rootLayout.setBackgroundColor(bgColor);

        // Main WebView
        webView = new WebView(this);
        webView.setBackgroundColor(bgColor);
        WebSettings ws = webView.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setDatabaseEnabled(true);
        ws.setUseWideViewPort(true);
        ws.setLoadWithOverviewMode(true);
        ws.setSupportZoom(false);
        ws.setBuiltInZoomControls(false);
        ws.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        ws.setCacheMode(WebSettings.LOAD_DEFAULT);

        webView.addJavascriptInterface(new NativeBridge(), "Honor8App");

        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onJsConfirm(WebView view, String url, String message, JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("荣耀 8 指挥舱")
                        .setMessage(message)
                        .setPositiveButton("确认", (d, w) -> result.confirm())
                        .setNegativeButton("取消", (d, w) -> result.cancel())
                        .setOnCancelListener(d -> result.cancel())
                        .show();
                return true;
            }
        });

        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                Uri uri = request.getUrl();
                String host = uri.getHost();
                if ("127.0.0.1".equals(host) || "localhost".equals(host)) {
                    return false;
                }
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, uri));
                } catch (Throwable ignored) {
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                if (!pageLoaded && url != null && url.startsWith("http://127.0.0.1:")) {
                    pageLoaded = true;
                    splashView.animate()
                            .alpha(0f)
                            .setDuration(240)
                            .withEndAction(() -> splashView.setVisibility(View.GONE))
                            .start();
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame() && !pageLoaded) {
                    splashStatus.setText("通道重连中，正在切换阿里云转发...");
                    view.postDelayed(() -> {
                        if (routerServer != null && routerServer.getListenPort() > 0) {
                            routerServer.probeAsync();
                            view.loadUrl("http://127.0.0.1:" + routerServer.getListenPort() + "/");
                        }
                    }, 1800);
                }
            }
        });

        webView.setDownloadListener((url, userAgent, contentDisposition, mimeType, contentLength) -> {
            try {
                String filename = URLUtil.guessFileName(url, contentDisposition, mimeType);
                DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
                req.setTitle(filename);
                req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, filename);
                DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                if (dm != null) {
                    dm.enqueue(req);
                    Toast.makeText(this, "开始下载：" + filename, Toast.LENGTH_SHORT).show();
                }
            } catch (Throwable t) {
                Toast.makeText(this, "下载失败：" + t.getMessage(), Toast.LENGTH_SHORT).show();
            }
        });

        rootLayout.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // Theme-matched Boot Splash Overlay (zero flash!)
        splashView = new LinearLayout(this);
        splashView.setOrientation(LinearLayout.VERTICAL);
        splashView.setGravity(Gravity.CENTER);
        splashView.setBackgroundColor(bgColor);
        splashView.setPadding(64, 64, 64, 64);

        TextView badge = new TextView(this);
        badge.setText("H8");
        badge.setTextSize(34f);
        badge.setTypeface(Typeface.DEFAULT_BOLD);
        badge.setTextColor(Color.parseColor(initialLight ? "#0284C7" : "#22D3EE"));
        badge.setGravity(Gravity.CENTER);
        splashView.addView(badge);

        splashTitle = new TextView(this);
        splashTitle.setText("荣耀 8 · FRD-Linux 指挥舱");
        splashTitle.setTextSize(19f);
        splashTitle.setTypeface(Typeface.DEFAULT_BOLD);
        splashTitle.setTextColor(Color.parseColor(initialLight ? "#0F172A" : "#EEF4FF"));
        splashTitle.setPadding(0, 24, 0, 12);
        splashTitle.setGravity(Gravity.CENTER);
        splashView.addView(splashTitle);

        splashStatus = new TextView(this);
        splashStatus.setText("正在自动探测校园内网直连 / 阿里云转发...");
        splashStatus.setTextSize(13f);
        splashStatus.setTextColor(Color.parseColor(initialLight ? "#55657D" : "#8EA1BE"));
        splashStatus.setGravity(Gravity.CENTER);
        splashStatus.setPadding(0, 0, 0, 32);
        splashView.addView(splashStatus);

        ProgressBar spinner = new ProgressBar(this);
        spinner.setIndeterminate(true);
        splashView.addView(spinner);

        rootLayout.addView(splashView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        ViewCompat.setOnApplyWindowInsetsListener(rootLayout, (v, insets) -> {
            var sysBars = insets.getInsets(WindowInsetsCompat.Type.systemBars() | WindowInsetsCompat.Type.ime());
            v.setPadding(sysBars.left, sysBars.top, sysBars.right, sysBars.bottom);
            return insets;
        });

        setContentView(rootLayout);
        applySystemBars(initialLight, initialBg);

        startLocalRouter();
        registerNetworkWatcher();
    }

    private void startLocalRouter() {
        new Thread(() -> {
            try {
                routerServer = new LocalRouterServer(this);
                int port = routerServer.start();
                routerServer.probeNow();
                runOnUiThread(() -> {
                    if (!isFinishing()) {
                        splashStatus.setText("通道已就绪，正在载入实时仪表盘...");
                        webView.loadUrl("http://127.0.0.1:" + port + "/");
                    }
                });
            } catch (Throwable t) {
                runOnUiThread(() -> splashStatus.setText("启动本地路由失败：" + t.getMessage()));
            }
        }, "honor8-router-boot").start();
    }

    private void registerNetworkWatcher() {
        try {
            connectivityManager = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
            if (connectivityManager == null) return;
            networkCallback = new ConnectivityManager.NetworkCallback() {
                @Override
                public void onAvailable(Network network) {
                    if (routerServer != null) routerServer.probeAsync();
                }

                @Override
                public void onLost(Network network) {
                    if (routerServer != null) routerServer.probeAsync();
                }
            };
            NetworkRequest req = new NetworkRequest.Builder()
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .build();
            connectivityManager.registerNetworkCallback(req, networkCallback);
        } catch (Throwable ignored) {
        }
    }

    private static int parseColorSafe(String hex, String fallback) {
        try {
            return Color.parseColor(hex);
        } catch (Throwable t) {
            return Color.parseColor(fallback);
        }
    }

    private void applySystemBars(boolean isLight, String bgHex) {
        try {
            int color = parseColorSafe(bgHex, isLight ? "#eef3fa" : "#050914");
            Window window = getWindow();
            window.setStatusBarColor(color);
            window.setNavigationBarColor(color);
            View decor = window.getDecorView();
            WindowInsetsControllerCompat ctrl = WindowCompat.getInsetsController(window, decor);
            if (ctrl != null) {
                ctrl.setAppearanceLightStatusBars(isLight);
                ctrl.setAppearanceLightNavigationBars(isLight);
            }
            if (rootLayout != null) rootLayout.setBackgroundColor(color);
            if (webView != null) webView.setBackgroundColor(color);
            try {
                if (android.os.Build.VERSION.SDK_INT >= 33) {
                    setTaskDescription(new ActivityManager.TaskDescription.Builder()
                            .setLabel("荣耀8 指挥舱")
                            .setPrimaryColor(color)
                            .setBackgroundColor(color)
                            .build());
                } else {
                    setTaskDescription(new ActivityManager.TaskDescription("荣耀8 指挥舱", null, color));
                }
            } catch (Throwable ignored) {
            }
        } catch (Throwable ignored) {
        }
    }

    /**
     * Safely swaps the home-screen launcher activity (LauncherDark <-> LauncherLight) when leaving the app.
     * Each entry is a real Activity with its own icon AND Android 12+ SplashScreen theme, so both the
     * home-screen icon and the launch-instant splash icon match the chosen Dark/Light mode seamlessly.
     */
    private void syncLauncherIconIfNeeded() {
        try {
            PackageManager pm = getPackageManager();
            ComponentName darkComp = new ComponentName(this, LauncherDark.class);
            ComponentName lightComp = new ComponentName(this, LauncherLight.class);
            ComponentName enableTarget = desiredIconLight ? lightComp : darkComp;
            ComponentName disableTarget = desiredIconLight ? darkComp : lightComp;

            int enState = pm.getComponentEnabledSetting(enableTarget);
            int disState = pm.getComponentEnabledSetting(disableTarget);
            boolean alreadyEnabled = (enState == PackageManager.COMPONENT_ENABLED_STATE_ENABLED)
                    || (!desiredIconLight && enState == PackageManager.COMPONENT_ENABLED_STATE_DEFAULT);
            boolean alreadyDisabled = (disState == PackageManager.COMPONENT_ENABLED_STATE_DISABLED)
                    || (!desiredIconLight && disState == PackageManager.COMPONENT_ENABLED_STATE_DEFAULT);
            if (alreadyEnabled && alreadyDisabled) {
                uiPrefs.edit().putBoolean(KEY_APPLIED_ICON_LIGHT, desiredIconLight).apply();
                return;
            }

            pm.setComponentEnabledSetting(
                    enableTarget,
                    PackageManager.COMPONENT_ENABLED_STATE_ENABLED,
                    PackageManager.DONT_KILL_APP
            );
            pm.setComponentEnabledSetting(
                    disableTarget,
                    PackageManager.COMPONENT_ENABLED_STATE_DISABLED,
                    PackageManager.DONT_KILL_APP
            );
            uiPrefs.edit().putBoolean(KEY_APPLIED_ICON_LIGHT, desiredIconLight).apply();
        } catch (Throwable ignored) {
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && pageLoaded) {
            webView.evaluateJavascript("window.__honor8HandleBack && window.__honor8HandleBack()", value -> {
                if ("true".equals(value)) return;
                handleExitBack();
            });
        } else {
            handleExitBack();
        }
    }

    private void handleExitBack() {
        long now = System.currentTimeMillis();
        if (now - lastBackPressMs < 2000L) {
            finish();
        } else {
            lastBackPressMs = now;
            Toast.makeText(this, "再按一次退出荣耀 8 指挥舱", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (routerServer != null) {
            routerServer.probeAsync();
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        syncLauncherIconIfNeeded();
    }

    @Override
    protected void onDestroy() {
        syncLauncherIconIfNeeded();
        if (connectivityManager != null && networkCallback != null) {
            try {
                connectivityManager.unregisterNetworkCallback(networkCallback);
            } catch (Throwable ignored) {
            }
        }
        if (routerServer != null) {
            routerServer.stop();
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    private final class NativeBridge {
        @JavascriptInterface
        public String getSavedTheme() {
            return uiPrefs.getString(KEY_THEME_NAME, "obsidian");
        }

        @JavascriptInterface
        public void onThemeChanged(boolean isLight, String bgHex, String themeName) {
            desiredIconLight = isLight;
            String safeTheme = (themeName != null && !themeName.isEmpty())
                    ? themeName
                    : (isLight ? "porcelain" : "obsidian");
            String safeBg = (bgHex != null && !bgHex.isEmpty())
                    ? bgHex
                    : (isLight ? "#eef3fa" : "#050914");
            uiPrefs.edit()
                    .putString(KEY_THEME_NAME, safeTheme)
                    .putBoolean(KEY_IS_LIGHT, isLight)
                    .putString(KEY_BG_HEX, safeBg)
                    .apply();
            runOnUiThread(() -> applySystemBars(isLight, safeBg));
        }
    }
}
