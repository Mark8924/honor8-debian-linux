(() => {
  "use strict";

  const CIRC = 2 * Math.PI * 48; // 301.59
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const state = {
    activeTab: "overview",
    staticInfo: null,
    latest: null,
    history: [],
    router: null,
    powerData: null,
    powerDays: 7,
    servicesData: { services: [], timers: [] },
    svcFilter: "all",
    svcSearch: "",
    procSort: "cpu",
    procSearch: "",
    processes: [],
    curDir: "/home/frd",
    shellHist: [],
    shellHistIdx: -1,
    dragging: new Set(),
    sse: null,
    modalUnit: null,
    powerHoverPoints: [],
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, isErr = false) {
    const el = document.createElement("div");
    el.className = "toast" + (isErr ? " err" : "");
    el.textContent = msg;
    $("#toast-container").appendChild(el);
    setTimeout(() => el.remove(), 3400);
  }

  function fmtBytes(bps, suffix = "/s") {
    if (bps == null || isNaN(bps)) return "--";
    if (bps >= 1024 ** 2) return (bps / 1024 ** 2).toFixed(2) + " MB" + suffix;
    if (bps >= 1024) return (bps / 1024).toFixed(1) + " KB" + suffix;
    return Math.round(bps) + " B" + suffix;
  }

  function fmtSize(bytes) {
    if (bytes >= 1024 ** 3) return (bytes / 1024 ** 3).toFixed(2) + " GB";
    if (bytes >= 1024 ** 2) return (bytes / 1024 ** 2).toFixed(1) + " MB";
    if (bytes >= 1024) return (bytes / 1024).toFixed(1) + " KB";
    return bytes + " B";
  }

  function fmtDuration(sec) {
    sec = Math.max(0, Math.floor(sec || 0));
    const d = Math.floor(sec / 86400);
    const h = Math.floor((sec % 86400) / 3600);
    const m = Math.floor((sec % 3600) / 60);
    const s = sec % 60;
    if (d > 0) return `${d}天 ${h}时 ${m}分`;
    if (h > 0) return `${h}小时 ${m}分 ${s}秒`;
    if (m > 0) return `${m}分 ${s}秒`;
    return `${s}秒`;
  }

  function cssVar(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  }

  async function api(url, opts = {}) {
    const init = {
      method: opts.method || "GET",
      headers: { ...(opts.headers || {}) },
      credentials: "same-origin",
    };
    if (opts.body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(opts.body);
    }
    const resp = await fetch(url, init);
    if (resp.status === 401 && !opts.skipAuthGate) {
      $("#auth-overlay").classList.remove("hidden");
      throw new Error("需要访问令牌验证");
    }
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  /* ==================== THEME & NAVIGATION ==================== */
  function initTheme() {
    let saved = null;
    try {
      if (window.Honor8App && typeof window.Honor8App.getSavedTheme === "function") {
        saved = window.Honor8App.getSavedTheme();
      }
    } catch (_) {}
    if (!saved) {
      saved = localStorage.getItem("honor8_panel_theme") || "obsidian";
    }
    setTheme(saved);
    $$("#theme-picker button").forEach((btn) => {
      btn.addEventListener("click", () => setTheme(btn.dataset.theme));
    });
    const toggleBtn = $("#btn-dark-light");
    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        const cur = document.documentElement.getAttribute("data-theme") || "obsidian";
        if (cur === "porcelain") {
          const lastDark = localStorage.getItem("honor8_panel_last_dark") || "obsidian";
          setTheme(lastDark);
        } else {
          localStorage.setItem("honor8_panel_last_dark", cur);
          setTheme("porcelain");
        }
      });
    }
  }

  function setTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("honor8_panel_theme", theme);
    if (theme !== "porcelain") {
      localStorage.setItem("honor8_panel_last_dark", theme);
    }
    $$("#theme-picker button").forEach((b) => b.classList.toggle("active", b.dataset.theme === theme));
    const isLight = theme === "porcelain";
    const ico = $("#mode-toggle-icon");
    const txt = $("#mode-toggle-text");
    if (ico) ico.textContent = isLight ? "🌙" : "☀";
    if (txt) txt.textContent = isLight ? "深色" : "浅色";
    drawAllCharts();
    if (state.powerData) drawPowerHistoryChart();
    applyTerminalTheme(theme);
    const bgMap = { obsidian: "#050914", cyber: "#090418", matrix: "#030a06", porcelain: "#eef3fa" };
    const bgHex = bgMap[theme] || "#050914";
    const metaTheme = $('meta[name="theme-color"]');
    if (metaTheme) metaTheme.setAttribute("content", bgHex);
    try {
      if (window.Honor8App && typeof window.Honor8App.onThemeChanged === "function") {
        window.Honor8App.onThemeChanged(isLight, bgHex, theme);
      }
    } catch (_) {}
  }

  window.__honor8HandleBack = () => {
    for (const id of ["route-modal", "logs-modal", "file-modal"]) {
      const el = document.getElementById(id);
      if (el && !el.classList.contains("hidden")) {
        el.classList.add("hidden");
        return true;
      }
    }
    const xcard = document.getElementById("xterm-card");
    if (xcard && xcard.classList.contains("fullscreen")) {
      xcard.classList.remove("fullscreen");
      const btn = document.getElementById("term-fullscreen");
      if (btn) btn.textContent = "⛶ 全屏";
      fitTerminal();
      return true;
    }
    if (state.activeTab !== "overview") {
      switchTab("overview");
      return true;
    }
    return false;
  };

  const TAB_TITLES = {
    overview: "实时遥测指挥舱",
    power: "电力与宿舍停电监测中心",
    hardware: "物理硬件实验室",
    services: "Honor 8 服务与守护中心",
    processes: "进程雷达与存储文件",
    console: "交互式全彩终端与日志",
  };

  function switchTab(tab) {
    state.activeTab = tab;
    $$("#main-nav .nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tab));
    $$(".tab-panel").forEach((sec) => sec.classList.toggle("active", sec.id === `tab-${tab}`));
    $("#page-title").textContent = TAB_TITLES[tab] || "Honor 8 监控面板";
    if (tab === "overview") requestAnimationFrame(drawAllCharts);
    if (tab === "power") loadPowerHistory(state.powerDays);
    if (tab === "hardware") loadGpuResidency();
    if (tab === "services") loadServices();
    if (tab === "processes") {
      loadProcesses();
      loadFiles(state.curDir);
    }
    if (tab === "console") {
      loadLogs();
      requestAnimationFrame(() => {
        ensureTerminalConnected();
        fitTerminal();
      });
    }
  }

  function initNav() {
    $$("#main-nav .nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    $$("[data-jump]").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.jump));
    });
  }

  /* ==================== DUAL-ROUTE STATUS & TOPOLOGY ==================== */
  async function pollRouterStatus() {
    try {
      const resp = await fetch("/_router/status", { cache: "no-store" });
      if (resp.ok) {
        state.router = await resp.json();
        renderRouterUI();
        return;
      }
    } catch (_) {}
    // Fallback: direct access without Mac router -> measure /api/ping RTT
    const t0 = performance.now();
    try {
      const ping = await fetch("/api/ping", { cache: "no-store" }).then((r) => r.json());
      const rtt = Math.round(performance.now() - t0);
      state.router = {
        managed: false,
        mode: "direct",
        active_route: "lan",
        lan: { ok: true, ip: ping.lan_ip || location.hostname, rtt_ms: rtt, url: location.origin },
        aliyun: { ok: null, host: "relay.example.com", port: 22899, rtt_ms: null },
        relay_updated_at: null,
        switch_count: 0,
      };
      renderRouterUI();
    } catch (_) {
      state.router = { managed: false, active_route: "offline", lan: { ok: false }, aliyun: { ok: false } };
      renderRouterUI();
    }
  }

  function renderRouterUI() {
    const r = state.router;
    if (!r) return;
    const pill = $("#route-pill");
    const lbl = $("#route-pill-label");
    const rttEl = $("#route-pill-rtt");

    pill.classList.remove("aliyun", "offline");
    if (r.active_route === "lan") {
      const ip = r.lan?.ip || state.latest?.network?.ips?.wlan0 || "内网";
      lbl.textContent = r.managed ? `内网直连 · ${ip}` : `直连 · ${ip}`;
      rttEl.textContent = r.lan?.rtt_ms != null ? `${r.lan.rtt_ms} ms` : "-- ms";
    } else if (r.active_route === "aliyun") {
      pill.classList.add("aliyun");
      lbl.textContent = `公网中继 · ${r.aliyun?.host || "Relay"}`;
      rttEl.textContent = r.aliyun?.rtt_ms != null ? `${r.aliyun.rtt_ms} ms` : "-- ms";
    } else {
      pill.classList.add("offline");
      lbl.textContent = "连接中断 · 重试中";
      rttEl.textContent = "-- ms";
    }

    const html = buildTopologyHTML(r);
    const ovTopo = $("#overview-topology");
    if (ovTopo) ovTopo.innerHTML = html;
    const modTopo = $("#modal-topology");
    if (modTopo) modTopo.innerHTML = html;

    // Modal route metrics
    const metricsEl = $("#modal-route-metrics");
    if (metricsEl) {
      const lanBadge = r.lan?.ok ? `<span class="pill pill-emerald">可达 · ${r.lan.rtt_ms} ms</span>` : `<span class="pill pill-rose">不可达</span>`;
      const aliBadge = r.aliyun?.ok
        ? `<span class="pill pill-amber">就绪 · ${r.aliyun.rtt_ms} ms</span>`
        : r.managed
          ? `<span class="pill pill-rose">未就绪</span>`
          : `<span class="pill pill-cyan">由 Mac 路由接管</span>`;
      metricsEl.innerHTML = `
        <div class="route-metric-box">
          <div class="row between"><strong>通道 1 · 校园内网直连</strong>${lanBadge}</div>
          <div class="muted small mono mt-8">目标: ${esc(r.lan?.ip || "未知")}:8899 · HMAC 身份核验</div>
          <div class="muted small">优先级最高，低延迟直连，不经公网中转</div>
        </div>
        <div class="route-metric-box">
          <div class="row between"><strong>通道 2 · 阿里云反向转发</strong>${aliBadge}</div>
          <div class="muted small mono mt-8">中继: ${esc(r.aliyun?.host || "relay.example.com")} → :22899 → 手机 :8899</div>
          <div class="muted small">离校 / 跨网自动无缝切换，全程 SSH 加密</div>
        </div>
      `;
    }

    if (r.managed) {
      $$("#route-mode-group button").forEach((b) => {
        b.classList.toggle("active", b.dataset.mode === r.mode);
      });
    }
  }

  function buildTopologyHTML(r) {
    const lanActive = r.active_route === "lan";
    const aliActive = r.active_route === "aliyun";
    const lanIp = r.lan?.ip || state.latest?.network?.ips?.wlan0 || "LAN IP";
    const lanRtt = r.lan?.rtt_ms != null ? `${r.lan.rtt_ms} ms` : (r.lan?.ok ? "OK" : "离线");
    const aliRtt = r.aliyun?.rtt_ms != null ? `${r.aliyun.rtt_ms} ms` : (r.aliyun?.ok ? "OK" : (r.managed ? "待命" : "转发待命"));

    return `
      <div class="topo-lane ${lanActive ? "active-lan" : "standby"}">
        <div class="topo-node">本地端<small>${r.managed ? "Mac 路由器" : "浏览器"}</small></div>
        <div class="topo-wire"></div>
        <div class="topo-node">
          ${lanActive ? "🟢 " : ""}校园内网直连
          <small class="mono">${esc(lanIp)} · ${esc(lanRtt)}</small>
        </div>
        <div class="topo-wire"></div>
        <div class="topo-node">Honor 8<small class="mono">:8899</small></div>
      </div>
      <div class="topo-lane ${aliActive ? "active-aliyun" : "standby"}">
        <div class="topo-node">本地端<small>SSH 隧道</small></div>
        <div class="topo-wire"></div>
        <div class="topo-node">
          ${aliActive ? "🟠 " : ""}阿里云 ECS 转发
          <small class="mono">${esc(r.aliyun?.host || "Relay")} · ${esc(aliRtt)}</small>
        </div>
        <div class="topo-wire"></div>
        <div class="topo-node">Honor 8<small class="mono">frd-relay</small></div>
      </div>
    `;
  }

  /* ==================== TELEMETRY RENDERING ==================== */
  function setGauge(id, pct) {
    const el = document.getElementById(id);
    if (!el) return;
    const clamped = Math.max(0, Math.min(100, Number(pct) || 0));
    el.style.strokeDashoffset = (CIRC * (1 - clamped / 100)).toFixed(2);
  }

  function renderCoreBars(perCore) {
    const wrap = $("#cpu-core-bars");
    if (!wrap) return;
    if (!wrap.children.length) {
      let html = "";
      for (let i = 0; i < 8; i++) {
        const cls = i >= 4 ? "core-bar-col big" : "core-bar-col";
        html += `<div class="${cls}"><div class="core-bar-track"><div class="core-bar-fill" id="core-f-${i}"></div></div><span class="core-bar-idx mono">${i}</span></div>`;
      }
      wrap.innerHTML = html;
    }
    for (let i = 0; i < 8; i++) {
      const f = document.getElementById(`core-f-${i}`);
      if (f) f.style.height = `${Math.max(4, Math.min(100, perCore[i] || 0))}%`;
    }
  }

  function renderTelemetry(s) {
    state.latest = s;
    $("#stream-dot").className = "pulse-dot online";

    // Sidebar & topbar
    $("#sb-uptime").textContent = fmtDuration(s.uptime_sec);
    $("#sb-ip").textContent = s.network?.ips?.wlan0 || "--";
    $("#sb-clock").textContent = (s.beijing_time || "").slice(11) || "--:--:--";
    if (state.staticInfo) {
      $("#sb-kernel").textContent = state.staticInfo.kernel_full || "";
      $("#topbar-meta").textContent = `Kirin 950 (8核) · Mali-T880 Panfrost · ${state.staticInfo.display_resolution}`;
    }

    const bat = s.battery || {};
    const cap = bat.capacity ?? 0;
    $("#top-batt-icon").textContent = bat.external_power ? "⚡" : "🔋";
    $("#top-batt-text").textContent = `${cap}% ${bat.external_power ? "供电" : "电池"}`;

    // Overview Gauges
    setGauge("g-cpu", s.cpu.total_pct);
    $("#val-cpu").textContent = `${s.cpu.total_pct.toFixed(0)}%`;
    $("#ov-load").textContent = `Load ${s.loadavg[0].toFixed(2)}`;
    renderCoreBars(s.cpu.per_core || []);
    const c0 = s.cpu.clusters?.[0];
    const c1 = s.cpu.clusters?.[1];
    $("#cpu-cluster-meta").textContent = `A53 ${c0 ? c0.cur_mhz : "--"} / A72 ${c1 ? c1.cur_mhz : "--"} MHz`;

    setGauge("g-gpu", s.gpu.util_pct);
    $("#val-gpu").textContent = `${s.gpu.util_pct}%`;
    $("#ov-gpu-gov").textContent = s.gpu.governor || "mali_ondemand";
    $("#ov-gpu-freq").textContent = `${s.gpu.cur_mhz} / ${s.gpu.max_mhz} MHz`;
    const gpuThermal = (s.thermals || []).find((t) => t.id === "gpu");
    $("#ov-gpu-temp").textContent = gpuThermal ? `${gpuThermal.temp_c.toFixed(1)} °C` : "-- °C";

    const mem = s.memory || {};
    const zram = mem.zram || {};
    const fmtMemUnit = (mb) => (mb >= 1024 ? `${(mb / 1024).toFixed(2)}G` : `${Math.round(mb)}M`);
    setGauge("g-mem", mem.percent);
    $("#val-mem").textContent = `${mem.percent.toFixed(0)}%`;
    if (mem.swap_total_mb > 0) {
      const totG = (mem.swap_total_mb / 1024).toFixed(1);
      $("#ov-swap").textContent = zram.active ? `ZRAM ${totG}G · ${zram.algo || "LZ4"}` : `Swap ${totG}G`;
      $("#ov-mem-swap").textContent = `${fmtMemUnit(mem.swap_used_mb)} / ${totG}G`;
    } else {
      $("#ov-swap").textContent = "Swap 未启用";
      $("#ov-mem-swap").textContent = "未启用";
    }
    $("#ov-mem-used").textContent = `${Math.round(mem.used_mb)} / ${Math.round(mem.total_mb)}M`;
    $("#ov-mem-avail").textContent = `${Math.round(mem.avail_mb)}M · 缓${Math.round(mem.cached_mb)}M`;
    if ($("#ov-zram-meta")) {
      if (zram.active) {
        const limG = (zram.mem_limit_mb / 1024).toFixed(1);
        const ratioTxt = zram.ratio ? `压缩 ${zram.ratio}×` : "待命中";
        $("#ov-zram-meta").textContent = `${ratioTxt} · 实占 ${zram.mem_used_mb.toFixed(1)}M / ${limG}G 上限`;
        $("#ov-zram-pct").textContent = `${mem.swap_percent.toFixed(1)}%`;
        $("#ov-zram-fill").style.width = `${Math.min(100, mem.swap_percent)}%`;
      } else if (mem.swap_total_mb > 0) {
        $("#ov-zram-meta").textContent = `Swap ${fmtMemUnit(mem.swap_used_mb)} / ${fmtMemUnit(mem.swap_total_mb)}`;
        $("#ov-zram-pct").textContent = `${mem.swap_percent.toFixed(1)}%`;
        $("#ov-zram-fill").style.width = `${Math.min(100, mem.swap_percent)}%`;
      } else {
        $("#ov-zram-meta").textContent = "未启用 Swap / ZRAM";
        $("#ov-zram-pct").textContent = "0%";
        $("#ov-zram-fill").style.width = "0%";
      }
    }
    renderMemZramCards(mem);

    setGauge("g-bat", cap);
    $("#val-bat").textContent = `${cap}%`;
    const statusZh = {
      Charging: "充电中",
      Discharging: "放电中",
      "Not charging": "停充保电",
      Full: "已充满",
    }[bat.status] || bat.status;
    $("#ov-bat-status").textContent = statusZh;
    $("#ov-power-src").textContent = bat.external_power ? (bat.charger_type || "外接供电") : "纯电池运行";
    $("#ov-power-src").className = "pill mono " + (bat.external_power ? "pill-emerald" : "pill-rose");
    const currSign = bat.current_ma > 0 ? "+" : "";
    $("#ov-bat-vi").textContent = `${bat.voltage_v?.toFixed(2) ?? "--"}V ${currSign}${Math.round(bat.current_ma ?? 0)}mA`;
    $("#ov-bat-inw").textContent = bat.external_power ? `${bat.input_watts.toFixed(2)}W · ${(bat.vbus_mv / 1000).toFixed(1)}V` : "0W (已断电)";
    $("#ov-bat-lim").textContent = `${bat.charge_limit ? bat.charge_limit + "%" : "不限"} · ${bat.temp_c?.toFixed(1) ?? "--"}°C`;

    // Network meta strip
    const wifi = s.network?.wifi || {};
    const nk = s.network?.netkeeper || {};
    $("#overview-net-meta").innerHTML = `
      <div class="net-chip"><span class="muted">Wi-Fi SSID</span><b class="mono">${esc(wifi.ssid || "未连接")}</b></div>
      <div class="net-chip"><span class="muted">信号 / 频段</span><b class="mono cyan-text">${wifi.signal_dbm ?? "--"} dBm · ${wifi.freq_mhz ? Math.round(wifi.freq_mhz / 100) / 10 + "G" : "--"}</b></div>
      <div class="net-chip"><span class="muted">实时速率</span><b class="mono">↓${fmtBytes(s.network.rx_bps, "")} ↑${fmtBytes(s.network.tx_bps, "")}</b></div>
      <div class="net-chip"><span class="muted">校园网保活</span><b class="${nk.status === "ONLINE" ? "emerald-text" : "amber-text"}">${esc(nk.status || "--")}</b></div>
    `;

    // Overview chart subtitles
    $("#ov-net-rate").textContent = `下行 ${fmtBytes(s.network.rx_bps)} · 上行 ${fmtBytes(s.network.tx_bps)} · 磁盘 ${fmtBytes(s.disk_io.read_bps + s.disk_io.write_bps)}`;
    const socT = (s.thermals || []).find((t) => t.id === "soc_thermal")?.temp_c;
    $("#ov-temp-summary").textContent = `SoC ${socT?.toFixed(1) ?? "--"} °C · GPU ${gpuThermal?.temp_c?.toFixed(1) ?? "--"} °C · 电池 ${bat.temp_c?.toFixed(1) ?? "--"} °C`;

    // Thermal Heatmap
    $("#thermal-grid").innerHTML = (s.thermals || [])
      .map((t) => {
        const cls = t.temp_c >= 55 ? "fire" : t.temp_c >= 43 ? "hot" : t.temp_c >= 35 ? "warm" : "cool";
        return `<div class="thermal-tile ${cls}"><div class="t-name">${esc(t.label)}</div><div class="t-val mono">${t.temp_c.toFixed(1)}°C</div></div>`;
      })
      .join("");

    $("#cooling-strip").innerHTML = (s.cooling || [])
      .map((c) => {
        const pct = c.max ? Math.round((100 * c.cur) / c.max) : 0;
        return `<div class="cooling-item"><div class="row between"><span class="muted">${esc(c.label)}</span><strong class="mono">${c.cur}/${c.max}</strong></div><div class="progress-mini"><div style="width:${pct}%"></div></div></div>`;
      })
      .join("");

    // Core Health Grid
    const coreNames = {
      "frd-aliyun-relay.service": "阿里云反向中继",
      "frd-campus-netkeeper.timer": "校园网认证保活",
      "frd-charge-limit.service": "充电上限保护",
      "frd-zram.service": "ZRAM 4G 压缩交换",
      "frd-touch-boost.service": "触控升频引擎",
      "frd-power-key-display.service": "电源键黑屏自愈",
      "frd-native-standard15.service": "GNOME 硬件桌面",
      "frd-desktop-audio.service": "PipeWire 音频",
      "claude-window.service": "Claude 定时面板",
      "bluetooth.service": "蓝牙协议栈",
      "ssh.service": "SSH 远程服务",
    };
    const ch = s.core_health || {};
    const desktopOptional = new Set(["frd-native-standard15.service", "frd-desktop-audio.service"]);
    const activeCnt = Object.values(ch).filter((v) => v === "active").length;
    $("#nav-svc-count").textContent = `${activeCnt}/${Object.keys(ch).length || 11}`;
    $("#core-health-grid").innerHTML = Object.entries(coreNames)
      .map(([unit, label]) => {
        const st = ch[unit] || "--";
        let dotCls = "bad";
        let stText = st;
        if (st === "active") {
          dotCls = "ok";
        } else if (st === "activating" || st === "deactivating") {
          dotCls = "warn";
        } else if (st === "inactive" && desktopOptional.has(unit)) {
          dotCls = "idle";
          stText = "省电休眠";
        }
        return `<div class="health-item"><span>${esc(label)}</span><span class="row gap-6 mono small"><span class="dot-sm ${dotCls}"></span>${esc(stText)}</span></div>`;
      })
      .join("");

    // Claude window mini banner
    const cw = s.claude_window || {};
    $("#claude-window-banner").innerHTML = `
      <div><strong>Claude Window 守护</strong> <span class="muted">· 模型 ${esc(cw.model || "--")} · 自动保活 ${cw.enabled ? "已开启" : "待命"}</span></div>
      <span class="mono small muted">${cw.last_log ? esc(cw.last_log.message) : "监听 :17841"}</span>
    `;

    // Quick Hardware Controls sync
    const dpmsOn = s.display?.dpms === "On";
    const desktopState = s.desktop?.state || (ch["frd-native-standard15.service"] === "active" ? "active" : "inactive");
    const desktopActive = desktopState === "active";
    $("#quick-dpms-state").textContent = !desktopActive
      ? (desktopState === "activating" ? "GNOME 桌面启动中..." : desktopState === "deactivating" ? "正在停止桌面..." : "省电无头模式")
      : `屏幕 ${dpmsOn ? "亮屏中" : "已熄屏"} · 亮度 ${s.display?.percent ?? 0}%`;
    const btnHeadless = $("#qa-mode-headless");
    const btnDesktop = $("#qa-mode-desktop");
    if (btnHeadless && btnDesktop) {
      btnHeadless.classList.toggle("active", desktopState === "inactive");
      btnHeadless.classList.toggle("pending", desktopState === "deactivating");
      btnHeadless.textContent = desktopState === "deactivating" ? "🧊 停止中..." : "🧊 省电无头";
      btnDesktop.classList.toggle("active", desktopState === "active");
      btnDesktop.classList.toggle("pending", desktopState === "activating");
      btnDesktop.textContent = desktopState === "activating" ? "🖥 启动中..." : "🖥 GNOME 桌面";
    }
    const torchLvl = s.hardware?.torch?.level || 0;
    $("#qa-torch-lbl").textContent = torchLvl > 0 ? `闪光灯 ${torchLvl}档` : "闪光灯 关";
    $("#qa-torch").classList.toggle("lit", torchLvl > 0);
    if (!state.dragging.has("qa-brightness")) {
      $("#qa-brightness").value = s.display?.percent ?? 30;
      $("#qa-brightness-val").textContent = `${s.display?.percent ?? 0}%`;
    }
    $$("#qa-limit-chips button").forEach((b) => {
      const lim = bat.charge_limit === 0 ? "off" : String(bat.charge_limit);
      b.classList.toggle("active", b.dataset.limit === lim);
    });

    // Hardware Lab Digital Twin sync
    syncHardwareLab(s);
    // Power Tab live fields sync
    syncPowerLive(s);
    // Storage cards sync
    renderStorageCards(s.storage || []);

    // Push into rolling history & redraw charts
    const socTVal = socT ?? null;
    const gpuTVal = gpuThermal?.temp_c ?? null;
    state.history.push({
      ts: s.ts,
      cpu: s.cpu.total_pct,
      gpu: s.gpu.util_pct,
      mem: s.memory.percent,
      rx: s.network.rx_bps,
      tx: s.network.tx_bps,
      dr: s.disk_io.read_bps,
      dw: s.disk_io.write_bps,
      soc_t: socTVal,
      gpu_t: gpuTVal,
      bat_t: bat.temp_c ?? null,
    });
    if (state.history.length > 300) state.history.shift();
    if (state.activeTab === "overview") drawAllCharts();
  }

  function syncHardwareLab(s) {
    const dpmsOn = s.display?.dpms === "On";
    const scr = $("#twin-screen");
    scr.classList.toggle("off", !dpmsOn);
    if (dpmsOn) {
      const br = 0.45 + 0.55 * ((s.display?.percent ?? 50) / 100);
      scr.style.filter = `brightness(${br.toFixed(2)})`;
    } else {
      scr.style.filter = "";
    }
    $("#twin-clock").textContent = (s.beijing_time || "").slice(11, 16) || "--:--";
    $("#twin-bat").textContent = `${s.battery?.external_power ? "⚡ " : ""}${s.battery?.capacity ?? "--"}%`;
    const twinDesktopState = s.desktop?.state || (s.core_health?.["frd-native-standard15.service"] === "active" ? "active" : "inactive");
    $("#twin-sub").textContent = twinDesktopState !== "active"
      ? (twinDesktopState === "activating" ? "正在启动 GNOME 桌面..." : "省电无头模式 · 桌面已休眠")
      : dpmsOn
        ? `GNOME Wayland · 亮度 ${s.display?.percent ?? 0}%`
        : "DPMS Off · 熄屏休眠";
    $("#twin-cpu-pill").textContent = `CPU ${Math.round(s.cpu.total_pct)}%`;
    $("#twin-gpu-pill").textContent = `GPU ${s.gpu.cur_mhz}MHz`;

    const led = s.hardware?.led || {};
    const ledDot = $("#twin-led");
    const r = led.red || 0, g = led.green || 0, b = led.blue || 0;
    if (r + g + b > 0) {
      ledDot.style.background = `rgb(${r},${g},${b})`;
      ledDot.style.boxShadow = `0 0 14px rgb(${r},${g},${b})`;
    } else {
      ledDot.style.background = "#1e293b";
      ledDot.style.boxShadow = "none";
    }
    $("#hw-led-state").textContent = (led.mode || "off").toUpperCase();
    $$("#led-mode-buttons button").forEach((btn) => btn.classList.toggle("active", btn.dataset.mode === (led.mode || "off")));

    const torchLvl = s.hardware?.torch?.level || 0;
    $("#twin-torch-beam").style.opacity = torchLvl > 0 ? (0.25 + (torchLvl / 9) * 0.75).toFixed(2) : "0";
    $("#hw-torch-val").textContent = `${torchLvl} / ${s.hardware?.torch?.max || 9}`;
    if (!state.dragging.has("hw-torch-slider")) $("#hw-torch-slider").value = torchLvl;

    $("#hw-bl-val").textContent = `${s.display?.percent ?? 0}%`;
    if (!state.dragging.has("hw-bl-slider")) $("#hw-bl-slider").value = s.display?.percent ?? 0;

    const aud = s.hardware?.audio || {};
    $("#hw-vol-val").textContent = aud.available ? `${aud.volume}%${aud.muted ? " (静音)" : ""}` : "未就绪";
    $("#hw-btn-mute").textContent = aud.muted ? "取消静音" : "静音";
    if (!state.dragging.has("hw-vol-slider") && aud.volume != null) $("#hw-vol-slider").value = aud.volume;

    const bt = s.hardware?.bluetooth || {};
    $("#hw-bt-badge").textContent = bt.powered
      ? `BT 开启 (${(bt.connected_devices || []).length} 已连)`
      : "BT 关闭";
  }

  function syncPowerLive(s) {
    const b = s.battery || {};
    $("#pw-mains").textContent = b.external_power ? "🟢 外接供电正常" : "🔴 断电 / 电池供电";
    $("#pw-vbus").textContent = `Vbus ${b.vbus_mv ?? 0} mV · Ibus ${b.ibus_ma ?? 0} mA (${b.input_watts?.toFixed(2) ?? 0} W)`;
    $("#pw-limit-now").textContent = b.charge_limit ? `${b.charge_limit}%` : "未限制";
    $("#pw-limit-hyst").textContent = b.charge_limit
      ? `高于 ${b.charge_limit}% 停充，低于 ${Math.max(10, b.charge_limit - (b.charge_hysteresis || 10))}% 复充`
      : "原厂 100% 充满策略";
    $("#pw-bat-health").textContent = b.health_pct ? `健康度 ${b.health_pct}% (${b.charge_full_mah}/${b.charge_design_mah} mAh)` : b.health || "Good";

    const kv = [
      ["电池电量", `${b.capacity ?? "--"}% (${b.status})`],
      ["电芯电压", `${b.voltage_v?.toFixed(3) ?? "--"} V`],
      ["系统供电电压", `${b.voltage_sys_v?.toFixed(3) ?? "--"} V`],
      ["电池净电流", `${b.current_ma > 0 ? "+" : ""}${b.current_ma ?? "--"} mA`],
      ["USB-C Vbus / Ibus", `${b.vbus_mv ?? 0} mV / ${b.ibus_ma ?? 0} mA`],
      ["充电协议类型", b.charger_type || "--"],
      ["电池温度", `${b.temp_c?.toFixed(1) ?? "--"} °C`],
      ["设计 / 满充容量", `${b.charge_design_mah ?? "--"} / ${b.charge_full_mah ?? "--"} mAh`],
    ];
    $("#charger-deep-kv").innerHTML = kv
      .map(([k, v]) => `<div class="kv-item"><span class="muted">${esc(k)}</span><strong class="mono">${esc(v)}</strong></div>`)
      .join("");
  }

  /* ==================== LIVE ROLLING CANVAS CHARTS ==================== */
  function setupCanvas(canvas) {
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    canvas.width = Math.round(rect.width * dpr);
    canvas.height = Math.round(rect.height * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: rect.width, h: rect.height };
  }

  function drawLineSeries(canvasId, series, opts = {}) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    const info = setupCanvas(canvas);
    if (!info) return;
    const { ctx, w, h } = info;
    const pad = { l: 38, r: 10, t: 10, b: 18 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    const pts = state.history.slice(-120);
    let maxVal = opts.maxVal || 100;
    let minVal = opts.minVal || 0;
    if (opts.autoMax) {
      let peak = 1;
      for (const s of series) {
        for (const p of pts) {
          const v = s.get(p);
          if (v != null && v > peak) peak = v;
        }
      }
      maxVal = peak * 1.18;
    }

    ctx.clearRect(0, 0, w, h);
    // Grid lines
    ctx.strokeStyle = "rgba(148,163,184,0.14)";
    ctx.lineWidth = 1;
    ctx.fillStyle = cssVar("--muted") || "#8ea1be";
    ctx.font = "10px ui-monospace, Menlo, monospace";
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const y = pad.t + (ph * i) / 4;
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(w - pad.r, y);
      ctx.stroke();
      const val = maxVal - ((maxVal - minVal) * i) / 4;
      const lbl = opts.formatY ? opts.formatY(val) : `${Math.round(val)}${opts.unit || ""}`;
      ctx.fillText(lbl, pad.l - 5, y + 3);
    }

    if (pts.length < 2) return;
    const xAt = (idx) => pad.l + (idx / Math.max(1, pts.length - 1)) * pw;
    const yAt = (v) => pad.t + ph - ((Math.max(minVal, Math.min(maxVal, v)) - minVal) / Math.max(1e-6, maxVal - minVal)) * ph;

    for (const s of series) {
      const color = cssVar(s.colorVar) || s.colorVar;
      ctx.beginPath();
      let started = false;
      let firstX = pad.l, lastX = pad.l;
      pts.forEach((p, idx) => {
        const v = s.get(p);
        if (v == null) return;
        const x = xAt(idx), y = yAt(v);
        if (!started) {
          ctx.moveTo(x, y);
          firstX = x;
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
        lastX = x;
      });
      if (!started) continue;
      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.lineJoin = "round";
      ctx.stroke();

      if (s.fill) {
        ctx.lineTo(lastX, pad.t + ph);
        ctx.lineTo(firstX, pad.t + ph);
        ctx.closePath();
        const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph);
        grad.addColorStop(0, color + "44");
        grad.addColorStop(1, color + "02");
        ctx.fillStyle = grad;
        ctx.fill();
      }
    }
  }

  function drawAllCharts() {
    drawLineSeries("chart-compute", [
      { colorVar: "--emerald", fill: false, get: (p) => p.mem },
      { colorVar: "--violet", fill: true, get: (p) => p.gpu },
      { colorVar: "--cyan", fill: true, get: (p) => p.cpu },
    ], { minVal: 0, maxVal: 100, unit: "%" });

    drawLineSeries("chart-io", [
      { colorVar: "--rose", fill: false, get: (p) => (p.dr || 0) + (p.dw || 0) },
      { colorVar: "--amber", fill: true, get: (p) => p.tx || 0 },
      { colorVar: "--cyan", fill: true, get: (p) => p.rx || 0 },
    ], {
      minVal: 0,
      autoMax: true,
      formatY: (v) => (v >= 1024 ** 2 ? (v / 1024 ** 2).toFixed(1) + "M" : v >= 1024 ? Math.round(v / 1024) + "K" : Math.round(v) + "B"),
    });

    drawLineSeries("chart-thermal", [
      { colorVar: "--amber", fill: false, get: (p) => p.bat_t },
      { colorVar: "--violet", fill: false, get: (p) => p.gpu_t },
      { colorVar: "--rose", fill: true, get: (p) => p.soc_t },
    ], { minVal: 20, maxVal: 70, unit: "°" });
  }

  /* ==================== POWER & OUTAGE MULTI-DAY CHART ==================== */
  async function loadPowerHistory(days) {
    state.powerDays = days;
    $$("#power-days-group button").forEach((b) => b.classList.toggle("active", Number(b.dataset.days) === days));
    const titleEl = $("#pw-outage-title");
    if (titleEl) titleEl.textContent = days === 1 ? "近 24 小时宿舍停电次数" : `近 ${days} 天宿舍停电次数`;
    try {
      const data = await api(`/api/power/history?days=${days}`);
      state.powerData = data;
      $("#pw-outage-count").textContent = `${data.stats.outage_count} 次`;
      $("#pw-outage-total").textContent = `累计断电 ${fmtDuration(data.stats.total_outage_sec)}`;
      $("#pw-min-bat").textContent = `${Math.round(data.stats.min_battery)}%`;

      const tbody = $("#outage-table-body");
      if (!data.outages.length) {
        tbody.innerHTML = `<tr><td colspan="5" class="muted center">近 ${days} 天内未检测到外接电源断开记录</td></tr>`;
      } else {
        tbody.innerHTML = data.outages
          .slice()
          .reverse()
          .map((o) => `
            <tr>
              <td class="mono">${esc(o.date)}</td>
              <td class="mono rose-text">${esc(o.start_str)}</td>
              <td class="mono ${o.ongoing ? "amber-text" : "emerald-text"}">${esc(o.end_str)}</td>
              <td class="mono">${esc(fmtDuration(o.duration_sec))}</td>
              <td class="mono"><strong>${o.min_pct != null ? Math.round(o.min_pct) + "%" : "--"}</strong></td>
            </tr>
          `)
          .join("");
      }
      requestAnimationFrame(drawPowerHistoryChart);
    } catch (err) {
      toast("加载电量历史失败: " + err.message, true);
    }
  }

  function drawPowerHistoryChart() {
    const data = state.powerData;
    const canvas = $("#chart-power-history");
    if (!data || !canvas) return;
    const info = setupCanvas(canvas);
    if (!info) return;
    const { ctx, w, h } = info;
    const pad = { l: 42, r: 44, t: 18, b: 30 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;

    const samples = data.samples || [];
    if (samples.length < 2) return;
    const tMin = samples[0][0];
    const tMax = samples[samples.length - 1][0];
    const span = Math.max(60, tMax - tMin);
    const xAt = (ts) => pad.l + ((ts - tMin) / span) * pw;
    const yAt = (pct) => pad.t + ph - (Math.max(0, Math.min(100, pct)) / 100) * ph;

    ctx.clearRect(0, 0, w, h);

    // Outage shaded bands
    for (const o of data.outages || []) {
      const x1 = Math.max(pad.l, xAt(o.start));
      const x2 = Math.min(w - pad.r, xAt(o.end));
      if (x2 > x1) {
        ctx.fillStyle = "rgba(244, 63, 94, 0.18)";
        ctx.fillRect(x1, pad.t, Math.max(2, x2 - x1), ph);
        ctx.strokeStyle = "rgba(244, 63, 94, 0.55)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(x1, pad.t);
        ctx.lineTo(x1, pad.t + ph);
        ctx.stroke();
      }
    }

    // Y Grid
    ctx.strokeStyle = "rgba(148,163,184,0.14)";
    ctx.lineWidth = 1;
    ctx.fillStyle = cssVar("--muted") || "#8ea1be";
    ctx.font = "11px ui-monospace, Menlo, monospace";
    ctx.textAlign = "right";
    for (const pct of [0, 20, 40, 60, 80, 100]) {
      const y = yAt(pct);
      ctx.beginPath();
      ctx.moveTo(pad.l, y);
      ctx.lineTo(w - pad.r, y);
      ctx.stroke();
      ctx.fillText(`${pct}%`, pad.l - 6, y + 4);
    }

    // X Ticks (Beijing time)
    const fmtTick = new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    });
    ctx.textAlign = "center";
    const tickCount = Math.min(7, Math.max(3, Math.floor(pw / 115)));
    for (let i = 0; i <= tickCount; i++) {
      const ts = tMin + (span * i) / tickCount;
      const x = xAt(ts);
      ctx.beginPath();
      ctx.moveTo(x, pad.t);
      ctx.lineTo(x, pad.t + ph);
      ctx.strokeStyle = "rgba(148,163,184,0.08)";
      ctx.stroke();
      ctx.fillText(fmtTick.format(new Date(ts * 1000)), x, h - 9);
    }

    // Charge Limit Reference Line
    if (data.charge_limit > 0) {
      const yLim = yAt(data.charge_limit);
      ctx.save();
      ctx.setLineDash([5, 5]);
      ctx.strokeStyle = cssVar("--emerald") || "#10b981";
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.moveTo(pad.l, yLim);
      ctx.lineTo(w - pad.r, yLim);
      ctx.stroke();
      ctx.restore();
      ctx.fillStyle = cssVar("--emerald") || "#10b981";
      ctx.textAlign = "right";
      ctx.fillText(`充电上限 ${data.charge_limit}%`, w - pad.r - 4, yLim - 5);
    }

    // Battery Curve
    const cyan = cssVar("--cyan") || "#22d3ee";
    ctx.beginPath();
    samples.forEach((pt, idx) => {
      const x = xAt(pt[0]), y = yAt(pt[1]);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.strokeStyle = cyan;
    ctx.lineWidth = 2.4;
    ctx.lineJoin = "round";
    ctx.stroke();

    // Fill area
    ctx.lineTo(xAt(samples[samples.length - 1][0]), pad.t + ph);
    ctx.lineTo(xAt(samples[0][0]), pad.t + ph);
    ctx.closePath();
    const grad = ctx.createLinearGradient(0, pad.t, 0, pad.t + ph);
    grad.addColorStop(0, cyan + "44");
    grad.addColorStop(1, cyan + "03");
    ctx.fillStyle = grad;
    ctx.fill();

    // Outage minimum markers
    for (const o of data.outages || []) {
      if (o.min_pct == null) continue;
      const midTs = (o.start + o.end) / 2;
      const mx = xAt(midTs), my = yAt(o.min_pct);
      ctx.fillStyle = cssVar("--rose") || "#f43f5e";
      ctx.beginPath();
      ctx.arc(mx, my, 4, 0, Math.PI * 2);
      ctx.fill();
      ctx.font = "bold 11px ui-monospace, Menlo, monospace";
      ctx.textAlign = "center";
      ctx.fillText(`${Math.round(o.min_pct)}%`, mx, Math.max(pad.t + 12, my - 8));
    }

    // Save mapped points for hover tooltip
    state.powerHoverPoints = samples.map((pt) => ({ ts: pt[0], pct: pt[1], st: pt[2], x: xAt(pt[0]), y: yAt(pt[1]) }));
  }

  function initPowerTooltip() {
    const canvas = $("#chart-power-history");
    const tip = $("#power-tooltip");
    const fmtFull = new Intl.DateTimeFormat("zh-CN", {
      timeZone: "Asia/Shanghai",
      month: "numeric",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hourCycle: "h23",
    });
    canvas.addEventListener("mousemove", (ev) => {
      if (!state.powerHoverPoints.length) return;
      const rect = canvas.getBoundingClientRect();
      const mx = ev.clientX - rect.left;
      let best = state.powerHoverPoints[0];
      let bestD = Math.abs(mx - best.x);
      for (const p of state.powerHoverPoints) {
        const d = Math.abs(mx - p.x);
        if (d < bestD) { best = p; bestD = d; }
      }
      tip.classList.remove("hidden");
      tip.innerHTML = `<div class="mono">${fmtFull.format(new Date(best.ts * 1000))}</div><div>电量: <strong class="cyan-text mono">${best.pct}%</strong> · <span class="muted">${esc(best.st)}</span></div>`;
      tip.style.left = Math.min(rect.width - 180, Math.max(10, best.x + 12)) + "px";
      tip.style.top = Math.max(8, best.y - 46) + "px";
    });
    canvas.addEventListener("mouseleave", () => tip.classList.add("hidden"));
  }

  /* ==================== SERVICES, PROCESSES, STORAGE, FILES, LOGS ==================== */
  async function loadServices() {
    try {
      state.servicesData = await api("/api/services");
      renderServices();
    } catch (err) {
      toast("加载服务失败: " + err.message, true);
    }
  }

  function renderServices() {
    const q = state.svcSearch.toLowerCase();
    const list = (state.servicesData.services || []).filter((s) => {
      if (state.svcFilter !== "all" && s.category !== state.svcFilter) return false;
      if (q && !s.unit.toLowerCase().includes(q) && !(s.title_zh || "").toLowerCase().includes(q)) return false;
      return true;
    });
    $("#services-table-body").innerHTML = list.length
      ? list
          .map((s) => {
            const stCls = s.active === "active" ? "pill-emerald" : s.active === "failed" ? "pill-rose" : "pill-amber";
            const catTag = s.category === "core" ? `<span class="pill pill-cyan">FRD</span> ` : "";
            const stopBtn = s.protected
              ? `<button class="btn btn-ghost xs" disabled title="核心远程保护服务禁止停止">受保护</button>`
              : s.active === "active"
                ? `<button class="btn btn-rose xs" data-svc-act="stop" data-unit="${esc(s.unit)}">停止</button>`
                : `<button class="btn btn-cyan xs" data-svc-act="start" data-unit="${esc(s.unit)}">启动</button>`;
            return `
              <tr>
                <td class="mono">${catTag}<strong>${esc(s.unit)}</strong></td>
                <td>${esc(s.title_zh)}</td>
                <td><span class="pill ${stCls} mono">${esc(s.active)}/${esc(s.sub)}</span></td>
                <td class="mono small">${s.pid ? `PID ${s.pid}` : "-"} ${s.mem_mb != null ? `· ${s.mem_mb} MB` : ""}</td>
                <td>
                  <div class="row gap-6">
                    ${stopBtn}
                    <button class="btn btn-ghost xs" data-svc-act="restart" data-unit="${esc(s.unit)}">重启</button>
                    <button class="btn btn-ghost xs" data-svc-log="${esc(s.unit)}">日志</button>
                  </div>
                </td>
              </tr>
            `;
          })
          .join("")
      : `<tr><td colspan="5" class="muted center">无匹配服务</td></tr>`;

    $("#timers-table-body").innerHTML = (state.servicesData.timers || [])
      .map((t) => `
        <tr>
          <td class="mono"><strong>${esc(t.unit)}</strong></td>
          <td class="mono small">${esc(t.activates)} <span class="muted">(${esc(t.title_zh)})</span></td>
          <td class="mono small">${esc(t.last_str)}</td>
          <td class="mono small cyan-text">${esc(t.next_str)}</td>
        </tr>
      `)
      .join("");
  }

  async function openUnitLogs(unit) {
    state.modalUnit = unit;
    $("#logs-modal-title").textContent = unit;
    $("#logs-modal-body").textContent = "正在拉取最新日志...";
    $("#logs-modal").classList.remove("hidden");
    try {
      const data = await api(`/api/services/logs?unit=${encodeURIComponent(unit)}&lines=120`);
      const lines = (data.entries || []).map((e) => `[${e.time}] ${e.msg}`);
      $("#logs-modal-body").textContent = lines.length ? lines.join("\n") : "(暂无日志记录)";
    } catch (err) {
      $("#logs-modal-body").textContent = "加载失败: " + err.message;
    }
  }

  function renderMemZramCards(mem) {
    const el = $("#mem-zram-cards");
    if (!el || !mem) return;
    const z = mem.zram || {};
    const badge = $("#mem-detail-badge");
    if (badge) {
      badge.textContent = z.active
        ? `ZRAM ${(z.disksize_mb / 1024).toFixed(1)}G · ${z.algo} · ${z.streams}流`
        : mem.swap_total_mb > 0
          ? `Swap ${(mem.swap_total_mb / 1024).toFixed(1)}G`
          : "Swap 未启用";
    }
    const swapPct = mem.swap_percent || 0;
    const physPct = z.mem_limit_mb > 0 ? Math.min(100, (100 * (z.mem_used_mb || 0)) / z.mem_limit_mb) : 0;
    const zramCard = z.active
      ? `
        <div class="storage-card">
          <div class="row between"><strong>ZRAM 逻辑交换池</strong><span class="mono small cyan-text">/dev/zram0 (${esc(z.algo)})</span></div>
          <div class="storage-bar"><div class="${swapPct >= 80 ? "warn" : ""}" style="width:${Math.max(1, swapPct)}%"></div></div>
          <div class="row between mono small muted">
            <span>已用 ${mem.swap_used_mb.toFixed(1)} / ${(mem.swap_total_mb / 1024).toFixed(1)} GB</span>
            <strong>${swapPct.toFixed(1)}% · 剩 ${((mem.swap_total_mb - mem.swap_used_mb) / 1024).toFixed(2)} GB</strong>
          </div>
        </div>
        <div class="storage-card">
          <div class="row between"><strong>ZRAM 物理内存占用</strong><span class="mono small violet-text">${z.ratio ? `压缩比 ${z.ratio}×` : "待命中"}</span></div>
          <div class="storage-bar"><div class="${physPct >= 80 ? "warn" : ""}" style="width:${Math.max(1, physPct)}%"></div></div>
          <div class="row between mono small muted">
            <span>实占 ${z.mem_used_mb.toFixed(1)} MB · 峰值 ${z.mem_peak_mb.toFixed(1)} MB</span>
            <strong>上限 ${(z.mem_limit_mb / 1024).toFixed(1)} GB</strong>
          </div>
        </div>
      `
      : `
        <div class="storage-card">
          <div class="row between"><strong>Swap 交换空间</strong><span class="mono small muted">${mem.swap_total_mb > 0 ? "已启用" : "未启用"}</span></div>
          <div class="storage-bar"><div style="width:${swapPct}%"></div></div>
          <div class="row between mono small muted">
            <span>已用 ${mem.swap_used_mb.toFixed(1)} / ${mem.swap_total_mb.toFixed(1)} MB</span>
            <strong>${swapPct.toFixed(1)}%</strong>
          </div>
        </div>
      `;

    el.innerHTML = `
      <div class="storage-card">
        <div class="row between"><strong>物理内存 (RAM)</strong><span class="mono small emerald-text">${(mem.total_mb / 1024).toFixed(2)} GB</span></div>
        <div class="storage-bar"><div class="${mem.percent >= 85 ? "warn" : ""}" style="width:${mem.percent}%"></div></div>
        <div class="row between mono small muted">
          <span>已用 ${(mem.used_mb / 1024).toFixed(2)} GB · 缓存 ${Math.round(mem.cached_mb)} MB</span>
          <strong>${mem.percent.toFixed(1)}% · 剩 ${(mem.avail_mb / 1024).toFixed(2)} GB</strong>
        </div>
      </div>
      ${zramCard}
    `;
  }

  function renderStorageCards(storage) {
    const el = $("#storage-cards");
    if (!el || !storage.length) return;
    el.innerHTML = storage
      .map((d) => `
        <div class="storage-card">
          <div class="row between"><strong>${esc(d.label)}</strong><span class="mono small cyan-text">${esc(d.mount)}</span></div>
          <div class="storage-bar"><div class="${d.percent >= 85 ? "warn" : ""}" style="width:${d.percent}%"></div></div>
          <div class="row between mono small muted">
            <span>已用 ${d.used_gb} / ${d.total_gb} GB</span>
            <strong>${d.percent}% · 剩 ${d.avail_gb} GB</strong>
          </div>
        </div>
      `)
      .join("");
  }

  async function loadProcesses() {
    try {
      const data = await api(`/api/processes?sort=${state.procSort}`);
      state.processes = data.processes || [];
      renderProcesses();
    } catch (err) {
      toast("加载进程失败: " + err.message, true);
    }
  }

  function renderProcesses() {
    const q = state.procSearch.toLowerCase();
    const rows = state.processes.filter(
      (p) => !q || p.name.toLowerCase().includes(q) || p.cmdline.toLowerCase().includes(q) || String(p.pid).includes(q)
    );
    $("#proc-table-body").innerHTML = rows
      .map((p) => `
        <tr>
          <td class="mono">${p.pid}</td>
          <td title="${esc(p.cmdline)}"><strong>${esc(p.name)}</strong><div class="muted small mono" style="max-width:130px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.cmdline)}</div></td>
          <td class="mono small">${esc(p.user)}</td>
          <td class="mono ${p.cpu_pct >= 20 ? "rose-text" : "cyan-text"}">${p.cpu_pct.toFixed(1)}%</td>
          <td class="mono">${p.rss_mb.toFixed(1)} MB</td>
          <td><button class="btn btn-rose xs" data-kill-pid="${p.pid}" data-kill-name="${esc(p.name)}">终止</button></td>
        </tr>
      `)
      .join("");
  }

  async function loadFiles(dirPath) {
    try {
      const data = await api(`/api/files/list?path=${encodeURIComponent(dirPath)}`);
      state.curDir = data.path;
      $("#file-cur-path").textContent = data.path;
      let html = "";
      if (data.parent) {
        html += `<tr><td colspan="4"><button class="btn btn-ghost xs" data-open-dir="${esc(data.parent)}">⬆ 返回上级 (${esc(data.parent)})</button></td></tr>`;
      }
      for (const item of data.items || []) {
        const ico = item.is_dir ? "📁" : "📄";
        const action = item.is_dir
          ? `<button class="btn btn-ghost xs" data-open-dir="${esc(item.path)}">打开</button>`
          : `<div class="row gap-6"><button class="btn btn-cyan xs" data-read-file="${esc(item.path)}">预览</button><a class="btn btn-ghost xs" href="/api/files/download?path=${encodeURIComponent(item.path)}" download>下载</a></div>`;
        html += `
          <tr>
            <td class="mono small">${ico} ${esc(item.name)}</td>
            <td class="mono small muted">${item.is_dir ? "-" : fmtSize(item.size)}</td>
            <td class="mono small muted">${esc(item.mode)}</td>
            <td>${action}</td>
          </tr>
        `;
      }
      $("#file-table-body").innerHTML = html;
    } catch (err) {
      toast("读取目录失败: " + err.message, true);
    }
  }

  async function previewFile(filePath) {
    $("#file-modal-title").textContent = filePath.split("/").pop();
    $("#file-modal-sub").textContent = filePath;
    $("#file-modal-download").href = `/api/files/download?path=${encodeURIComponent(filePath)}`;
    $("#file-modal-body").textContent = "读取中...";
    $("#file-modal").classList.remove("hidden");
    try {
      const data = await api(`/api/files/read?path=${encodeURIComponent(filePath)}`);
      $("#file-modal-body").textContent = data.content + (data.truncated ? "\n\n... [文件超过 256KB，已截断，请点击右上角下载完整文件]" : "");
    } catch (err) {
      $("#file-modal-body").textContent = "无法预览: " + err.message;
    }
  }

  async function loadGpuResidency() {
    try {
      const data = await api("/api/gpu/residency");
      $("#gpu-residency-bars").innerHTML = (data.rows || [])
        .map((r) => `
          <div class="res-row mono">
            <span>${r.mhz} MHz</span>
            <div class="res-track"><div class="res-fill" style="width:${Math.max(1, r.pct)}%"></div></div>
            <span style="text-align:right">${r.pct.toFixed(1)}%</span>
          </div>
        `)
        .join("");
    } catch (_) {}
  }

  async function loadLogs() {
    const unit = $("#log-unit-select").value;
    const q = $("#log-query-input").value;
    try {
      const data = await api(`/api/logs?unit=${encodeURIComponent(unit)}&lines=150&q=${encodeURIComponent(q)}`);
      const box = $("#journal-stream");
      box.innerHTML = (data.entries || [])
        .map((e) => {
          const pCls = e.prio <= 3 ? "prio-err" : e.prio === 4 ? "prio-warn" : "";
          return `<div class="j-line ${pCls}"><span class="j-time">${esc(e.time)}</span><span class="j-unit">${esc(e.unit)}</span><span class="j-msg">${esc(e.msg)}</span></div>`;
        })
        .join("") || `<div class="muted">没有符合条件的日志条目</div>`;
      box.scrollTop = box.scrollHeight;
    } catch (err) {
      toast("拉取日志失败: " + err.message, true);
    }
  }

  /* ==================== INTERACTIVE XTERM.JS PTY TERMINAL ==================== */
  const TERM_THEMES = {
    obsidian: {
      background: "#060a14",
      foreground: "#e2e8f0",
      cursor: "#22d3ee",
      cursorAccent: "#060a14",
      selectionBackground: "rgba(34, 211, 238, 0.28)",
      black: "#0f172a", red: "#fb7185", green: "#34d399", yellow: "#fbbf24",
      blue: "#38bdf8", magenta: "#c084fc", cyan: "#22d3ee", white: "#e2e8f0",
      brightBlack: "#64748b", brightRed: "#fda4af", brightGreen: "#6ee7b7", brightYellow: "#fde047",
      brightBlue: "#7dd3fc", brightMagenta: "#d8b4fe", brightCyan: "#67e8f9", brightWhite: "#ffffff",
    },
    cyber: {
      background: "#090418",
      foreground: "#f5e9ff",
      cursor: "#00f5ff",
      cursorAccent: "#090418",
      selectionBackground: "rgba(255, 46, 99, 0.32)",
      black: "#180a2e", red: "#ff2e63", green: "#2ee59d", yellow: "#ffb703",
      blue: "#38bdf8", magenta: "#e879f9", cyan: "#00f5ff", white: "#f5e9ff",
      brightBlack: "#8b6fb0", brightRed: "#ff6b93", brightGreen: "#6ee7b7", brightYellow: "#fde047",
      brightBlue: "#7dd3fc", brightMagenta: "#f0abfc", brightCyan: "#67e8f9", brightWhite: "#ffffff",
    },
    matrix: {
      background: "#030a06",
      foreground: "#d1fae5",
      cursor: "#22c55e",
      cursorAccent: "#030a06",
      selectionBackground: "rgba(34, 197, 94, 0.3)",
      black: "#052e16", red: "#fb7185", green: "#22c55e", yellow: "#eab308",
      blue: "#2dd4bf", magenta: "#34d399", cyan: "#5eead4", white: "#dcfce7",
      brightBlack: "#4d7c5f", brightRed: "#fda4af", brightGreen: "#4ade80", brightYellow: "#fde047",
      brightBlue: "#5eead4", brightMagenta: "#6ee7b7", brightCyan: "#99f6e4", brightWhite: "#ffffff",
    },
    porcelain: {
      background: "#f8fafc",
      foreground: "#0f172a",
      cursor: "#0284c7",
      cursorAccent: "#ffffff",
      selectionBackground: "rgba(2, 132, 199, 0.22)",
      black: "#1e293b", red: "#dc2626", green: "#059669", yellow: "#b45309",
      blue: "#0284c7", magenta: "#7c3aed", cyan: "#0891b2", white: "#475569",
      brightBlack: "#64748b", brightRed: "#ef4444", brightGreen: "#10b981", brightYellow: "#d97706",
      brightBlue: "#2563eb", brightMagenta: "#9333ea", brightCyan: "#06b6d4", brightWhite: "#0f172a",
    },
  };

  const termState = {
    term: null,
    fit: null,
    ws: null,
    user: "root",
    fontSize: 13.5,
    resizeObs: null,
    connected: false,
  };

  function setTermPill(text, cls = "pill-emerald") {
    const el = $("#term-status-pill");
    if (!el) return;
    el.className = `pill mono ${cls}`;
    el.textContent = text;
  }

  function applyTerminalTheme(themeName) {
    if (!termState.term) return;
    const palette = TERM_THEMES[themeName] || TERM_THEMES.obsidian;
    termState.term.options.theme = palette;
  }

  function initTerminalOnce() {
    if (termState.term) return;
    const host = $("#term-host");
    if (!host || !window.Terminal) return;
    const curTheme = document.documentElement.getAttribute("data-theme") || "obsidian";
    const term = new window.Terminal({
      fontFamily: '"JetBrains Mono", "SF Mono", Menlo, Monaco, "PingFang SC", monospace',
      fontSize: termState.fontSize,
      lineHeight: 1.24,
      cursorBlink: true,
      cursorStyle: "bar",
      scrollback: 5000,
      allowProposedApi: true,
      theme: TERM_THEMES[curTheme] || TERM_THEMES.obsidian,
    });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    if (window.WebLinksAddon?.WebLinksAddon) {
      term.loadAddon(new window.WebLinksAddon.WebLinksAddon());
    }
    term.open(host);
    fit.fit();

    term.onData((data) => {
      if (termState.ws && termState.ws.readyState === WebSocket.OPEN) {
        termState.ws.send(JSON.stringify({ type: "input", data }));
      }
    });

    term.onResize(({ cols, rows }) => {
      if (termState.ws && termState.ws.readyState === WebSocket.OPEN) {
        termState.ws.send(JSON.stringify({ type: "resize", cols, rows }));
      }
    });

    const ro = new ResizeObserver(() => {
      if (state.activeTab === "console" || $("#xterm-card")?.classList.contains("fullscreen")) {
        fitTerminal();
      }
    });
    ro.observe(host);

    termState.term = term;
    termState.fit = fit;
    termState.resizeObs = ro;
  }

  function fitTerminal() {
    if (!termState.fit || !termState.term) return;
    try {
      termState.fit.fit();
    } catch (_) {}
  }

  function connectTerminal(forceReconnect = false) {
    initTerminalOnce();
    if (!termState.term) return;
    if (!forceReconnect && termState.ws && (termState.ws.readyState === WebSocket.OPEN || termState.ws.readyState === WebSocket.CONNECTING)) {
      fitTerminal();
      termState.term.focus();
      return;
    }
    if (termState.ws) {
      try { termState.ws.close(); } catch (_) {}
      termState.ws = null;
    }
    fitTerminal();
    const cols = termState.term.cols || 120;
    const rows = termState.term.rows || 30;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${location.host}/api/term/ws?user=${encodeURIComponent(termState.user)}&cols=${cols}&rows=${rows}`;

    termState.term.reset();
    termState.term.writeln(`\x1b[38;5;45m⚡ 正在连接 Honor 8 Zsh PTY (${termState.user}@frd-linux · ${cols}×${rows})...\x1b[0m`);
    setTermPill(`连接中 (${termState.user})...`, "pill-amber");

    const ws = new WebSocket(url);
    ws.binaryType = "arraybuffer";
    termState.ws = ws;

    ws.onopen = () => {
      termState.connected = true;
      setTermPill(`已连接 · ${termState.user}@frd-linux`, termState.user === "root" ? "pill-rose" : "pill-emerald");
      fitTerminal();
      ws.send(JSON.stringify({ type: "resize", cols: termState.term.cols, rows: termState.term.rows }));
      termState.term.focus();
    };

    ws.onmessage = (ev) => {
      if (ev.data instanceof ArrayBuffer) {
        termState.term.write(new Uint8Array(ev.data));
      } else {
        termState.term.write(String(ev.data));
      }
    };

    ws.onerror = () => {
      setTermPill("连接异常", "pill-rose");
    };

    ws.onclose = () => {
      if (termState.ws === ws) {
        termState.connected = false;
        setTermPill("已断开 · 点击重连", "pill-amber");
        termState.term.writeln("\r\n\x1b[33m[终端会话已断开，点击右上角「重连」或切换身份重新建立 Zsh PTY]\x1b[0m");
      }
    };
  }

  function ensureTerminalConnected() {
    connectTerminal(false);
  }

  function sendTerminalCmd(cmd) {
    ensureTerminalConnected();
    const sendNow = () => {
      if (termState.ws && termState.ws.readyState === WebSocket.OPEN) {
        termState.ws.send(JSON.stringify({ type: "input", data: cmd + "\r" }));
        termState.term.focus();
        return true;
      }
      return false;
    };
    if (!sendNow()) {
      setTimeout(sendNow, 650);
    }
  }

  /* ==================== SSE LIVE STREAM ==================== */
  function startStream() {
    if (state.sse) state.sse.close();
    const es = new EventSource("/api/stream");
    state.sse = es;
    es.addEventListener("telemetry", (ev) => {
      try {
        renderTelemetry(JSON.parse(ev.data));
      } catch (_) {}
    });
    es.onerror = () => {
      $("#stream-dot").className = "pulse-dot offline";
      pollRouterStatus();
    };
  }

  /* ==================== EVENT BINDINGS ==================== */
  function bindEvents() {
    // Auth login
    $("#auth-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("#auth-error").textContent = "";
      try {
        await api("/api/auth/login", {
          method: "POST",
          body: { token: $("#auth-token-input").value },
          skipAuthGate: true,
        });
        $("#auth-overlay").classList.add("hidden");
        toast("身份验证通过，欢迎回到 Honor 8 指挥舱");
        await bootstrapData();
      } catch (err) {
        $("#auth-error").textContent = err.message;
      }
    });

    // Route modal
    const openRouteModal = () => {
      $("#route-modal").classList.remove("hidden");
      pollRouterStatus();
    };
    $("#route-pill").addEventListener("click", openRouteModal);
    $("#btn-open-route-modal").addEventListener("click", openRouteModal);
    $("#close-route-modal").addEventListener("click", () => $("#route-modal").classList.add("hidden"));
    $("#close-logs-modal").addEventListener("click", () => $("#logs-modal").classList.add("hidden"));
    $("#close-file-modal").addEventListener("click", () => $("#file-modal").classList.add("hidden"));
    $("#btn-refresh-unit-logs").addEventListener("click", () => state.modalUnit && openUnitLogs(state.modalUnit));

    $$("#route-mode-group button").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!state.router?.managed) {
          toast("当前为直连访问，请通过 Mac 本地入口 http://127.0.0.1:8899 使用智能路由切换", true);
          return;
        }
        try {
          state.router = await api("/_router/mode", { method: "POST", body: { mode: btn.dataset.mode } });
          renderRouterUI();
          startStream();
          toast(`路由模式已切换: ${btn.textContent}`);
        } catch (err) {
          toast("切换路由失败: " + err.message, true);
        }
      });
    });

    $("#btn-reprobe-route").addEventListener("click", async () => {
      if (state.router?.managed) {
        try {
          state.router = await api("/_router/probe", { method: "POST", body: {} });
          renderRouterUI();
          toast("双通道延迟重测完成");
          return;
        } catch (err) {
          toast("探测失败: " + err.message, true);
        }
      }
      await pollRouterStatus();
    });

    // Overview quick controls
    const doDisplay = async (action) => {
      try {
        const res = await api("/api/control/display", { method: "POST", body: { action } });
        toast(`屏幕状态: ${res.state}`);
      } catch (err) {
        toast("屏幕控制失败: " + err.message, true);
      }
    };
    $("#qa-wake").addEventListener("click", () => doDisplay("wake"));
    $("#qa-sleep").addEventListener("click", () => doDisplay("sleep"));
    $("#hw-btn-wake").addEventListener("click", () => doDisplay("wake"));
    $("#hw-btn-sleep").addEventListener("click", () => doDisplay("sleep"));

    $("#qa-torch").addEventListener("click", async () => {
      const cur = state.latest?.hardware?.torch?.level || 0;
      const next = cur > 0 ? 0 : 4;
      await api("/api/control/torch", { method: "POST", body: { level: next } });
      toast(next > 0 ? "已开启闪光灯 (4档)" : "已关闭闪光灯");
    });

    $("#qa-find").addEventListener("click", async () => {
      await api("/api/control/vibrate", { method: "POST", body: { pattern: "find_phone" } });
      toast("已触发 Honor 8 声光震动找手机！");
    });

    $("#qa-rainbow").addEventListener("click", async () => {
      const cur = state.latest?.hardware?.led?.mode || "off";
      const next = cur !== "off" ? "off" : "rainbow";
      await api("/api/control/led", { method: "POST", body: { mode: next } });
      toast(next === "rainbow" ? "RGB 通知灯：赛博彩虹已启动（3分钟后自动熄灭）" : "RGB 通知灯已彻底关闭");
    });

    const triggerNetkeeper = async () => {
      toast("正在触发网络保活检查...");
      try {
        const res = await api("/api/control/netkeeper", { method: "POST", body: {} });
        toast(res.ok ? "校园网保活检查完成 (ONLINE)" : "校园网认证返回异常: " + res.stderr, !res.ok);
      } catch (err) {
        toast("触发失败: " + err.message, true);
      }
    };
    $("#qa-netkeeper").addEventListener("click", triggerNetkeeper);
    $("#btn-trigger-netkeeper").addEventListener("click", triggerNetkeeper);

    // Brightness sliders
    for (const id of ["qa-brightness", "hw-bl-slider"]) {
      const el = document.getElementById(id);
      el.addEventListener("pointerdown", () => state.dragging.add(id));
      el.addEventListener("input", () => {
        $("#qa-brightness-val").textContent = `${el.value}%`;
        $("#hw-bl-val").textContent = `${el.value}%`;
      });
      el.addEventListener("change", async () => {
        state.dragging.delete(id);
        await api("/api/control/backlight", { method: "POST", body: { percent: Number(el.value) } });
        toast(`背光亮度已设为 ${el.value}%`);
      });
    }

    // Charge limit quick chips & slider
    const applyLimit = async (val) => {
      try {
        await api("/api/control/charge-limit", { method: "POST", body: { limit: val } });
        toast(val === "off" ? "已关闭充电上限（可充至 100%）" : `充电上限已持久化设为 ${val}%`);
        if (state.activeTab === "power") loadPowerHistory(state.powerDays);
      } catch (err) {
        toast("设置充电上限失败: " + err.message, true);
      }
    };
    $$("#qa-limit-chips button").forEach((b) => b.addEventListener("click", () => applyLimit(b.dataset.limit)));

    // Desktop / Headless power-save mode switcher
    $$("#qa-desktop-chips button").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const action = btn.dataset.desktop;
        const curState = state.latest?.desktop?.state || (state.latest?.core_health?.["frd-native-standard15.service"] === "active" ? "active" : "inactive");
        if (action === "stop" && curState === "inactive") {
          toast("当前已经是省电无头模式");
          return;
        }
        if (action === "start" && curState === "active") {
          toast("GNOME 桌面已经在运行中");
          return;
        }
        const chips = $$("#qa-desktop-chips button");
        chips.forEach((b) => { b.disabled = true; });
        toast(action === "stop" ? "正在关闭 GNOME 桌面与音频守护，进入省电无头模式..." : "正在拉起 GNOME 桌面与音频服务（约需 10–15 秒）...");
        try {
          await api("/api/control/desktop", { method: "POST", body: { action } });
          toast(action === "stop" ? "已切换为省电无头模式（低功耗低温运行中）" : "GNOME 桌面启动指令已下发，约 10–15 秒就绪");
        } catch (err) {
          toast("切换运行模式失败: " + err.message, true);
        } finally {
          chips.forEach((b) => { b.disabled = false; });
        }
      });
    });
    $("#pw-limit-slider").addEventListener("input", (e) => {
      $("#pw-slider-val").textContent = `${e.target.value}%`;
    });
    $("#btn-apply-limit").addEventListener("click", () => applyLimit($("#pw-limit-slider").value));
    $("#btn-disable-limit").addEventListener("click", () => applyLimit("off"));

    // Power days switcher
    $$("#power-days-group button").forEach((b) => b.addEventListener("click", () => loadPowerHistory(Number(b.dataset.days))));
    $("#btn-refresh-power").addEventListener("click", () => loadPowerHistory(state.powerDays));

    // Hardware Lab RGB LED
    const getRGB = () => [Number($("#led-r").value), Number($("#led-g").value), Number($("#led-b").value)];
    for (const ch of ["r", "g", "b"]) {
      $(`#led-${ch}`).addEventListener("input", (e) => ($(`#led-${ch}-v`).textContent = e.target.value));
    }
    $$("#led-mode-buttons button").forEach((b) => {
      b.addEventListener("click", async () => {
        const [r, g, bVal] = getRGB();
        await api("/api/control/led", { method: "POST", body: { mode: b.dataset.mode, r, g, b: bVal } });
        toast(`RGB 指示灯切换为: ${b.textContent}`);
      });
    });
    $("#btn-apply-rgb").addEventListener("click", async () => {
      const [r, g, b] = getRGB();
      const curMode = state.latest?.hardware?.led?.mode;
      const mode = curMode === "breathe" ? "breathe" : "solid";
      await api("/api/control/led", { method: "POST", body: { mode, r, g, b } });
      toast(`已应用 RGB(${r}, ${g}, ${b})`);
    });
    $$("[data-rgb]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const [r, g, b] = btn.dataset.rgb.split(",").map(Number);
        $("#led-r").value = r; $("#led-r-v").textContent = r;
        $("#led-g").value = g; $("#led-g-v").textContent = g;
        $("#led-b").value = b; $("#led-b-v").textContent = b;
        await api("/api/control/led", { method: "POST", body: { mode: "solid", r, g, b } });
        toast(`指示灯已设为常亮：${btn.textContent}`);
      });
    });

    // Torch slider
    const tSlider = $("#hw-torch-slider");
    tSlider.addEventListener("pointerdown", () => state.dragging.add("hw-torch-slider"));
    tSlider.addEventListener("change", async () => {
      state.dragging.delete("hw-torch-slider");
      await api("/api/control/torch", { method: "POST", body: { level: Number(tSlider.value) } });
      toast(Number(tSlider.value) > 0 ? `手电筒亮度: ${tSlider.value}/9` : "手电筒已关闭");
    });

    // Vibrator buttons
    $$("[data-vib]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await api("/api/control/vibrate", { method: "POST", body: { pattern: btn.dataset.vib } });
        toast(`已发送震动指令: ${btn.textContent}`);
      });
    });

    // Audio slider & mute
    const vSlider = $("#hw-vol-slider");
    vSlider.addEventListener("pointerdown", () => state.dragging.add("hw-vol-slider"));
    vSlider.addEventListener("input", () => ($("#hw-vol-val").textContent = `${vSlider.value}%`));
    vSlider.addEventListener("change", async () => {
      state.dragging.delete("hw-vol-slider");
      await api("/api/control/audio", { method: "POST", body: { volume: Number(vSlider.value) } });
      toast(`桌面音量已调至 ${vSlider.value}%`);
    });
    $("#hw-btn-mute").addEventListener("click", async () => {
      const muted = !(state.latest?.hardware?.audio?.muted);
      await api("/api/control/audio", { method: "POST", body: { mute: muted } });
      toast(muted ? "已静音" : "已取消静音");
    });
    $("#btn-refresh-gpu-res").addEventListener("click", loadGpuResidency);

    // Services filters & actions
    $$("#svc-filter button").forEach((b) => {
      b.addEventListener("click", () => {
        state.svcFilter = b.dataset.cat;
        $$("#svc-filter button").forEach((x) => x.classList.toggle("active", x === b));
        renderServices();
      });
    });
    $("#svc-search").addEventListener("input", (e) => { state.svcSearch = e.target.value; renderServices(); });
    $("#btn-refresh-services").addEventListener("click", loadServices);
    $("#services-table-body").addEventListener("click", async (e) => {
      const logBtn = e.target.closest("[data-svc-log]");
      if (logBtn) return openUnitLogs(logBtn.dataset.svcLog);
      const actBtn = e.target.closest("[data-svc-act]");
      if (!actBtn) return;
      const unit = actBtn.dataset.unit;
      const action = actBtn.dataset.svcAct;
      if (!confirm(`确认对 ${unit} 执行 ${action} 操作？`)) return;
      try {
        await api("/api/services/action", { method: "POST", body: { unit, action } });
        toast(`${unit} 已执行 ${action}`);
        setTimeout(loadServices, 600);
      } catch (err) {
        toast("操作失败: " + err.message, true);
      }
    });

    // Processes
    $$("#proc-sort button").forEach((b) => {
      b.addEventListener("click", () => {
        state.procSort = b.dataset.sort;
        $$("#proc-sort button").forEach((x) => x.classList.toggle("active", x === b));
        loadProcesses();
      });
    });
    $("#proc-search").addEventListener("input", (e) => { state.procSearch = e.target.value; renderProcesses(); });
    $("#btn-refresh-procs").addEventListener("click", loadProcesses);
    $("#proc-table-body").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-kill-pid]");
      if (!btn) return;
      if (!confirm(`确定向进程 ${btn.dataset.killName} (PID ${btn.dataset.killPid}) 发送 SIGTERM？`)) return;
      try {
        await api("/api/processes/signal", { method: "POST", body: { pid: Number(btn.dataset.killPid) } });
        toast(`已发送终止信号至 PID ${btn.dataset.killPid}`);
        setTimeout(loadProcesses, 500);
      } catch (err) {
        toast("终止失败: " + err.message, true);
      }
    });

    // File explorer
    $$("[data-dir]").forEach((b) => b.addEventListener("click", () => loadFiles(b.dataset.dir)));
    $("#file-table-body").addEventListener("click", (e) => {
      const dirBtn = e.target.closest("[data-open-dir]");
      if (dirBtn) return loadFiles(dirBtn.dataset.openDir);
      const readBtn = e.target.closest("[data-read-file]");
      if (readBtn) return previewFile(readBtn.dataset.readFile);
    });

    // Logs & Interactive PTY Terminal
    $("#btn-fetch-logs").addEventListener("click", loadLogs);
    $("#log-unit-select").addEventListener("change", loadLogs);
    $("#log-query-input").addEventListener("keydown", (e) => { if (e.key === "Enter") loadLogs(); });

    $$("#term-user-group button").forEach((b) => {
      b.addEventListener("click", () => {
        const nextUser = b.dataset.user;
        if (nextUser === termState.user && termState.connected) return;
        termState.user = nextUser;
        $$("#term-user-group button").forEach((x) => x.classList.toggle("active", x === b));
        connectTerminal(true);
        toast(`已切换终端身份为 ${nextUser}@frd-linux`);
      });
    });

    $("#term-reconnect").addEventListener("click", () => connectTerminal(true));
    $("#term-clear").addEventListener("click", () => {
      if (termState.term) termState.term.clear();
      if (termState.ws && termState.ws.readyState === WebSocket.OPEN) {
        termState.ws.send(JSON.stringify({ type: "input", data: "\x0c" }));
        termState.term.focus();
      }
    });
    $("#term-ctrlc").addEventListener("click", () => {
      if (termState.ws && termState.ws.readyState === WebSocket.OPEN) {
        termState.ws.send(JSON.stringify({ type: "input", data: "\x03" }));
        termState.term.focus();
      }
    });
    $("#term-font-inc").addEventListener("click", () => {
      termState.fontSize = Math.min(22, termState.fontSize + 1);
      if (termState.term) {
        termState.term.options.fontSize = termState.fontSize;
        fitTerminal();
      }
    });
    $("#term-font-dec").addEventListener("click", () => {
      termState.fontSize = Math.max(10, termState.fontSize - 1);
      if (termState.term) {
        termState.term.options.fontSize = termState.fontSize;
        fitTerminal();
      }
    });
    $("#term-fullscreen").addEventListener("click", () => {
      const card = $("#xterm-card");
      const isFs = card.classList.toggle("fullscreen");
      $("#term-fullscreen").textContent = isFs ? "✕ 退出全屏" : "⛶ 全屏";
      requestAnimationFrame(() => {
        fitTerminal();
        termState.term?.focus();
      });
    });
    $$("#term-presets button").forEach((b) => {
      b.addEventListener("click", () => sendTerminalCmd(b.dataset.cmd));
    });
    $$("#mobile-term-keys button").forEach((b) => {
      b.addEventListener("click", () => {
        ensureTerminalConnected();
        const raw = JSON.parse(`"${b.dataset.key}"`);
        if (termState.ws && termState.ws.readyState === WebSocket.OPEN) {
          termState.ws.send(JSON.stringify({ type: "input", data: raw }));
          termState.term?.focus();
        }
      });
    });

    window.addEventListener("resize", () => {
      if (state.activeTab === "overview") drawAllCharts();
      if (state.activeTab === "power" && state.powerData) drawPowerHistoryChart();
      if (state.activeTab === "console") fitTerminal();
    });
  }

  async function bootstrapData() {
    const info = await api("/api/info");
    state.staticInfo = info.static;
    state.history = info.history || [];
    if (info.latest) renderTelemetry(info.latest);
    startStream();
  }

  async function boot() {
    initTheme();
    initNav();
    initPowerTooltip();
    bindEvents();
    await pollRouterStatus();
    setInterval(pollRouterStatus, 8000);

    try {
      const auth = await fetch("/api/auth/status").then((r) => r.json());
      if (!auth.authenticated) {
        $("#auth-overlay").classList.remove("hidden");
        return;
      }
      await bootstrapData();
    } catch (_) {
      $("#auth-overlay").classList.remove("hidden");
    }
  }

  boot();
})();
