(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  let activeView = "overview";
  let activeLogTab = "activity";
  let followTail = true;
  let lastPayload = null;
  let confirmCallback = null;
  let sse = null;
  let sseFailures = 0;
  let authBlocked = false;

  const setBanner = (message, level = "info") => {
    const textEl = $("#status-text");
    const bannerEl = $("#status-banner");
    if (textEl) textEl.textContent = message;
    if (bannerEl) bannerEl.className = `status-banner level-${level}`;
  };

  const apiFetch = async (url, options = {}, timeoutMs = 12000) => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(url, { cache: "no-store", ...options, signal: controller.signal });
      const data = await res.json().catch(() => null);
      if (res.status === 401) {
        authBlocked = true;
        if (sse) { sse.close(); sse = null; }
        const syncEl = $("#sync-state");
        if (syncEl) {
          syncEl.textContent = "unauthorized";
          syncEl.className = "sync-state is-paused";
        }
        setBanner("Unauthorized — open the tokenized URL from 'sethop web url' or run 'sethop web --open'.", "warn");
      }
      return { ok: res.ok, status: res.status, data };
    } catch (err) {
      const msg = err && err.name === "AbortError" ? "request timed out" : `server unreachable (${err})`;
      return { ok: false, status: 0, data: { error: msg } };
    } finally {
      clearTimeout(timer);
    }
  };

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const fmtDuration = (sec) => {
    if (sec == null || Number.isNaN(Number(sec))) return "—";
    let t = Math.max(0, Math.floor(Number(sec)));
    const d = Math.floor(t / 86400);
    t %= 86400;
    const h = Math.floor(t / 3600);
    const m = Math.floor((t % 3600) / 60);
    const s = t % 60;
    const pad = (n) => String(n).padStart(2, "0");
    return d > 0 ? `${d}d ${pad(h)}h ${pad(m)}m` : `${pad(h)}:${pad(m)}:${pad(s)}`;
  };

  const pillClass = (st) => {
    if (st === "connected" || st === "active" || st === "unlimited" || st === "ok") return "pill pill-ok";
    if (st === "connecting" || st === "activating" || st === "disconnected" || st === "account" || st === "warn" || st === "tos_required") return "pill pill-warn";
    if (st === "failed" || st === "error" || st === "daemon_down" || st === "fail") return "pill pill-err";
    return "pill";
  };

  const levelClass = (lvl) => {
    if (lvl === "ok") return "ok-text";
    if (lvl === "warn") return "warn-text";
    if (lvl === "error" || lvl === "fail") return "err-text";
    return "muted";
  };

  const copyText = async (text) => {
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    }
  };

  const setView = (name) => {
    activeView = name;
    $$(".tab-btn").forEach((b) => b.classList.toggle("is-active", b.dataset.view === name));
    $$(".view").forEach((v) => {
      const show = v.dataset.view === name;
      v.classList.toggle("is-active", show);
      v.hidden = !show;
    });
    if (name === "analytics") {
      loadStats();
      loadUsage();
    }
    if (name === "logs") loadLogs();
  };

  const applyTheme = (name) => {
    document.documentElement.setAttribute("data-theme", name || "dark");
    const sel = $("#theme-select");
    if (sel && sel.value !== name) sel.value = name || "dark";
  };

  const renderSnapshot = (payload) => {
    lastPayload = payload;
    const snap = payload.snapshot || {};
    const warp = snap.warp || {};
    const proxy = snap.proxy || {};
    const tel = snap.telemetry || {};
    const col = snap.collector || {};
    const backend = snap.backend || {};

    $("#foot-version").textContent = `v${payload.sethop_version || "—"}`;
    const backendSuffix = backend.name && backend.name !== "warp"
      ? ` · ${backend.name}${backend.rootless ? " (rootless)" : ""}${backend.pool_total > 0 ? ` ${backend.pool_healthy}/${backend.pool_total}` : ""}`
      : "";
    $("#platform-chip").textContent = `${snap.platform || "—"}${backendSuffix}`;
    $("#header-clock").textContent = new Date().toLocaleTimeString();

    const modePill = $("#mode-pill");
    modePill.textContent = snap.mode || "unknown";
    modePill.className = pillClass(snap.mode);

    $("#ro-pill").hidden = !col.read_only;

    const syncEl = $("#sync-state");
    if (payload.paused) {
      syncEl.textContent = "paused";
      syncEl.className = "sync-state is-paused";
      $("#btn-pause").textContent = "resume";
    } else {
      syncEl.textContent = "live";
      syncEl.className = "sync-state is-live";
      $("#btn-pause").textContent = "pause";
    }

    if (payload.theme) applyTheme(payload.theme);

    const banner = $("#status-banner");
    banner.className = `status-banner level-${payload.status_level || "info"}`;
    $("#status-text").textContent = payload.status_message || (payload.paused ? "auto-refresh paused" : "collector active");
    const busyEl = $("#busy-tag");
    busyEl.hidden = !payload.busy_action;
    busyEl.textContent = payload.busy_action ? `${payload.busy_action}...` : "";

    // WARP panel
    $("#refresh-ms").textContent = col.refresh_duration_ms != null ? `${col.refresh_duration_ms}ms` : "—";
    $("#warp-status").innerHTML = `<span class="${pillClass(warp.status)}">${esc(warp.status || "unknown")}</span>`;
    $("#warp-detail").textContent = warp.egress_meta || warp.detail || "—";
    $("#egress-ip").textContent = warp.egress_ip || "—";
    $("#egress-latency").textContent = warp.egress_latency_ms != null ? `${warp.egress_latency_ms}ms` : "";
    $("#btn-copy-ip").hidden = !warp.egress_ip;
    $("#warp-uptime").textContent = fmtDuration(warp.uptime_seconds);
    const pOpen = proxy.open;
    const pPort = proxy.port || 40000;
    $("#proxy-state").innerHTML = pOpen === true
      ? `<span class="ok-text">:${esc(pPort)} listening</span>`
      : pOpen === false
        ? `<span class="err-text">:${esc(pPort)} closed</span>`
        : "—";

    // Services panel
    const svcs = snap.services || [];
    const upN = svcs.filter((s) => s.state === "active").length;
    $("#svc-summary").textContent = svcs.length ? `${upN}/${svcs.length} up` : "—";
    $("#services-list").innerHTML = svcs.length
      ? svcs.map((s) => `
          <div class="svc-row">
            <span class="svc-name">${esc(s.label)}</span>
            <span class="${pillClass(s.state)}">${esc(s.state)}</span>
            <span class="muted truncate">${esc(s.note || "")}</span>
          </div>
        `).join("")
      : '<p class="empty-note">no service status available</p>';
    $("#svc-mode").innerHTML = `<span class="${pillClass(snap.mode)}">${esc(snap.mode || "unknown")}</span>`;
    $("#svc-mode-detail").textContent = snap.mode_detail || "";

    const desk = snap.desktop || {};
    const deskRow = $("#svc-desktop-row");
    if (deskRow) {
      deskRow.hidden = !desk.installed;
      if (desk.installed) {
        const dState = desk.wrapped ? "active" : (snap.mode === "unlimited" ? "warn" : "inactive");
        const dLabel = desk.wrapped ? "routed" : "direct";
        $("#svc-desktop").innerHTML = `<span class="${pillClass(dState)}">${esc(dLabel)}</span>`;
        $("#svc-desktop-detail").textContent = desk.commands_installed ? "slash cmds" : (desk.detail || "");
      }
    }
    const deskBtn = $("#btn-desktop-toggle");
    if (deskBtn) {
      if (desk.wrapped) {
        deskBtn.textContent = "desktop unroute";
        deskBtn.dataset.action = "desktop_disable";
      } else {
        deskBtn.textContent = "desktop route";
        deskBtn.dataset.action = "desktop_enable";
      }
    }

    // Telemetry
    const rots = Math.max(Number(tel.rotation_count || 0), Number(tel.guard_hops || 0));
    $("#stat-rotations").textContent = String(rots);
    $("#stat-burnt").textContent = `${tel.guard_burnt_count || 0} burnt`;
    $("#stat-quota").textContent = String(tel.quota_hit_count || 0);
    $("#stat-reset").textContent = tel.reset_countdown && tel.reset_countdown.formatted
      ? `reset ${tel.reset_countdown.formatted}`
      : "reset —";
    $("#stat-last-hop").textContent = tel.last_hop_ts || "—";
    $("#stat-hop-dur").textContent = tel.last_hop_duration_s != null ? `${Number(tel.last_hop_duration_s).toFixed(1)}s` : "—";
    $("#tel-log").textContent = tel.opencode_log_file || "no opencode log found";
    $("#tel-last-quota").textContent = tel.last_quota_hit
      ? `${tel.last_quota_ts ? tel.last_quota_ts + "  " : ""}${tel.last_quota_hit}`
      : "no quota hits detected";

    $("#heal-meta").textContent = payload.heal_enabled ? "auto-heal on" : "auto-heal off";

    // Native Guard status pill & toggle button
    const gd = payload.guard_daemon || {};
    const guardRunning = Boolean(gd.running);
    const guardPill = $("#guard-pill");
    if (guardPill) {
      guardPill.textContent = guardRunning ? `guard: on (pid ${gd.pid || "?"})` : "guard: off";
      guardPill.className = guardRunning ? "pill pill-ok" : "pill";
    }
    const guardBtn = $("#btn-guard-toggle");
    if (guardBtn) {
      if (guardRunning) {
        guardBtn.textContent = "guard stop";
        guardBtn.dataset.action = "guard_stop";
        guardBtn.dataset.confirm = "Stop the fast native Python quota guard?";
        guardBtn.classList.add("btn-danger");
      } else {
        guardBtn.textContent = "guard start";
        guardBtn.dataset.action = "guard_start";
        delete guardBtn.dataset.confirm;
        guardBtn.classList.remove("btn-danger");
      }
    }

    // Activity feed
    const act = payload.activity || [];
    $("#activity-feed").innerHTML = act.length
      ? act.slice(0, 12).map((e) => `
          <div class="feed-row">
            <span class="muted">${esc(e.timestamp)}</span>
            <span class="${levelClass(e.level)}">${esc(e.level)}</span>
            <span>${esc(e.message)}</span>
          </div>
        `).join("")
      : '<p class="empty-note">no events yet</p>';

    // Diagnostics
    renderDiagnostics(payload.diagnostics);

    // Output
    if (payload.last_command) {
      const c = payload.last_command;
      $("#out-title").textContent = c.title || "command output";
      $("#out-meta").textContent = `${c.timestamp || ""} · ${Number(c.duration_s || 0).toFixed(1)}s · exit ${c.returncode ?? "?"}`;
      $("#out-cmd").textContent = `$ ${c.command || ""}`;
      $("#out-body").textContent = c.output || "(no output)";
    }

    // Sudo modal
    const sp = payload.sudo_prompt;
    const sudoModal = $("#sudo-modal");
    if (sp) {
      sudoModal.hidden = false;
      $("#sudo-title").textContent = sp.title || "sudo password required";
      $("#sudo-reason").textContent = sp.reason || "administrator privileges required";
      $("#sudo-attempts").textContent = `${sp.attempts_left ?? 3} left`;
      const errEl = $("#sudo-error");
      errEl.hidden = !sp.error;
      errEl.textContent = sp.error || "";
      $("#sudo-input").focus();
    } else {
      sudoModal.hidden = true;
      $("#sudo-input").value = "";
    }

    if (activeView === "logs") loadLogs();
  };

  const renderDiagnostics = (diag) => {
    const overallEl = $("#diag-overall");
    const listEl = $("#diag-list");
    if (!diag) {
      overallEl.textContent = "idle";
      overallEl.className = "pill";
      return;
    }
    overallEl.textContent = diag.overall || "unknown";
    overallEl.className = pillClass(diag.overall);
    const checks = diag.checks || [];
    listEl.innerHTML = checks.map((c) => {
      const applyCmd = c.data && c.data.apply_command;
      return `
        <div class="diag-row status-${esc(c.status)}">
          <div class="diag-top">
            <span class="diag-name">${esc(c.name)}</span>
            <span class="${pillClass(c.status)}">${esc(c.status)}</span>
            ${c.latency_ms != null ? `<span class="panel-meta">${esc(c.latency_ms)}ms</span>` : ""}
          </div>
          <div>${esc(c.detail || "")}</div>
          ${c.hint ? `<div class="muted small-note">hint: ${esc(c.hint)}</div>` : ""}
          ${applyCmd ? `
            <div class="diag-cmd">
              <span>${esc(applyCmd)}</span>
              <button type="button" class="btn btn-xs" data-copy-cmd="${esc(applyCmd)}">copy</button>
            </div>
          ` : ""}
        </div>
      `;
    }).join("");
    listEl.querySelectorAll("[data-copy-cmd]").forEach((btn) => {
      btn.addEventListener("click", () => copyText(btn.dataset.copyCmd));
    });
  };

  const loadStats = async () => {
    const r = await apiFetch("/api/stats");
    if (!r.ok || !r.data) {
      if (r.status !== 401) setBanner(`Stats error: ${(r.data && r.data.error) || `HTTP ${r.status}`}`, "warn");
      return;
    }
    const st = r.data;
      const hops = st.hops || {};
      const qh = st.quota_hits || {};
      const bb = st.burnt_blocks || {};
      const rc = st.reset_countdown || {};
      $("#an-hop-rate").textContent = hops.success_rate_pct != null ? `${hops.success_rate_pct}%` : "—";
      $("#an-hop-counts").textContent = `${hops.succeeded || 0} ok / ${hops.failed || 0} fail`;
      $("#an-hop-med").textContent = hops.duration_median_s != null ? `${hops.duration_median_s}s` : "—";
      $("#an-hop-p95").textContent = hops.duration_p95_s != null ? `p95 ${hops.duration_p95_s}s` : "p95 —";
      $("#an-quota-24h").textContent = String(qh.last_24h || 0);
      $("#an-quota-trend").textContent = qh.trend || "steady";
      $("#an-reset-countdown").textContent = rc.formatted ? `next reset ${rc.formatted}` : "next reset —";
      $("#an-reset-iso").textContent = rc.next_reset_utc || "—";
      $("#an-burnt-cur").textContent = String(bb.current || 0);
      $("#an-burnt-peak").textContent = String(bb.peak || 0);
      const d = Number(bb.delta_24h || 0);
      $("#an-burnt-delta").textContent = `delta ${d >= 0 ? "+" + d : d}`;

      const buckets = qh.per_hour_24h || [];
      const maxVal = Math.max(1, ...buckets);
      $("#quota-chart").innerHTML = buckets.map((val, i) => {
        const pct = val > 0 ? Math.max(8, Math.round((val / maxVal) * 100)) : 2;
        return `<div class="bar-col" title="-${23 - i}h: ${val} hits"><span class="bar-fill ${val === 0 ? "is-zero" : ""}" style="height:${pct}%"></span></div>`;
      }).join("");
  };

  const fmtCompact = (n) => {
    const v = Number(n || 0);
    if (v >= 1e9) return `${(v / 1e9).toFixed(2)}B`;
    if (v >= 1e6) return `${(v / 1e6).toFixed(2)}M`;
    if (v >= 1e3) return `${(v / 1e3).toFixed(1)}k`;
    return String(Math.round(v));
  };

  const loadUsage = async () => {
    const sel = $("#usage-days-select");
    const days = sel ? sel.value : "7";
    const r = await apiFetch(`/api/usage?days=${encodeURIComponent(days)}`);
    if (!r.ok || !r.data) {
      if (r.status !== 401) setBanner(`Usage error: ${(r.data && r.data.error) || `HTTP ${r.status}`}`, "warn");
      return;
    }
    const data = r.data;
      const oc = data.opencode || {};
      const win = oc.window || {};
      const today = oc.today || {};
      const rt = data.routing || {};
      const eff = data.efficiency || {};

      $("#us-tokens-total").textContent = oc.available ? fmtCompact(win.tokens_total) : "—";
      $("#us-tokens-today").textContent = oc.available ? `today ${fmtCompact(today.tokens_total)}` : "no opencode.db";
      $("#us-sessions").textContent = oc.available ? String(win.sessions || 0) : "—";
      $("#us-messages").textContent = oc.available ? `${win.messages || 0} msgs` : "—";
      $("#us-tok-hop").textContent = eff.tokens_per_hop != null ? fmtCompact(eff.tokens_per_hop) : "—";
      $("#us-unique-ips").textContent = `${rt.unique_egress_ips || 0} unique IPs / ${rt.unique_prefixes || 0} /64s`;
      $("#us-cost").textContent = oc.available ? `$${Number(win.cost_usd || 0).toFixed(2)}` : "—";
      const coloKeys = Object.keys(rt.colos || {});
      $("#us-colos").textContent = coloKeys.length ? `colos ${coloKeys.slice(0, 4).join(", ")}` : "colos —";

      const perDay = oc.per_day || {};
      const dayKeys = Object.keys(perDay).sort();
      const vals = dayKeys.map((k) => Number((perDay[k] && perDay[k].tokens) || 0));
      const maxV = Math.max(1, ...vals);
      const axisStart = $("#us-axis-start");
      if (axisStart) axisStart.textContent = dayKeys.length ? dayKeys[0] : "—";
      const chart = $("#usage-chart");
      if (chart) {
        chart.innerHTML = dayKeys.map((k, idx) => {
          const v = vals[idx];
          const pct = v > 0 ? Math.max(8, Math.round((v / maxV) * 100)) : 2;
          return `<div class="bar-col" title="${esc(k)}: ${v.toLocaleString()} tokens"><span class="bar-fill ${v === 0 ? "is-zero" : ""}" style="height:${pct}%"></span></div>`;
        }).join("");
      }

      const modelsEl = $("#usage-models");
      const models = oc.models || [];
      if (modelsEl) {
        modelsEl.innerHTML = models.length
          ? models.map((m) => `
              <div class="usage-row">
                <span class="svc-name truncate" title="${esc(m.model)}">${esc(m.model)}</span>
                <span class="pill">${esc(fmtCompact(m.tokens_total))} tok</span>
                <span class="muted truncate">${esc(m.sessions)} sess · $${Number(m.cost_usd || 0).toFixed(4)}</span>
              </div>
            `).join("")
          : '<p class="empty-note">no model usage data yet</p>';
      }
  };

  const loadLogs = async () => {
    const q = encodeURIComponent($("#log-search").value || "");
    const r = await apiFetch(`/api/logs?tab=${activeLogTab}&q=${q}`);
    if (!r.ok || !r.data) {
      if (r.status !== 401) setBanner(`Log fetch error: ${(r.data && r.data.error) || `HTTP ${r.status}`}`, "warn");
      return;
    }
    const data = r.data;
    $("#log-match-count").textContent = `${data.match_count || 0} lines`;
    const viewer = $("#log-viewer");
    if (activeLogTab === "opencode") {
      viewer.textContent = (data.lines || []).join("\n") || "(no matching log lines)";
    } else {
      viewer.textContent = (data.entries || [])
        .map((e) => `${e.timestamp}  ${e.level.padEnd(5)}  ${e.message}`)
        .join("\n") || "(no activity events)";
    }
    if (followTail) viewer.scrollTop = viewer.scrollHeight;
  };

  const postAction = async (name, body = {}) => {
    const r = await apiFetch(`/api/action/${encodeURIComponent(name)}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = r.data || {};
    if (!r.ok && r.status !== 401) {
      setBanner(data.error || `action '${name}' failed (HTTP ${r.status})`, "error");
    }
    if (name === "diagnostics") setView("diagnostics");
    if (name === "shutdown" && r.ok) {
      if (sse) {
        sse.close();
        sse = null;
      }
      $("#sync-state").textContent = "stopped";
      $("#sync-state").className = "sync-state is-paused";
      setBanner("Web server stopped — you may close this tab.", "warn");
    }
    return data;
  };

  const openConfirm = (text, fn) => {
    confirmCallback = fn;
    $("#confirm-text").textContent = text;
    $("#confirm-modal").hidden = false;
    $("#confirm-ok").focus();
  };

  const closeConfirm = () => {
    confirmCallback = null;
    $("#confirm-modal").hidden = true;
  };

  const connectStream = () => {
    if (authBlocked) return;
    if (sse) sse.close();
    sse = new EventSource("/api/stream");
    sse.addEventListener("snapshot", (ev) => {
      sseFailures = 0;
      try {
        renderSnapshot(JSON.parse(ev.data));
      } catch {
        setBanner("Received malformed live update frame", "warn");
      }
    });
    sse.onerror = () => {
      sseFailures += 1;
      $("#sync-state").textContent = "reconnecting";
      $("#sync-state").className = "sync-state is-paused";
      if (sseFailures >= 2) {
        setBanner("Live stream disconnected — retrying...", "warn");
      }
    };
  };

  window.addEventListener("error", (ev) => {
    setBanner(`UI error: ${ev.message || "unexpected error"}`, "error");
  });
  window.addEventListener("unhandledrejection", (ev) => {
    const reason = ev.reason && ev.reason.message ? ev.reason.message : String(ev.reason || "unhandled promise error");
    setBanner(`UI error: ${reason}`, "error");
  });

  // Wire events
  $$(".tab-btn").forEach((b) => b.addEventListener("click", () => setView(b.dataset.view)));
  $$("[data-goto]").forEach((b) => b.addEventListener("click", () => setView(b.dataset.goto)));
  $$("[data-action]").forEach((b) => {
    b.addEventListener("click", () => {
      const act = b.dataset.action;
      if (b.dataset.confirm) {
        openConfirm(b.dataset.confirm, () => postAction(act));
      } else {
        postAction(act);
      }
    });
  });

  $("#btn-pause").addEventListener("click", () => postAction("pause"));
  $("#btn-crt").addEventListener("click", (ev) => {
    const off = document.body.classList.toggle("no-crt");
    ev.currentTarget.setAttribute("aria-pressed", String(!off));
  });
  $("#theme-select").addEventListener("change", (ev) => {
    const t = ev.target.value;
    applyTheme(t);
    postAction("theme", { theme: t });
  });
  $("#btn-copy-ip").addEventListener("click", () => {
    const ip = $("#egress-ip").textContent;
    if (ip && ip !== "—") copyText(ip);
  });
  $("#btn-copy-logs").addEventListener("click", () => copyText($("#log-viewer").textContent));
  $("#btn-copy-output").addEventListener("click", () => copyText($("#out-body").textContent));
  $("#btn-refresh-stats").addEventListener("click", () => { loadStats(); loadUsage(); });
  const btnRefUsage = $("#btn-refresh-usage");
  if (btnRefUsage) btnRefUsage.addEventListener("click", loadUsage);
  const selUsageDays = $("#usage-days-select");
  if (selUsageDays) selUsageDays.addEventListener("change", loadUsage);
  $("#btn-follow").addEventListener("click", (ev) => {
    followTail = !followTail;
    ev.currentTarget.textContent = `follow: ${followTail ? "on" : "off"}`;
    ev.currentTarget.setAttribute("aria-pressed", String(followTail));
  });
  $("#log-search").addEventListener("input", loadLogs);
  $$("[data-log-tab]").forEach((b) => {
    b.addEventListener("click", () => {
      activeLogTab = b.dataset.logTab;
      $$("[data-log-tab]").forEach((x) => x.classList.toggle("is-active", x === b));
      loadLogs();
    });
  });
  $("#report-redact-select").addEventListener("change", (ev) => {
    const href = `/api/report/download?redact_ips=${encodeURIComponent(ev.target.value)}`;
    $("#btn-diag-report").href = href;
    $("#btn-download-report").href = href;
  });

  $("#confirm-cancel").addEventListener("click", closeConfirm);
  $("#confirm-ok").addEventListener("click", () => {
    const fn = confirmCallback;
    closeConfirm();
    if (fn) fn();
  });

  $("#sudo-cancel").addEventListener("click", () => postAction("sudo_cancel"));
  $("#sudo-form").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const input = $("#sudo-input");
    const pw = input.value;
    input.value = "";
    await postAction("sudo_auth", { password: pw });
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      if (!$("#confirm-modal").hidden) closeConfirm();
      else if (!$("#sudo-modal").hidden) postAction("sudo_cancel");
    }
  });

  // Initial fetch + live SSE stream
  apiFetch("/api/snapshot").then((r) => {
    if (r.status === 401) return;
    if (r.ok && r.data) {
      renderSnapshot(r.data);
    } else if (!r.ok) {
      setBanner((r.data && r.data.error) || `Initial load failed (HTTP ${r.status})`, "warn");
    }
    connectStream();
  });
})();
