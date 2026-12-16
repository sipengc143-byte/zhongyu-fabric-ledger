/* ==================== 账务 Agent 助手前端模块（Phase 1） ==================== */
(function () {
  const agentState = {
    open: false,
    sessionId: "",
    messages: [],
    sessions: [],
    showHistory: false,
    loading: false,
    config: null,
    lastUserId: null,
  };

  function getPeriodLabel() {
    if (app.year && app.month) return `${app.year}年${Number(app.month)}月`;
    if (app.year) return `${app.year}年全年`;
    return "全部时间";
  }

  function updatePeriodChip() {
    const chip = document.getElementById("agentPeriodChip");
    if (chip) chip.textContent = `当前账期：${getPeriodLabel()}`;
  }

  function updateModelPill() {
    const pill = document.getElementById("agentModelPill");
    if (!pill) return;
    const cfg = agentState.config;
    if (!cfg) {
      pill.textContent = "未读取模型状态";
      pill.className = "agent-model-pill";
      return;
    }
    const isDemo = cfg.provider === "demo";
    const isBoss = app.user && app.user.role === "老板";
    if (isDemo) {
      pill.textContent = isBoss ? "本地体验模式 · 点此配置 DeepSeek / 通义千问" : "本地体验模式（免 Key）";
      pill.className = "agent-model-pill is-demo";
    } else {
      const keyHint = cfg.has_api_key ? "" : "（未填 Key）";
      pill.textContent = `${cfg.provider_label || cfg.provider} · ${cfg.model || ""}${keyHint}`;
      pill.className = cfg.has_api_key ? "agent-model-pill is-live" : "agent-model-pill is-warn";
    }
  }

  async function refreshAgentConfig() {
    if (!app.user) return;
    try {
      agentState.config = await api("/api/agent/config");
    } catch (_) {
      agentState.config = null;
    }
    updateModelPill();
  }

  async function loadSessions() {
    if (!app.user) return;
    try {
      const res = await api("/api/agent/sessions");
      agentState.sessions = res.sessions || [];
    } catch (_) {
      agentState.sessions = [];
    }
    renderHistoryPanel();
  }

  function renderHistoryPanel() {
    const panel = document.getElementById("agentHistoryPanel");
    if (!panel) return;
    panel.classList.toggle("hidden", !agentState.showHistory);
    if (!agentState.showHistory) return;

    if (!agentState.sessions.length) {
      panel.innerHTML = `<div class="agent-history-empty">暂无历史对话，发一条消息会自动保存。</div>`;
      return;
    }
    panel.innerHTML = `
      <div class="agent-history-head">最近对话（仅当前账号可见）</div>
      <div class="agent-history-list">
        ${agentState.sessions
          .map(
            (s) => `
          <div class="agent-history-item ${s.id === agentState.sessionId ? "active" : ""}">
            <button type="button" class="agent-history-open" onclick="window._agentOpenSession('${esc(s.id)}')">
              <span class="agent-history-title">${esc(s.title)}</span>
              <span class="agent-history-meta">${esc((s.updated_at || "").slice(5, 16).replace("T", " "))} · ${s.message_count}条</span>
            </button>
            <button type="button" class="agent-history-del" title="删除会话" onclick="window._agentDeleteSession('${esc(s.id)}')">✕</button>
          </div>
        `
          )
          .join("")}
      </div>
    `;
  }

  function renderAgentMarkdown(md) {
    const safe = esc(md || "");
    const lines = safe.split("\n");
    const out = [];
    let inList = false;

    const inlineFmt = (s) =>
      s
        .replace(/`([^`]+)`/g, '<code class="agent-inline-code">$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

    for (const rawLine of lines) {
      const line = rawLine.trimEnd();
      if (!line.trim()) {
        if (inList) {
          out.push("</ul>");
          inList = false;
        }
        continue;
      }
      if (line.startsWith("### ")) {
        if (inList) {
          out.push("</ul>");
          inList = false;
        }
        out.push(`<h4 class="agent-md-h4">${inlineFmt(line.slice(4))}</h4>`);
      } else if (line.startsWith("## ")) {
        if (inList) {
          out.push("</ul>");
          inList = false;
        }
        out.push(`<h3 class="agent-md-h3">${inlineFmt(line.slice(3))}</h3>`);
      } else if (line.startsWith("&gt; ")) {
        if (inList) {
          out.push("</ul>");
          inList = false;
        }
        out.push(`<div class="agent-md-quote">${inlineFmt(line.slice(5))}</div>`);
      } else if (/^\s*[-*]\s+/.test(line)) {
        const isNested = /^\s{2,}[-*]\s+/.test(line);
        const content = line.replace(/^\s*[-*]\s+/, "");
        if (!inList) {
          out.push('<ul class="agent-md-list">');
          inList = true;
        }
        out.push(`<li class="${isNested ? "nested" : ""}">${inlineFmt(content)}</li>`);
      } else {
        if (inList) {
          out.push("</ul>");
          inList = false;
        }
        out.push(`<p class="agent-md-p">${inlineFmt(line)}</p>`);
      }
    }
    if (inList) out.push("</ul>");
    return out.join("");
  }

  function formatTraceArgs(args) {
    if (!args || typeof args !== "object") return "";
    const entries = Object.entries(args).filter(([, v]) => v !== "" && v !== null && v !== undefined && v !== false);
    if (!entries.length) return "无额外筛选参数";
    return entries.map(([k, v]) => `${k}=${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ");
  }

  function renderTraceHtml(trace, usage, isLatest) {
    const steps = Array.isArray(trace) ? trace : [];
    const u = usage || {};
    if (!steps.length && !u.elapsed_ms) return "";

    const tokenTxt = u.total_tokens > 0 ? ` · ${u.total_tokens} Tokens` : "";
    const timeTxt = u.elapsed_ms ? ` · ${u.elapsed_ms}ms` : "";
    const headTitle = steps.length
      ? `查账思考过程 · 调用了 ${steps.length} 个工具${timeTxt}${tokenTxt}`
      : `执行信息 · 未调用工具${timeTxt}${tokenTxt}`;

    const stepsHtml = steps
      .map((st, idx) => {
        const statusCls = st.blocked ? "is-blocked" : st.ok ? "is-ok" : "is-err";
        const statusText = st.blocked ? "权限拦截" : st.ok ? "成功" : "异常";
        const routeBtn =
          st.route_hint && st.route_hint.route
            ? `<button type="button" class="agent-trace-jump" onclick="window._agentJumpRoute('${esc(st.route_hint.route)}')">${esc(st.route_hint.label || "查看对应页面")} →</button>`
            : "";
        return `
          <div class="agent-trace-step">
            <div class="agent-trace-step-top">
              <span class="agent-trace-idx">第 ${idx + 1} 步</span>
              <span class="agent-trace-label">${esc(st.tool_label || st.tool_name)}</span>
              <span class="agent-trace-badge ${statusCls}">${statusText}</span>
              <span class="agent-trace-ms">${st.duration_ms || 0}ms</span>
            </div>
            <div class="agent-trace-args"><code>${esc(st.tool_name)}</code> · ${esc(formatTraceArgs(st.arguments))}</div>
            <div class="agent-trace-summary">${esc(st.summary || "")}</div>
            ${routeBtn ? `<div class="agent-trace-foot">${routeBtn}</div>` : ""}
          </div>
        `;
      })
      .join("");

    return `
      <details class="agent-trace" ${isLatest && steps.length ? "open" : ""}>
        <summary class="agent-trace-toggle">
          <span class="agent-trace-dot"></span>
          <span>${esc(headTitle)}</span>
        </summary>
        <div class="agent-trace-body">
          ${stepsHtml || `<div class="muted">本轮直接回答，未触发数据库查账工具。</div>`}
          <div class="agent-trace-meta">
            模型：<code>${esc(u.model || "-")}</code> ｜ 推理轮次：${u.steps || 1} 轮
          </div>
        </div>
      </details>
    `;
  }

  function getQuickPrompts() {
    const role = (app.user && app.user.role) || "";
    const prompts = [
      "今天有哪些经营预警？",
      "谁欠我们钱最多？",
      "我们欠供应商和染厂多少？",
      "哪些缸号高损耗还没理赔？",
      "主库还有多少白坯库存？",
    ];
    if (role === "仓管") {
      prompts.push("上个月公司毛利和提成多少？（测权限拦截）");
    } else {
      prompts.push("汇总各位业务员的销售利润与提成");
    }
    return prompts;
  }

  function renderMessages() {
    const box = document.getElementById("agentMessages");
    if (!box) return;

    if (!agentState.messages.length && !agentState.loading) {
      const role = (app.user && app.user.role) || "";
      const roleTip =
        role === "仓管"
          ? "当前以 <strong>仓管</strong> 身份登录：可查预警、缸号、库存、往来；系统已在底层自动屏蔽利润与提成数据。"
          : `当前以 <strong>${esc(role || "用户")}</strong> 身份登录：所有数字 100% 实时调用原系统只读接口，绝不修改账本。`;

      box.innerHTML = `
        <div class="agent-welcome">
          <div class="agent-welcome-title">你好，我是众裕账务 Agent 助手</div>
          <p class="agent-welcome-desc">${roleTip}</p>
          <div class="agent-welcome-sub">点下面任意问题马上体验（每次回复都可展开「查账思考过程」）：</div>
          <div class="agent-quick-grid">
            ${getQuickPrompts()
              .map(
                (q) =>
                  `<button type="button" class="agent-quick-chip" onclick="window._agentAskQuick('${esc(q)}')">${esc(q)}</button>`
              )
              .join("")}
          </div>
        </div>
      `;
      return;
    }

    const lastAssistantIdx = (() => {
      for (let i = agentState.messages.length - 1; i >= 0; i--) {
        if (agentState.messages[i].role === "assistant") return i;
      }
      return -1;
    })();

    const html = agentState.messages
      .map((m, idx) => {
        if (m.role === "user") {
          return `
            <div class="agent-msg is-user">
              <div class="agent-bubble-user">${esc(m.content)}</div>
            </div>
          `;
        }
        return `
          <div class="agent-msg is-assistant">
            ${renderTraceHtml(m.trace, m.usage, idx === lastAssistantIdx)}
            <div class="agent-bubble-ai">${renderAgentMarkdown(m.content)}</div>
          </div>
        `;
      })
      .join("");

    const loadingHtml = agentState.loading
      ? `
        <div class="agent-msg is-assistant">
          <div class="agent-thinking-card">
            <span class="alerts-spinner"></span>
            <span>Agent 正在思考并调用账务只读工具查数...</span>
          </div>
        </div>
      `
      : "";

    box.innerHTML = html + loadingHtml;
    box.scrollTop = box.scrollHeight;
  }

  async function sendAgentMessage(rawText) {
    const text = (rawText || "").trim();
    if (!text || agentState.loading) return;

    const input = document.getElementById("agentInput");
    if (input) input.value = "";

    agentState.messages.push({ role: "user", content: text });
    agentState.loading = true;
    const sendBtn = document.getElementById("btnAgentSend");
    if (sendBtn) sendBtn.disabled = true;
    renderMessages();

    try {
      const res = await api("/api/agent/chat", {
        method: "POST",
        body: JSON.stringify({
          message: text,
          session_id: agentState.sessionId,
          year: app.year || "",
          month: app.month || "",
        }),
      });
      if (res.session_id) agentState.sessionId = res.session_id;
      agentState.messages.push({
        role: "assistant",
        content: res.answer || res.error || "无返回内容",
        trace: res.trace || [],
        usage: res.usage || {},
      });
      await loadSessions();
    } catch (err) {
      agentState.messages.push({
        role: "assistant",
        content: `⚠️ 请求失败：${err.message}`,
        trace: [],
        usage: {},
      });
    } finally {
      agentState.loading = false;
      if (sendBtn) sendBtn.disabled = false;
      renderMessages();
    }
  }

  function openAgentDrawer() {
    agentState.open = true;
    document.getElementById("agentDrawerBackdrop")?.classList.remove("hidden");
    document.getElementById("agentDrawer")?.classList.remove("hidden");
    updatePeriodChip();
    refreshAgentConfig();
    renderMessages();
    setTimeout(() => document.getElementById("agentInput")?.focus(), 80);
  }

  function closeAgentDrawer() {
    agentState.open = false;
    agentState.showHistory = false;
    document.getElementById("agentDrawerBackdrop")?.classList.add("hidden");
    document.getElementById("agentDrawer")?.classList.add("hidden");
    document.getElementById("agentHistoryPanel")?.classList.add("hidden");
  }

  window.resetAgentDrawer = function () {
    closeAgentDrawer();
    agentState.sessionId = "";
    agentState.messages = [];
    agentState.sessions = [];
    agentState.config = null;
    agentState.lastUserId = null;
  };

  window.onAgentUserChanged = function () {
    const uid = app.user ? app.user.id : null;
    if (agentState.lastUserId !== uid) {
      agentState.sessionId = "";
      agentState.messages = [];
      agentState.sessions = [];
      agentState.showHistory = false;
      agentState.lastUserId = uid;
    }
    refreshAgentConfig();
    updatePeriodChip();
    if (agentState.open) renderMessages();
  };

  window._agentAskQuick = function (q) {
    sendAgentMessage(q);
  };

  window._agentJumpRoute = function (route) {
    if (!route) return;
    if (app.user && app.user.role === "仓管" && (route === "report-profit" || route === "report-monthly")) {
      toast("仓管角色无权查看利润报表");
      return;
    }
    goRoute(route);
    if (window.innerWidth < 1100) closeAgentDrawer();
  };

  window._agentOpenSession = async function (sid) {
    try {
      const res = await api(`/api/agent/sessions/${encodeURIComponent(sid)}`);
      agentState.sessionId = sid;
      agentState.messages = res.messages || [];
      agentState.showHistory = false;
      renderHistoryPanel();
      renderMessages();
    } catch (err) {
      toast(err.message);
    }
  };

  window._agentDeleteSession = async function (sid) {
    try {
      await api(`/api/agent/sessions/${encodeURIComponent(sid)}`, { method: "DELETE" });
      if (agentState.sessionId === sid) {
        agentState.sessionId = "";
        agentState.messages = [];
      }
      await loadSessions();
      renderMessages();
      toast("对话已删除");
    } catch (err) {
      toast(err.message);
    }
  };

  // ==================== 设置页：账务助手大模型配置 ====================
  window.renderAgentSettingsHtml = function (cfg) {
    const presets = (cfg && cfg.presets) || [];
    const curProvider = (cfg && cfg.provider) || "demo";
    const isDemo = curProvider === "demo";
    const activePreset = presets.find((p) => p.id === curProvider) || {};
    const suggestedModels = activePreset.models || [];

    return `
      <div class="agent-settings-wrap">
        <div class="agent-settings-intro">
          <div>
            <div class="agent-settings-title">账务助手大模型配置（Phase 1 · 纯只读模式）</div>
            <div class="muted">
              支持 <strong>DeepSeek</strong>、<strong>阿里云百炼（通义千问）</strong>及任意 OpenAI 兼容接口；
              配置和 API Key 单独保存在本地 <code>agent_data.db</code>，不进入 Git 也不会随账本备份导出。
            </div>
          </div>
          <span class="tag ${isDemo ? "tag-warn" : cfg.has_api_key ? "tag-ok" : "tag-danger"}">
            ${isDemo ? "当前：本地体验模式" : cfg.has_api_key ? `已配置密钥 (${esc(cfg.api_key_masked)})` : "尚未填写 API Key"}
          </span>
        </div>

        <div class="agent-preset-grid" id="agentPresetGrid">
          ${presets
            .map(
              (p) => `
            <button type="button" class="agent-preset-card ${p.id === curProvider ? "active" : ""}" data-provider="${esc(p.id)}">
              <div class="agent-preset-name">${esc(p.label)}</div>
              <div class="agent-preset-desc">${esc(p.desc)}</div>
            </button>
          `
            )
            .join("")}
        </div>

        <form id="agentConfigForm" class="agent-config-form">
          <input type="hidden" name="provider" id="cfgAgentProvider" value="${esc(curProvider)}" />

          <div class="agent-form-grid" id="agentRemoteFields" style="${isDemo ? "display:none" : ""}">
            <div class="f-col">
              <label>接口地址（Base URL）*</label>
              <input name="base_url" id="cfgAgentBaseUrl" value="${esc(cfg.base_url || "")}" placeholder="如 https://api.deepseek.com/v1" />
            </div>
            <div class="f-col">
              <label>模型名称（Model）*</label>
              <input name="model" id="cfgAgentModel" list="dlAgentModels" value="${esc(cfg.model || "")}" placeholder="如 deepseek-chat / qwen-plus" />
              <datalist id="dlAgentModels">
                ${suggestedModels.map((m) => `<option value="${esc(m)}"></option>`).join("")}
              </datalist>
            </div>
            <div class="f-col agent-col-full">
              <label>
                API Key
                ${cfg.has_api_key ? `<span class="muted">（已保存：<code>${esc(cfg.api_key_masked)}</code>，留空表示沿用旧密钥）</span>` : `<span class="muted">（仅保存在本机 agent_data.db）</span>`}
              </label>
              <div class="agent-key-row">
                <input type="password" name="api_key" id="cfgAgentApiKey" autocomplete="new-password" placeholder="${cfg.has_api_key ? "留空沿用当前已保存密钥，或粘贴新密钥覆盖" : "粘贴平台申请的 sk-... 密钥"}" />
                ${
                  cfg.has_api_key
                    ? `<label class="agent-clear-key"><input type="checkbox" name="clear_api_key" id="cfgAgentClearKey" /> 清空已存密钥</label>`
                    : ""
                }
              </div>
            </div>
          </div>

          <div class="agent-adv-row">
            <div class="f-col">
              <label>单次最大查账步数</label>
              <input type="number" name="max_steps" min="1" max="10" value="${cfg.max_steps || 6}" style="width:110px" />
            </div>
            <div class="f-col">
              <label>严谨度（Temperature）</label>
              <input type="number" name="temperature" min="0" max="1" step="0.1" value="${cfg.temperature ?? 0.2}" style="width:110px" />
            </div>
            <div class="f-col">
              <label>响应超时（秒）</label>
              <input type="number" name="timeout_sec" min="10" max="180" value="${cfg.timeout_sec || 60}" style="width:110px" />
            </div>
          </div>

          <div id="agentTestResult" class="agent-test-result hidden"></div>

          <div class="agent-form-actions">
            <button type="button" class="btn btn-outline" id="btnTestAgentConn">测试连接</button>
            <button type="submit" class="btn btn-navy" id="btnSaveAgentCfg">保存模型配置</button>
            <button type="button" class="btn btn-outline" onclick="document.getElementById('btnOpenAgentDrawer')?.click()">打开账务助手试试</button>
          </div>
        </form>
      </div>
    `;
  };

  window.bindAgentSettingsEvents = function (cfg) {
    const presets = (cfg && cfg.presets) || [];
    const presetMap = Object.fromEntries(presets.map((p) => [p.id, p]));
    const grid = document.getElementById("agentPresetGrid");
    const form = document.getElementById("agentConfigForm");
    if (!grid || !form) return;

    grid.querySelectorAll(".agent-preset-card").forEach((card) => {
      card.addEventListener("click", () => {
        const pid = card.dataset.provider;
        const p = presetMap[pid];
        if (!p) return;
        grid.querySelectorAll(".agent-preset-card").forEach((c) => c.classList.toggle("active", c === card));
        document.getElementById("cfgAgentProvider").value = pid;
        const remoteBox = document.getElementById("agentRemoteFields");
        remoteBox.style.display = pid === "demo" ? "none" : "";

        const urlInput = document.getElementById("cfgAgentBaseUrl");
        const modelInput = document.getElementById("cfgAgentModel");
        const dl = document.getElementById("dlAgentModels");

        if (pid === "deepseek" || pid === "qwen") {
          urlInput.value = p.base_url;
          modelInput.value = p.default_model;
        } else if (pid === "demo") {
          urlInput.value = "";
          modelInput.value = p.default_model;
        }
        if (dl) {
          dl.innerHTML = (p.models || []).map((m) => `<option value="${esc(m)}"></option>`).join("");
        }
      });
    });

    const collectPayload = () => {
      const fd = new FormData(form);
      const clearEl = document.getElementById("cfgAgentClearKey");
      return {
        provider: fd.get("provider"),
        base_url: fd.get("base_url") || "",
        model: fd.get("model") || "",
        api_key: fd.get("api_key") || "",
        clear_api_key: Boolean(clearEl && clearEl.checked),
        max_steps: Number(fd.get("max_steps") || 6),
        temperature: Number(fd.get("temperature") || 0.2),
        timeout_sec: Number(fd.get("timeout_sec") || 60),
      };
    };

    const showTestBanner = (ok, text) => {
      const box = document.getElementById("agentTestResult");
      if (!box) return;
      box.className = `agent-test-result ${ok ? "is-ok" : "is-err"}`;
      box.textContent = text;
    };

    document.getElementById("btnTestAgentConn")?.addEventListener("click", async () => {
      const btn = document.getElementById("btnTestAgentConn");
      btn.disabled = true;
      btn.textContent = "测试中...";
      showTestBanner(true, "正在验证大模型接口连通性...");
      try {
        const res = await api("/api/agent/test", {
          method: "POST",
          body: JSON.stringify(collectPayload()),
        });
        if (res.ok) {
          showTestBanner(true, `连接成功（${res.latency_ms}ms · 模型 ${res.model}）：${res.reply || "正常"}`);
        } else {
          showTestBanner(false, `连接失败：${res.error || "未知错误"}`);
        }
      } catch (err) {
        showTestBanner(false, `测试出错：${err.message}`);
      } finally {
        btn.disabled = false;
        btn.textContent = "测试连接";
      }
    });

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("btnSaveAgentCfg");
      btn.disabled = true;
      try {
        const updated = await api("/api/agent/config", {
          method: "PUT",
          body: JSON.stringify(collectPayload()),
        });
        agentState.config = updated;
        updateModelPill();
        toast("账务助手模型配置已保存");
        renderCurrentRoute();
      } catch (err) {
        toast(err.message);
      } finally {
        btn.disabled = false;
      }
    });
  };

  // ==================== 全局事件绑定 ====================
  document.getElementById("btnOpenAgentDrawer")?.addEventListener("click", () => {
    if (agentState.open) closeAgentDrawer();
    else openAgentDrawer();
  });
  document.getElementById("btnCloseAgentDrawer")?.addEventListener("click", closeAgentDrawer);
  document.getElementById("agentDrawerBackdrop")?.addEventListener("click", closeAgentDrawer);

  document.getElementById("btnAgentNewChat")?.addEventListener("click", () => {
    agentState.sessionId = "";
    agentState.messages = [];
    agentState.showHistory = false;
    renderHistoryPanel();
    renderMessages();
    document.getElementById("agentInput")?.focus();
  });

  document.getElementById("btnAgentHistory")?.addEventListener("click", async () => {
    agentState.showHistory = !agentState.showHistory;
    if (agentState.showHistory) {
      await loadSessions();
    } else {
      renderHistoryPanel();
    }
  });

  document.getElementById("agentModelPill")?.addEventListener("click", () => {
    if (app.user && app.user.role === "老板") {
      app.subState.settingsTab = "agent_ai";
      goRoute("settings");
      closeAgentDrawer();
    }
  });

  document.getElementById("agentComposer")?.addEventListener("submit", (e) => {
    e.preventDefault();
    const input = document.getElementById("agentInput");
    sendAgentMessage(input ? input.value : "");
  });

  document.getElementById("agentInput")?.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendAgentMessage(e.target.value);
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && agentState.open) closeAgentDrawer();
  });

  document.getElementById("globalYear")?.addEventListener("change", updatePeriodChip);
  document.getElementById("globalMonth")?.addEventListener("change", updatePeriodChip);
})();
