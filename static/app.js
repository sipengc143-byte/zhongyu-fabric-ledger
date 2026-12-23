const ROUTE_TITLES = {
  home: "首页 · 经营总览",
  sales: "销售 · 销售出库单",
  purchases: "采购 · 白坯与色布入库",
  "process-overview": "工序总览 · 白坯批次与全链路流水线",
  "grey-stock": "工序1 · 白坯库存与投坯",
  "dye-lots": "工序2 · 染厂工序与染厂仓",
  "finish-lots": "工序3 · 后整工序与后整仓",
  transfers: "调拨与转仓记录",
  "inv-overview": "库存 · 全库总览",
  "inv-warehouses": "库存 · 仓库与加工厂临时库",
  "recon-customers": "往来 · 客户应收",
  "recon-payables": "往来 · 供应商 / 加工厂应付",
  "report-profit": "报表 · 业务利润与业务员提成",
  "report-monthly": "报表 · 月度销售与毛利趋势",
  settings: "设置 · 基础档案与账号权限",
};

const YARD_TO_METER = 0.9144;

const app = {
  user: null,
  route: "home",
  year: "",
  month: "",
  meta: { fabrics: [], partners: [], salespersons: [], warehouses: [], process_prices: [], accounts: [] },
  subState: {
    salesStatus: "",
    purchaseCat: "",
    lotStatus: "",
    manualTransfersOnly: false,
    selectedWarehouseId: null,
    custMode: "ledger",
    custSalesperson: "",
    custBalFilter: "",
    payMode: "ledger",
    payFilter: "",
    payBalFilter: "",
    profitSalesperson: "",
    profitYear: String(new Date().getFullYear()),
    settingsTab: "partners_customer",
    collapsedDyeGroups: {},
  },
};

// ==================== Helpers ====================
function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
function fmtMoney(v) {
  const n = Number(v || 0);
  return n.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}
function fmtNum(v) {
  const n = Number(v || 0);
  if (!n) return "0";
  return Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/\.?0+$/, "");
}
function todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}
function nowDateTimeStr() {
  const d = new Date();
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function numberToChineseRMB(n) {
  let num = Number(n || 0);
  const neg = num < 0;
  num = Math.abs(Math.round(num * 100));
  if (num === 0) return "零元整";
  const digits = ["零", "壹", "贰", "叁", "肆", "伍", "陆", "柒", "捌", "玖"];
  const radices = ["", "拾", "佰", "仟"];
  const bigRadices = ["", "万", "亿", "兆"];
  const integerPart = Math.floor(num / 100);
  const decPart = num % 100;
  const jiao = Math.floor(decPart / 10);
  const fen = decPart % 10;

  let res = "";
  if (integerPart > 0) {
    const intStr = String(integerPart);
    let zeroCount = 0;
    for (let i = 0; i < intStr.length; i++) {
      const p = intStr.length - i - 1;
      const d = Number(intStr[i]);
      const q = Math.floor(p / 4);
      const m = p % 4;
      if (d === 0) {
        zeroCount++;
      } else {
        if (zeroCount > 0) res += digits[0];
        zeroCount = 0;
        res += digits[d] + radices[m];
      }
      if (m === 0 && zeroCount < 4) res += bigRadices[q];
    }
    res += "元";
  }
  if (decPart === 0) {
    res += "整";
  } else {
    if (jiao > 0) res += digits[jiao] + "角";
    else if (integerPart > 0) res += "零";
    if (fen > 0) res += digits[fen] + "分";
  }
  return (neg ? "负" : "") + res;
}
function qsPeriod(extra = {}) {
  const p = new URLSearchParams();
  if (app.year) p.set("year", app.year);
  if (app.month) p.set("month", app.month);
  for (const [k, v] of Object.entries(extra)) {
    if (v !== "" && v !== null && v !== undefined) p.set(k, v);
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add("hidden"), 2600);
}
async function api(url, opts = {}) {
  const token = localStorage.getItem("zy_token") || "";
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (token) headers["X-Session-Token"] = token;
  const res = await fetch(url, {
    credentials: "same-origin",
    ...opts,
    headers,
  });
  let data = {};
  try { data = await res.json(); } catch (_) {}
  if (res.status === 401 && url !== "/api/login" && url !== "/api/me") {
    localStorage.removeItem("zy_token");
    showLogin();
    throw new Error("登录已失效，请重新登录");
  }
  if (!res.ok) throw new Error(data.error || `请求失败 (${res.status})`);
  return data;
}
function openModal(html, sizeClass = "") {
  const dlg = document.getElementById("modalDialog");
  dlg.className = `modal ${sizeClass}`;
  dlg.innerHTML = html;
  document.getElementById("modalBackdrop").classList.remove("hidden");
}
window.closeModal = function () {
  document.getElementById("modalBackdrop").classList.add("hidden");
};

function appleConfirm(message, title = "确认操作", okText = "确认") {
  return new Promise((resolve) => {
    const backdrop = document.getElementById("confirmBackdrop");
    const titleEl = document.getElementById("confirmTitle");
    const msgEl = document.getElementById("confirmMsg");
    const okBtn = document.getElementById("confirmOk");
    const cancelBtn = document.getElementById("confirmCancel");
    titleEl.textContent = title;
    msgEl.textContent = message;
    okBtn.textContent = okText;
    backdrop.classList.remove("hidden");

    const cleanup = (result) => {
      backdrop.classList.add("hidden");
      okBtn.removeEventListener("click", onOk);
      cancelBtn.removeEventListener("click", onCancel);
      backdrop.removeEventListener("click", onBackdrop);
      document.removeEventListener("keydown", onKey);
      resolve(result);
    };
    const onOk = () => cleanup(true);
    const onCancel = () => cleanup(false);
    const onBackdrop = (e) => { if (e.target === backdrop) cleanup(false); };
    const onKey = (e) => {
      if (e.key === "Escape") cleanup(false);
      else if (e.key === "Enter") cleanup(true);
    };
    okBtn.addEventListener("click", onOk);
    cancelBtn.addEventListener("click", onCancel);
    backdrop.addEventListener("click", onBackdrop);
    document.addEventListener("keydown", onKey);
  });
}

window.closePopovers = function () {
  document.querySelectorAll(".popover-menu:not(.hidden)").forEach((m) => m.classList.add("hidden"));
};

window.openActionPopover = function (btn, e) {
  if (e) e.stopPropagation();
  const menu = btn.nextElementSibling;
  if (!menu) return;
  const wasHidden = menu.classList.contains("hidden");
  closePopovers();
  if (!wasHidden) return;
  menu.classList.remove("hidden");
  if (menu.closest(".table-wrap") || menu.closest(".dye-group-card")) {
    menu.style.position = "fixed";
    const rect = btn.getBoundingClientRect();
    const menuH = menu.offsetHeight || 120;
    const spaceBelow = window.innerHeight - rect.bottom;
    const top = spaceBelow < menuH + 14 ? Math.max(8, rect.top - menuH - 6) : rect.bottom + 6;
    menu.style.top = `${top}px`;
    menu.style.right = `${Math.max(8, window.innerWidth - rect.right)}px`;
    menu.style.left = "auto";
  }
};

function renderMoreMenu(itemsHtml) {
  if (!itemsHtml || !itemsHtml.trim()) return "";
  return `<div class="popover-wrap"><button type="button" class="btn btn-xs btn-outline" onclick="openActionPopover(this, event)" title="更多操作">···</button><div class="popover-menu hidden">${itemsHtml}</div></div>`;
}

function getPartnerNames(category, subType = "") {
  return [...new Set(
    (app.meta.partners || [])
      .filter((p) => p.category === category && (!subType || p.sub_type === subType))
      .map((p) => p.name)
      .filter(Boolean)
  )];
}

function renderComboInput({ name = "", className = "", value = "", placeholder = "", required = false, options = [], onchange = "", oninput = "", width = "", addAction = "", addLabel = "" }) {
  const uniq = [...new Set((options || []).filter(Boolean))];
  return `
    <div class="combo-wrap" ${width ? `style="width:${width}"` : ""}>
      <input type="text" class="combo-input ${esc(className)}" ${name ? `name="${esc(name)}"` : ""} value="${esc(value)}"
        placeholder="${esc(placeholder)}" ${required ? "required" : ""}
        autocomplete="off"
        data-combo-options="${esc(JSON.stringify(uniq))}"
        ${addAction ? `data-combo-add-action="${esc(addAction)}" data-combo-add-label="${esc(addLabel)}"` : ""}
        ${onchange ? `onchange="${esc(onchange)}"` : ""}
        onfocus="openComboMenu(this, false)"
        oninput="openComboMenu(this, true);${esc(oninput)}" />
      <button type="button" class="combo-arrow" tabindex="-1" onclick="toggleComboMenu(this, event)" title="展开常用列表">▾</button>
    </div>
  `;
}

function getFabricOptions(extraLots = []) {
  return [...new Set([
    ...(app.meta.fabrics || []).map((f) => f.name),
    ...(extraLots || []).map((l) => l.fabric_name),
  ].filter(Boolean))];
}

let _activeComboInput = null;
function _ensureComboMenu() {
  let el = document.getElementById("comboMenu");
  if (!el) {
    el = document.createElement("div");
    el.id = "comboMenu";
    el.className = "combo-menu hidden";
    document.body.appendChild(el);
  }
  return el;
}

window.closeComboMenu = function () {
  const el = document.getElementById("comboMenu");
  if (el) el.classList.add("hidden");
  _activeComboInput = null;
};

window.openComboMenu = function (input, filterByText = false) {
  const menu = _ensureComboMenu();
  _activeComboInput = input;
  let opts = [];
  try { opts = JSON.parse(input.dataset.comboOptions || "[]"); } catch (_) {}
  const kw = filterByText ? (input.value || "").trim().toLowerCase() : "";
  const shown = kw ? opts.filter((o) => o.toLowerCase().includes(kw)) : opts;
  const addAction = input.dataset.comboAddAction || "";
  const addLabel = input.dataset.comboAddLabel || "";

  let html = shown.length
    ? shown.map((v) => `<button type="button" class="combo-opt" onmousedown="selectComboOption(event,'${esc(v)}')">${esc(v)}</button>`).join("")
    : `<div class="combo-opt-empty">${kw ? `直接使用新名称「${esc(input.value.trim())}」` : "暂无常用项，可直接输入"}</div>`;
  if (addAction) {
    html += `<button type="button" class="combo-opt combo-opt-add" onmousedown="event.preventDefault();closeComboMenu();${addAction}">${esc(addLabel || "＋ 新增")}</button>`;
  }
  menu.innerHTML = html;
  menu.classList.remove("hidden");

  const wrap = input.closest(".combo-wrap") || input;
  const rect = wrap.getBoundingClientRect();
  const menuH = Math.min(240, menu.scrollHeight || 160);
  const spaceBelow = window.innerHeight - rect.bottom;
  const top = spaceBelow < menuH + 12 ? Math.max(8, rect.top - menuH - 4) : rect.bottom + 4;
  menu.style.top = `${top}px`;
  menu.style.left = `${rect.left}px`;
  menu.style.width = `${Math.max(150, rect.width)}px`;
};

window.toggleComboMenu = function (btn, e) {
  if (e) e.stopPropagation();
  const input = btn.closest(".combo-wrap")?.querySelector(".combo-input");
  if (!input) return;
  const menu = _ensureComboMenu();
  if (_activeComboInput === input && !menu.classList.contains("hidden")) {
    closeComboMenu();
    return;
  }
  input.focus();
  openComboMenu(input, false);
};

window.selectComboOption = function (e, val) {
  if (e) e.preventDefault();
  if (!_activeComboInput) return;
  const input = _activeComboInput;
  input.value = val;
  closeComboMenu();
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.dispatchEvent(new Event("change", { bubbles: true }));
};

window.openAddPartnerModal = function (defaultCat = "processor", defaultSub = "染厂") {
  const isCust = defaultCat === "customer";
  openModal(`
    <div class="modal-head"><h3>${isCust ? "新增常用客户" : "新增供应商 / 加工厂"}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitAddPartnerModal(event)">
      <div class="form-grid-2">
        <div class="form-row">
          <label>单位名称 *</label>
          <input type="text" name="name" required placeholder="${isCust ? "如 超越者 / 北京客户" : "如 恒耀 / 和诚福 / 新益"}" />
        </div>
        <div class="form-row">
          <label>单位类型 *</label>
          <select name="kind" required>
            ${isCust
              ? `<option value="customer|公司" selected>客户（公司）</option>`
              : `<option value="supplier|白坯" ${defaultCat === "supplier" && defaultSub === "白坯" ? "selected" : ""}>白坯供应商</option>
                 <option value="supplier|色布" ${defaultCat === "supplier" && defaultSub === "色布" ? "selected" : ""}>色布供应商</option>
                 <option value="processor|染厂" ${defaultCat === "processor" && defaultSub === "染厂" ? "selected" : ""}>染厂（加工厂）</option>
                 <option value="processor|后整" ${defaultCat === "processor" && defaultSub === "后整" ? "selected" : ""}>后整厂（加工厂）</option>`}
          </select>
        </div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>联系电话</label><input type="text" name="phone" placeholder="选填" /></div>
        ${isCust
          ? `<div class="form-row"><label>默认业务员</label><input type="text" name="default_salesperson" list="dlSalespersons" placeholder="选填" /></div>`
          : `<div class="form-row"><label>备注</label><input type="text" name="notes" placeholder="选填，如主营工艺/地址" /></div>`}
      </div>
      <div class="modal-foot">
        <span class="muted">保存后立即出现在录入页的常用快选列表中</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存档案</button></div>
      </div>
    </form>
  `);
};

window.submitAddPartnerModal = async function (e) {
  e.preventDefault();
  const f = e.target;
  const [category, sub_type] = (f.kind.value || "processor|染厂").split("|");
  try {
    await api("/api/settings/partners", {
      method: "POST",
      body: JSON.stringify({
        name: f.name.value.trim(),
        category,
        sub_type,
        phone: (f.phone?.value || "").trim(),
        default_salesperson: (f.default_salesperson?.value || "").trim(),
        notes: (f.notes?.value || "").trim(),
      }),
    });
    closeModal();
    await loadMeta();
    toast(`已新增 ${f.name.value.trim()}（${sub_type}）`);
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.deletePartnerById = async function (id, name, reopenMode = "") {
  if (!(await appleConfirm(`确定删除「${name}」吗？（已录入的历史单据不会受影响，只是从常用列表和档案中移除）`, "删除往来单位", "删除"))) return;
  try {
    await api(`/api/settings/partners/${id}`, { method: "DELETE" });
    await loadMeta();
    toast(`已删除 ${name}`);
    renderCurrentRoute();
    if (reopenMode === "payable" || reopenMode === true) openManagePartnersModal();
    else if (reopenMode === "customer") openManageCustomersModal();
  } catch (err) { toast(err.message); }
};

window.openManageCustomersModal = function () {
  const list = (app.meta.partners || []).filter((p) => p.category === "customer");
  openModal(`
    <div class="modal-head">
      <h3>管理常用客户档案 (${list.length} 家)</h3>
      <button class="link-btn" onclick="closeModal()">✕</button>
    </div>
    <div class="modal-body">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <span class="muted">删除仅移除常用档案，不会删除已有销售或收款单据</span>
        <button type="button" class="btn btn-sm btn-navy" onclick="openAddPartnerModal('customer','公司')">＋ 新增客户</button>
      </div>
      <div class="table-wrap" style="max-height:380px;overflow-y:auto">
        <table class="data-table">
          <thead><tr><th>客户名称</th><th>默认业务员</th><th>电话</th><th>操作</th></tr></thead>
          <tbody>
            ${list.length ? list.map((p) => `
              <tr>
                <td><strong>${esc(p.name)}</strong></td>
                <td class="muted">${esc(p.default_salesperson || "-")}</td>
                <td class="muted">${esc(p.phone || "-")}</td>
                <td>${app.user.role === "老板" ? `<button type="button" class="btn btn-xs btn-danger" onclick="deletePartnerById(${p.id},'${esc(p.name)}','customer')">删除</button>` : `<span class="muted">-</span>`}</td>
              </tr>`).join("") : `<tr><td colspan="4" class="muted" style="text-align:center;padding:20px">暂无客户档案</td></tr>`}
          </tbody>
        </table>
      </div>
      <div class="modal-foot">
        <span></span>
        <button type="button" class="btn btn-outline" onclick="closeModal()">关闭</button>
      </div>
    </div>
  `);
};

window.openAddSalespersonModal = function () {
  openModal(`
    <div class="modal-head"><h3>新增业务员</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitAddSalespersonModal(event)">
      <div class="form-grid-2">
        <div class="form-row"><label>业务员姓名 *</label><input type="text" name="name" required placeholder="如 蔡经理 / 张三" /></div>
        <div class="form-row"><label>联系电话</label><input type="text" name="phone" placeholder="选填" /></div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>提成方式</label><select name="commission_type"><option value="按毛利">按毛利</option><option value="按销售额">按销售额</option></select></div>
        <div class="form-row"><label>提成费率 (%)</label><input type="number" step="0.1" name="commission_rate" value="10" required /></div>
      </div>
      <div class="modal-foot">
        <span class="muted">保存后立即出现在开销售单与客户筛选中</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存业务员</button></div>
      </div>
    </form>
  `);
};

window.submitAddSalespersonModal = async function (e) {
  e.preventDefault();
  const f = e.target;
  try {
    await api("/api/settings/salespersons", {
      method: "POST",
      body: JSON.stringify({
        name: f.name.value.trim(),
        phone: (f.phone.value || "").trim(),
        commission_type: f.commission_type.value,
        commission_rate: Number(f.commission_rate.value || 0),
      }),
    });
    closeModal();
    await loadMeta();
    toast(`已新增业务员 ${f.name.value.trim()}`);
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.deleteSalespersonById = async function (id, name, reopen = false) {
  if (!(await appleConfirm(`确定删除业务员「${name}」吗？（已有销售单记录不会受影响）`, "删除业务员", "删除"))) return;
  try {
    await api(`/api/settings/salespersons/${id}`, { method: "DELETE" });
    await loadMeta();
    toast(`已删除业务员 ${name}`);
    renderCurrentRoute();
    if (reopen) openManageSalespersonsModal();
  } catch (err) { toast(err.message); }
};

window.openManageSalespersonsModal = function () {
  const list = app.meta.salespersons || [];
  openModal(`
    <div class="modal-head">
      <h3>管理业务员档案 (${list.length} 人)</h3>
      <button class="link-btn" onclick="closeModal()">✕</button>
    </div>
    <div class="modal-body">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <span class="muted">可随时增删业务员，历史销售单提成记录不受影响</span>
        <button type="button" class="btn btn-sm btn-navy" onclick="openAddSalespersonModal()">＋ 新增业务员</button>
      </div>
      <div class="table-wrap" style="max-height:380px;overflow-y:auto">
        <table class="data-table">
          <thead><tr><th>姓名</th><th>提成方式</th><th class="num">费率</th><th>电话</th><th>操作</th></tr></thead>
          <tbody>
            ${list.length ? list.map((s) => `
              <tr>
                <td><strong>${esc(s.name)}</strong></td>
                <td>${esc(s.commission_type)}</td>
                <td class="num">${s.commission_rate}%</td>
                <td class="muted">${esc(s.phone || "-")}</td>
                <td>${app.user.role === "老板" ? `<button type="button" class="btn btn-xs btn-danger" onclick="deleteSalespersonById(${s.id},'${esc(s.name)}',true)">删除</button>` : `<span class="muted">-</span>`}</td>
              </tr>`).join("") : `<tr><td colspan="5" class="muted" style="text-align:center;padding:20px">暂无业务员</td></tr>`}
          </tbody>
        </table>
      </div>
      <div class="modal-foot">
        <span></span>
        <button type="button" class="btn btn-outline" onclick="closeModal()">关闭</button>
      </div>
    </div>
  `);
};

window.openManagePartnersModal = function () {
  const list = (app.meta.partners || []).filter((p) => p.category === "supplier" || p.category === "processor");
  openModal(`
    <div class="modal-head">
      <h3>管理供应商与加工厂档案 (${list.length} 家)</h3>
      <button class="link-btn" onclick="closeModal()">✕</button>
    </div>
    <div class="modal-body">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
        <span class="muted">删除仅移除常用档案，不会删除已有采购或加工单据</span>
        <button type="button" class="btn btn-sm btn-navy" onclick="openAddPartnerModal('supplier','白坯')">＋ 新增供应商 / 加工厂</button>
      </div>
      <div class="table-wrap" style="max-height:380px;overflow-y:auto">
        <table class="data-table">
          <thead><tr><th>单位名称</th><th>类型</th><th>电话</th><th>操作</th></tr></thead>
          <tbody>
            ${list.length ? list.map((p) => `
              <tr>
                <td><strong>${esc(p.name)}</strong></td>
                <td><span class="tag ${p.category === "processor" ? "tag-warn" : "tag-navy"}">${esc(p.sub_type || (p.category === "supplier" ? "供应商" : "加工厂"))}</span></td>
                <td class="muted">${esc(p.phone || "-")}</td>
                <td>${app.user.role === "老板" ? `<button type="button" class="btn btn-xs btn-danger" onclick="deletePartnerById(${p.id},'${esc(p.name)}',true)">删除</button>` : `<span class="muted">-</span>`}</td>
              </tr>`).join("") : `<tr><td colspan="4" class="muted" style="text-align:center;padding:20px">暂无供应商或加工厂</td></tr>`}
          </tbody>
        </table>
      </div>
      <div class="modal-foot">
        <span></span>
        <button type="button" class="btn btn-outline" onclick="closeModal()">关闭</button>
      </div>
    </div>
  `);
};

// ==================== Auth & Bootstrap ====================
function showLogin() {
  document.getElementById("appShell").classList.add("hidden");
  document.getElementById("loginScreen").classList.remove("hidden");
}
function showApp() {
  document.getElementById("loginScreen").classList.add("hidden");
  document.getElementById("appShell").classList.remove("hidden");
  document.getElementById("userDisplayName").textContent = app.user.display_name;
  document.getElementById("userRoleBadge").textContent = app.user.role;
  document.getElementById("userAvatar").textContent = (app.user.display_name || "A")[0].toUpperCase();
  document.querySelectorAll("[data-hide-role]").forEach((el) => {
    const hiddenRoles = el.dataset.hideRole.split(",");
    el.classList.toggle("hidden", hiddenRoles.includes(app.user.role));
  });
}

async function loadMeta() {
  const data = await api("/api/meta");
  app.meta = data;
  const fill = (id, list) => {
    document.getElementById(id).innerHTML = list.map((x) => `<option value="${esc(x)}"></option>`).join("");
  };
  fill("dlFabrics", data.fabrics.map((f) => f.name));
  fill("dlCustomers", data.partners.filter((p) => p.category === "customer").map((p) => p.name));
  fill("dlSuppliers", data.partners.filter((p) => p.category === "supplier").map((p) => p.name));
  fill("dlDyeHouses", data.partners.filter((p) => p.category === "processor" && p.sub_type === "染厂").map((p) => p.name));
  fill("dlFinishHouses", data.partners.filter((p) => p.category === "processor" && p.sub_type === "后整").map((p) => p.name));
  fill("dlSalespersons", data.salespersons.map((s) => s.name));
  const gy = document.getElementById("globalYear");
  if (gy) {
    const yrs = getAvailableYears();
    gy.innerHTML = `<option value="">全部年份</option>` + yrs.map((y) => `<option value="${y}">${y}年</option>`).join("");
    gy.value = app.year;
  }
}

function getAvailableYears() {
  if (app.meta && Array.isArray(app.meta.years) && app.meta.years.length) return app.meta.years;
  const cur = new Date().getFullYear();
  return [String(cur + 1), String(cur), String(cur - 1)];
}

window.goRoute = async function (route) {
  app.route = route;
  document.querySelectorAll("#sidebarNav .sb-item").forEach((el) => {
    el.classList.toggle("active", el.dataset.route === route);
  });
  document.getElementById("pageBreadcrumb").textContent = ROUTE_TITLES[route] || route;
  await renderCurrentRoute();
};

async function renderCurrentRoute() {
  const container = document.getElementById("pageContent");
  try {
    if (app.route === "home") await renderHome(container);
    else if (app.route === "sales") await renderSales(container);
    else if (app.route === "purchases") await renderPurchases(container);
    else if (app.route === "process-overview") await renderProcessOverview(container);
    else if (app.route === "grey-stock") await renderGreyStock(container);
    else if (app.route === "dye-lots") await renderDyeLots(container);
    else if (app.route === "finish-lots") await renderFinishLots(container);
    else if (app.route === "transfers") await renderTransfers(container);
    else if (app.route === "inv-overview") await renderInvOverview(container);
    else if (app.route === "inv-warehouses") await renderInvWarehouses(container);
    else if (app.route === "recon-customers") await renderReconCustomers(container);
    else if (app.route === "recon-payables") await renderReconPayables(container);
    else if (app.route === "report-profit") await renderReportProfit(container);
    else if (app.route === "report-monthly") await renderReportMonthly(container);
    else if (app.route === "settings") await renderSettings(container);
  } catch (err) {
    container.innerHTML = `<div class="card card-body text-rose">加载失败：${esc(err.message)}</div>`;
  }
}

// ==================== 1. HOME ====================
let homeAlertsSeq = 0;

const DYE_ALERT_TYPE_LABELS = {
  high_loss: "超耗待理赔",
  overdue: "长期未完工",
  marked_issue: "异常标记",
};

const INV_ALERT_TYPE_LABELS = {
  negative_stock: "负库存",
  pending_shortage: "待发欠料",
  low_stock: "低库存",
  stagnant_stock: "长期积压",
};

function alertSeverityTagClass(severity, fallback = "tag-warn") {
  if (severity === "high" || severity === "critical") return "tag-danger";
  if (severity === "medium") return "tag-warn";
  if (severity === "low") return "tag-navy";
  return fallback;
}

function fmtAlertTime(iso) {
  if (!iso) return "";
  return String(iso).replace("T", " ").slice(0, 16);
}

window.navigateFromAlert = function (route, filter = {}) {
  const targetRoute = ROUTE_TITLES[route] ? route : "home";
  const f = filter && typeof filter === "object" ? filter : {};
  if (targetRoute === "dye-lots") {
    app.subState.lotStatus = typeof f.lotStatus === "string" ? f.lotStatus : "";
  } else if (targetRoute === "sales") {
    app.subState.salesStatus = typeof f.salesStatus === "string" ? f.salesStatus : "";
  } else if (targetRoute === "recon-customers") {
    app.subState.custMode = "ledger";
    app.subState.custBalFilter = "unpaid";
  } else if (targetRoute === "recon-payables") {
    app.subState.payMode = "ledger";
    app.subState.payFilter = "";
    app.subState.payBalFilter = "unpaid";
  } else if (targetRoute === "inv-warehouses" && f.warehouse_id) {
    app.subState.selectedWarehouseId = Number(f.warehouse_id) || null;
  }
  goRoute(targetRoute);
};

function buildAlertActionAttrs(route, filter = {}) {
  const attrs = [`data-alert-route="${esc(route || "")}"`];
  if (filter && typeof filter === "object") {
    if (filter.lotStatus !== undefined && filter.lotStatus !== null) {
      attrs.push(`data-alert-lot-status="${esc(filter.lotStatus)}"`);
    }
    if (filter.salesStatus !== undefined && filter.salesStatus !== null) {
      attrs.push(`data-alert-sales-status="${esc(filter.salesStatus)}"`);
    }
    if (filter.warehouse_id !== undefined && filter.warehouse_id !== null) {
      attrs.push(`data-alert-warehouse-id="${esc(filter.warehouse_id)}"`);
    }
  }
  return attrs.join(" ");
}

function renderHomeAlertsLoadingHtml() {
  return `
    <div class="card alerts-card alerts-loading">
      <div class="card-head alerts-card-head">
        <div class="alerts-head-left">
          <span class="alerts-icon alerts-icon-muted" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 8v4"/><path d="M12 16h.01"/></svg>
          </span>
          <h3>经营异常预警</h3>
          <span class="tag tag-gray">检测中…</span>
        </div>
      </div>
      <div class="alerts-state-body">
        <span class="alerts-spinner" aria-hidden="true"></span>
        <span>正在汇总染缸损耗与工期、往来账款及库存风险…</span>
      </div>
    </div>
  `;
}

function renderHomeAlertsErrorHtml(errMsg) {
  return `
    <div class="card alerts-card alerts-error">
      <div class="card-head alerts-card-head">
        <div class="alerts-head-left">
          <span class="alerts-icon alerts-icon-warn" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
          </span>
          <h3>经营异常预警</h3>
          <span class="tag tag-warn">暂不可用</span>
        </div>
        <button type="button" class="btn btn-xs btn-outline" data-alert-refresh="1">重试</button>
      </div>
      <div class="alerts-state-body">
        <span>预警数据暂时无法加载，不影响下方经营总览使用。</span>
        ${errMsg ? `<span class="muted">(${esc(errMsg)})</span>` : ""}
      </div>
    </div>
  `;
}

function renderHomeAlertsDataHtml(data) {
  const summary = data && data.summary ? data.summary : {};
  const dye = data && data.dye_alerts ? data.dye_alerts : {};
  const recon = data && data.reconciliation_alerts ? data.reconciliation_alerts : {};
  const inv = data && data.inventory_alerts ? data.inventory_alerts : {};

  const dyeItems = Array.isArray(dye.items) ? dye.items : [];
  const topRecv = Array.isArray(recon.top_receivables) ? recon.top_receivables.slice(0, 3) : [];
  const topPay = Array.isArray(recon.top_payables) ? recon.top_payables.slice(0, 3) : [];
  const invItems = Array.isArray(inv.items) ? inv.items : [];

  const dyeCount = Number(summary.dye_count ?? dye.count ?? dyeItems.length ?? 0);
  const reconCount = Number(
    summary.reconciliation_count ??
    recon.count ??
    (Number(recon.receivable_count || 0) + Number(recon.payable_count || 0))
  );
  const invCount = Number(summary.inventory_count ?? inv.count ?? invItems.length ?? 0);
  const totalCount = Number(data && data.total_count !== undefined ? data.total_count : (dyeCount + reconCount + invCount));
  const hasAlerts = Boolean(data && data.has_alerts !== undefined ? data.has_alerts : totalCount > 0) && totalCount > 0;
  const genTime = fmtAlertTime(data && data.generated_at);

  const dyeRoute = dye.target_route || "dye-lots";
  const reconRoute = (Number(recon.receivable_count || 0) === 0 && Number(recon.payable_count || 0) > 0)
    ? "recon-payables"
    : (recon.target_route || "recon-customers");
  const invRoute = inv.target_route || "inv-overview";

  if (!hasAlerts) {
    return `
      <div class="card alerts-card alerts-ok">
        <div class="card-head alerts-card-head">
          <div class="alerts-head-left">
            <span class="alerts-icon alerts-icon-ok" aria-hidden="true">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
            </span>
            <h3>经营异常预警</h3>
            <span class="tag tag-ok">全部正常 · 0 项异常</span>
          </div>
          <div class="alerts-head-right">
            ${genTime ? `<span class="muted">更新于 ${esc(genTime)}</span>` : ""}
            <button type="button" class="btn btn-xs btn-outline" data-alert-refresh="1">刷新</button>
          </div>
        </div>
        <div class="alerts-ok-banner">
          <div class="alerts-ok-copy">
            <div class="alerts-ok-title">经营状态正常，暂无异常预警</div>
            <div class="alerts-ok-sub">染缸损耗与工期、往来应收应付及库存风险均在正常范围内</div>
          </div>
          <div class="alerts-ok-links">
            <button type="button" class="btn btn-xs btn-outline" ${buildAlertActionAttrs(dyeRoute)}>染厂工序</button>
            <button type="button" class="btn btn-xs btn-outline" ${buildAlertActionAttrs(reconRoute)}>往来对账</button>
            <button type="button" class="btn btn-xs btn-outline" ${buildAlertActionAttrs(invRoute)}>库存总览</button>
          </div>
        </div>
      </div>
    `;
  }

  const hasHigh =
    dyeItems.some((x) => x.severity === "high" || x.alert_type === "high_loss") ||
    invItems.some((x) => x.severity === "high" || x.alert_type === "negative_stock" || x.alert_type === "pending_shortage");

  const dyeSubTags = [];
  if (Number(dye.high_loss_count || 0) > 0) dyeSubTags.push(`超耗 ${Number(dye.high_loss_count)}`);
  if (Number(dye.overdue_count || 0) > 0) dyeSubTags.push(`超期 ${Number(dye.overdue_count)}`);
  if (Number(dye.marked_issue_count || 0) > 0) dyeSubTags.push(`异常标记 ${Number(dye.marked_issue_count)}`);

  const invSubTags = [];
  if (Number(inv.negative_stock_count || 0) > 0) invSubTags.push(`负库存 ${Number(inv.negative_stock_count)}`);
  if (Number(inv.pending_shortage_count || 0) > 0) invSubTags.push(`待发欠料 ${Number(inv.pending_shortage_count)}`);
  if (Number(inv.low_stock_count || 0) > 0) invSubTags.push(`低库存 ${Number(inv.low_stock_count)}`);
  if (Number(inv.stagnant_stock_count || 0) > 0) invSubTags.push(`积压 ${Number(inv.stagnant_stock_count)}`);

  const dyeMaxShow = 4;
  const invMaxShow = 4;

  const dyeListHtml = dyeCount === 0
    ? `<div class="alert-col-ok">染缸损耗与工期均正常</div>`
    : `
      <div class="alert-item-list">
        ${dyeItems.slice(0, dyeMaxShow).map((item) => {
          const typeLabel = DYE_ALERT_TYPE_LABELS[item.alert_type] || "染缸异常";
          const tagCls = alertSeverityTagClass(item.severity, "tag-danger");
          const itemRoute = item.target_route || dyeRoute;
          return `
            <button type="button" class="alert-item" ${buildAlertActionAttrs(itemRoute, item.target_filter)}>
              <div class="alert-item-top">
                <div class="alert-item-main">
                  <code>${esc(item.lot_no || "-")}</code>
                  <span class="alert-item-title">${esc(item.fabric_name || "-")}${item.color ? ` · ${esc(item.color)}` : ""}</span>
                </div>
                <span class="tag ${tagCls}">${esc(typeLabel)}</span>
              </div>
              <div class="alert-item-desc">
                ${esc(item.reason || "")}${item.dye_house_name ? ` · ${esc(item.dye_house_name)}` : ""}
              </div>
            </button>
          `;
        }).join("")}
      </div>
      ${dyeItems.length > dyeMaxShow ? `
        <button type="button" class="alert-more-btn" ${buildAlertActionAttrs(dyeRoute)}>
          查看全部 ${dyeCount} 项染缸异常 →
        </button>
      ` : ""}
    `;

  const reconListHtml = reconCount === 0
    ? `<div class="alert-col-ok">应收应付账款均已结清</div>`
    : `
      <div class="alert-recon-section">
        <button type="button" class="alert-subhead" ${buildAlertActionAttrs("recon-customers")}>
          <span>未结应收 Top 3（${Number(recon.receivable_count || 0)} 家）</span>
          <span class="text-orange num">¥${fmtMoney(recon.receivable_total || 0)} →</span>
        </button>
        ${topRecv.length ? `
          <div class="alert-item-list">
            ${topRecv.map((item) => `
              <button type="button" class="alert-item alert-item-compact" ${buildAlertActionAttrs(item.target_route || "recon-customers", item.target_filter)}>
                <div class="alert-item-main">
                  <span class="alert-item-title">${esc(item.partner_name || "-")}</span>
                  <span class="muted">${esc(item.salesperson || item.sub_type || "")}${item.order_count ? ` · ${Number(item.order_count)}单` : ""}</span>
                </div>
                <strong class="alert-amount text-orange num">¥${fmtMoney(item.unpaid_amount)}</strong>
              </button>
            `).join("")}
          </div>
        ` : `<div class="alert-sub-empty">暂无未结应收</div>`}
      </div>
      <div class="alert-recon-section">
        <button type="button" class="alert-subhead" ${buildAlertActionAttrs("recon-payables")}>
          <span>未结应付 Top 3（${Number(recon.payable_count || 0)} 家）</span>
          <span class="text-rose num">¥${fmtMoney(recon.payable_total || 0)} →</span>
        </button>
        ${topPay.length ? `
          <div class="alert-item-list">
            ${topPay.map((item) => `
              <button type="button" class="alert-item alert-item-compact" ${buildAlertActionAttrs(item.target_route || "recon-payables", item.target_filter)}>
                <div class="alert-item-main">
                  <span class="alert-item-title">${esc(item.partner_name || "-")}</span>
                  <span class="tag ${item.category === "processor" ? "tag-warn" : "tag-navy"}">${esc(item.sub_type || "往来")}</span>
                </div>
                <strong class="alert-amount text-rose num">¥${fmtMoney(item.unpaid_amount)}</strong>
              </button>
            `).join("")}
          </div>
        ` : `<div class="alert-sub-empty">暂无未结应付</div>`}
      </div>
    `;

  const invTagCls = (Number(inv.negative_stock_count || 0) > 0 || Number(inv.pending_shortage_count || 0) > 0)
    ? "tag-danger"
    : invCount > 0 ? "tag-warn" : "tag-ok";

  const invListHtml = invCount === 0
    ? `<div class="alert-col-ok">白坯与成品库存均正常</div>`
    : `
      <div class="alert-item-list">
        ${invItems.slice(0, invMaxShow).map((item) => {
          const typeLabel = INV_ALERT_TYPE_LABELS[item.alert_type] || "库存风险";
          const tagCls = alertSeverityTagClass(item.severity, "tag-warn");
          const itemRoute = item.target_route || invRoute;
          return `
            <button type="button" class="alert-item" ${buildAlertActionAttrs(itemRoute, item.target_filter)}>
              <div class="alert-item-top">
                <div class="alert-item-main">
                  ${item.ref_no ? `<code>${esc(item.ref_no)}</code>` : ""}
                  <span class="alert-item-title">${esc(item.fabric_name || "-")}${item.color ? ` · ${esc(item.color)}` : ""}</span>
                </div>
                <span class="tag ${tagCls}">${esc(typeLabel)}</span>
              </div>
              <div class="alert-item-desc">
                ${esc(item.reason || "")}${item.warehouse_name ? ` · ${esc(item.warehouse_name)}` : ""}
              </div>
            </button>
          `;
        }).join("")}
      </div>
      ${invItems.length > invMaxShow ? `
        <button type="button" class="alert-more-btn" ${buildAlertActionAttrs(invRoute)}>
          查看全部 ${invCount} 项库存风险 →
        </button>
      ` : ""}
    `;

  return `
    <div class="card alerts-card alerts-active">
      <div class="card-head alerts-card-head">
        <div class="alerts-head-left">
          <span class="alerts-icon ${hasHigh ? "alerts-icon-danger" : "alerts-icon-warn"}" aria-hidden="true">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>
          </span>
          <h3>经营异常预警</h3>
          <span class="tag ${hasHigh ? "tag-danger" : "tag-warn"}">共 ${totalCount} 项预警</span>
          <div class="alerts-summary-pills">
            <span class="alerts-pill">染缸 ${dyeCount}</span>
            <span class="alerts-pill">往来 ${reconCount}</span>
            <span class="alerts-pill">库存 ${invCount}</span>
          </div>
        </div>
        <div class="alerts-head-right">
          ${genTime ? `<span class="muted">更新于 ${esc(genTime)}</span>` : ""}
          <button type="button" class="btn btn-xs btn-outline" data-alert-refresh="1">刷新</button>
        </div>
      </div>

      <div class="alerts-grid">
        <section class="alert-col">
          <button type="button" class="alert-col-head" ${buildAlertActionAttrs(dyeRoute)}>
            <div class="alert-col-title-row">
              <span class="alert-col-title">染缸异常</span>
              <span class="tag ${dyeCount > 0 ? "tag-danger" : "tag-ok"}">${dyeCount} 项</span>
            </div>
            <span class="alert-col-arrow">→</span>
          </button>
          ${dyeSubTags.length ? `<div class="alert-col-meta">${esc(dyeSubTags.join(" · "))}</div>` : ""}
          <div class="alert-col-body">${dyeListHtml}</div>
        </section>

        <section class="alert-col">
          <button type="button" class="alert-col-head" ${buildAlertActionAttrs(reconRoute)}>
            <div class="alert-col-title-row">
              <span class="alert-col-title">往来账款提醒</span>
              <span class="tag ${reconCount > 0 ? "tag-warn" : "tag-ok"}">${reconCount} 家</span>
            </div>
            <span class="alert-col-arrow">→</span>
          </button>
          ${reconCount > 0 ? `<div class="alert-col-meta">应收 ${Number(recon.receivable_count || 0)} 家 · 应付 ${Number(recon.payable_count || 0)} 家</div>` : ""}
          <div class="alert-col-body">${reconListHtml}</div>
        </section>

        <section class="alert-col">
          <button type="button" class="alert-col-head" ${buildAlertActionAttrs(invRoute)}>
            <div class="alert-col-title-row">
              <span class="alert-col-title">库存 / 欠料风险</span>
              <span class="tag ${invTagCls}">${invCount} 项</span>
            </div>
            <span class="alert-col-arrow">→</span>
          </button>
          ${invSubTags.length ? `<div class="alert-col-meta">${esc(invSubTags.join(" · "))}</div>` : ""}
          <div class="alert-col-body">${invListHtml}</div>
        </section>
      </div>
    </div>
  `;
}

function bindHomeAlertsEvents(slot) {
  if (!slot || slot.dataset.bound === "1") return;
  slot.dataset.bound = "1";
  slot.addEventListener("click", (e) => {
    const refreshBtn = e.target.closest("[data-alert-refresh]");
    if (refreshBtn) {
      loadHomeAlerts(slot);
      return;
    }
    const navBtn = e.target.closest("[data-alert-route]");
    if (!navBtn) return;
    const route = navBtn.dataset.alertRoute || "";
    if (!route) return;
    const filter = {};
    if ("alertLotStatus" in navBtn.dataset) filter.lotStatus = navBtn.dataset.alertLotStatus;
    if ("alertSalesStatus" in navBtn.dataset) filter.salesStatus = navBtn.dataset.alertSalesStatus;
    if ("alertWarehouseId" in navBtn.dataset) filter.warehouse_id = navBtn.dataset.alertWarehouseId;
    navigateFromAlert(route, filter);
  });
}

async function loadHomeAlerts(slot, prefetchedResultPromise = null) {
  if (!slot) return;
  bindHomeAlertsEvents(slot);
  const seq = ++homeAlertsSeq;
  if (!prefetchedResultPromise) {
    slot.innerHTML = renderHomeAlertsLoadingHtml();
  }
  const result = prefetchedResultPromise
    ? await prefetchedResultPromise
    : await api("/api/alerts/summary").then(
        (data) => ({ ok: true, data }),
        (err) => ({ ok: false, err })
      );
  if (seq !== homeAlertsSeq || app.route !== "home" || !slot.isConnected) return;
  if (result.ok) {
    slot.innerHTML = renderHomeAlertsDataHtml(result.data);
  } else {
    const msg = result.err && result.err.message ? result.err.message : "请求失败";
    slot.innerHTML = renderHomeAlertsErrorHtml(msg);
  }
}

function renderOrderStockMatch(o) {
  const ready = Number(o.avail_ready_m || 0);
  const shortM = Number(o.shortage_m || 0);
  const greyM = Number(o.grey_avail_m || 0);
  if (shortM <= 0.01) {
    return `<span class="tag tag-ok">现货充足 · 可直接发完</span>`;
  }
  const greyTip = greyM > 0.01
    ? `<div class="muted" style="font-size:11.5px;margin-top:3px">白坯仓余 ${fmtNum(greyM)}米 可投坯</div>`
    : `<div class="muted" style="font-size:11.5px;margin-top:3px">需采购白坯补货</div>`;
  if (ready > 0.01) {
    return `<div><span class="tag tag-navy">现货先发 ${fmtNum(ready)}米</span> <span class="tag tag-warn">缺口 ${fmtNum(shortM)}米</span></div>${greyTip}`;
  }
  return `<div><span class="tag tag-warn">无现货 · 缺口 ${fmtNum(shortM)}米</span></div>${greyTip}`;
}

async function renderHome(el) {
  const alertsPromise = api("/api/alerts/summary").then(
    (data) => ({ ok: true, data }),
    (err) => ({ ok: false, err })
  );
  const d = await api("/api/dashboard" + qsPeriod());
  const k = d.kpis;
  const hideProfit = app.user.role === "仓管";
  const totalCap = Math.max(1, k.unpaid_recv + k.unpaid_pay + k.total_inv_amt);
  const pRecv = Math.round((k.unpaid_recv / totalCap) * 100);
  const pPay = Math.round((k.unpaid_pay / totalCap) * 100);
  const pInv = Math.max(0, 100 - pRecv - pPay);

  el.innerHTML = `
    <div id="homeAlertsCard">${renderHomeAlertsLoadingHtml()}</div>

    <div class="kpi-strip cols-6">
      <div class="kpi-cell accent-navy">
        <div class="kpi-label">账期销售额</div>
        <div class="kpi-val text-navy"><span class="yen">¥</span>${fmtMoney(k.sales)}</div>
        <div class="kpi-sub">${k.lot_stock_cnt} 缸在册</div>
      </div>
      <div class="kpi-cell accent-emerald">
        <div class="kpi-label">账期毛利</div>
        <div class="kpi-val text-emerald">${hideProfit ? "***" : `<span class="yen">¥</span>${fmtMoney(k.profit)}`}</div>
        <div class="kpi-sub">${hideProfit ? "仓管隐藏" : `毛利率 ${k.margin}% · 提成 ¥${fmtMoney(k.commission)}`}</div>
      </div>
      <div class="kpi-cell accent-orange">
        <div class="kpi-label">应收未收（累计）</div>
        <div class="kpi-val text-orange"><span class="yen">¥</span>${fmtMoney(k.unpaid_recv)}</div>
        <div class="kpi-sub">${k.unpaid_recv_cnt} 家客户有欠款</div>
      </div>
      <div class="kpi-cell accent-rose">
        <div class="kpi-label">应付未付（累计）</div>
        <div class="kpi-val text-rose"><span class="yen">¥</span>${fmtMoney(k.unpaid_pay)}</div>
        <div class="kpi-sub">${k.unpaid_pay_cnt} 家供应商/加工厂</div>
      </div>
      <div class="kpi-cell accent-amber">
        <div class="kpi-label">白坯在库</div>
        <div class="kpi-val">${fmtNum(k.grey_stock_m)} <span class="unit-sm">米</span></div>
        <div class="kpi-sub">占资金 ¥${fmtMoney(k.grey_stock_amt)}</div>
      </div>
      <div class="kpi-cell accent-indigo">
        <div class="kpi-label">总库存金额</div>
        <div class="kpi-val text-navy"><span class="yen">¥</span>${fmtMoney(k.total_inv_amt)}</div>
        <div class="kpi-sub">缸货 ${fmtNum(k.lot_stock_m)}米 · 在厂 ${fmtNum(k.at_factory_m)}米</div>
      </div>
    </div>

    <div class="card capital-bar-card">
      <div class="capital-bar-head">
        <span class="capital-bar-title">资金分布一览</span>
        <div class="capital-legend">
          <span><i class="dot dot-orange"></i>应收未收 ${pRecv}%</span>
          <span><i class="dot dot-rose"></i>应付未付 ${pPay}%</span>
          <span><i class="dot dot-navy"></i>在库货值 ${pInv}%</span>
        </div>
      </div>
      <div class="capital-track">
        <div class="seg seg-orange" style="width:${pRecv}%"></div>
        <div class="seg seg-rose" style="width:${pPay}%"></div>
        <div class="seg seg-navy" style="width:${pInv}%"></div>
      </div>
    </div>

    <div class="tile-grid">
      <button class="action-tile" onclick="openSaleModal()">
        <div class="tile-left">
          <div class="tile-icon ti-navy"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14M5 12h14"/></svg></div>
          <div><div class="tile-title">开销售单</div><div class="tile-sub">细码自动算米数与毛利</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('purchases')">
        <div class="tile-left">
          <div class="tile-icon ti-indigo"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4z"/><path d="M3 6h18"/></svg></div>
          <div><div class="tile-title">采购入库</div><div class="tile-sub">白坯入主库 / 色布直采</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('grey-stock')">
        <div class="tile-left">
          <div class="tile-icon ti-amber"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></svg></div>
          <div><div class="tile-title">投坯转仓</div><div class="tile-sub">白坯发染厂并记损耗</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('inv-warehouses')">
        <div class="tile-left">
          <div class="tile-icon ti-teal"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M3 21h18M5 21V7l7-4 7 4v14"/></svg></div>
          <div><div class="tile-title">仓库与临时库</div><div class="tile-sub">主库 & 各加工厂余布</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('recon-customers')">
        <div class="tile-left">
          <div class="tile-icon ti-orange"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/></svg></div>
          <div><div class="tile-title">客户往来（应收）</div><div class="tile-sub">${k.unpaid_recv_cnt} 家待收款</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('recon-payables')">
        <div class="tile-left">
          <div class="tile-icon ti-rose"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><rect x="2" y="5" width="20" height="14" rx="2"/><path d="M2 10h20"/></svg></div>
          <div><div class="tile-title">供应商 / 加工厂</div><div class="tile-sub">${k.unpaid_pay_cnt} 家待付款</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('dye-lots')">
        <div class="tile-left">
          <div class="tile-icon ti-purple"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/></svg></div>
          <div><div class="tile-title">缸号成本卡</div><div class="tile-sub">完工确认 · 后整 · 损耗率</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
      <button class="action-tile" onclick="goRoute('report-profit')">
        <div class="tile-left">
          <div class="tile-icon ti-emerald"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg></div>
          <div><div class="tile-title">业务利润 & 提成</div><div class="tile-sub">按业务员核算业绩提成</div></div>
        </div><span class="tile-arrow">→</span>
      </button>
    </div>

    ${d.pending_orders && d.pending_orders.length ? `
      <div class="card" style="margin-bottom:16px">
        <div class="card-head">
          <div>
            <h3>待备货 / 待发货客户订单 (${d.pending_orders.length} 单 · 约 ¥${fmtMoney(k.pending_amount || 0)})</h3>
            <div class="muted" style="font-size:12px;margin-top:2px">客户已下单、尚未出库（暂不计入应收与业绩），做好货后点「配缸发货」支持分批出库</div>
          </div>
          <div style="display:flex;gap:8px">
            <button class="btn btn-xs btn-outline" onclick="goRoute('purchases')">去采购白坯</button>
            <button class="btn btn-xs btn-outline" onclick="goRoute('grey-stock')">去投坯染色</button>
          </div>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>单号</th><th>下单日期</th><th>客户</th><th>订购品名 / 色泽</th><th class="num">尚欠待发</th><th>现货与缺口</th><th>操作</th></tr></thead>
            <tbody>
              ${d.pending_orders.map((po) => `
                <tr>
                  <td><code>${esc(po.bill_no)}</code></td>
                  <td>${esc(po.date)}</td>
                  <td><strong>${esc(po.customer_name)}</strong><div class="muted">${esc(po.salesperson_name || "-")}</div></td>
                  <td>${(po.items || []).map((i) => `${esc(i.fabric_name)}${i.color ? ` <span class="tag tag-gray">${esc(i.color)}</span>` : ""} <span class="muted">${fmtNum(i.quantity)}${esc(i.unit)}</span>`).join("<br>")}</td>
                  <td class="num text-orange"><strong>${fmtNum(po.total_qty)} ${esc(po.unit)}</strong><div class="muted">约 ¥${fmtMoney(po.total_amount)}</div></td>
                  <td>${renderOrderStockMatch(po)}</td>
                  <td style="white-space:nowrap">
                    <button class="btn btn-xs btn-navy" onclick="openShipSaleModal(${po.id})">${po.avail_ready_m > 0.01 && po.shortage_m > 0.01 ? "先发现货" : "配缸发货"}</button>
                    <button class="btn btn-xs btn-outline" onclick="openSalePrintPreviewById(${po.id})">打印预览</button>
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>
    ` : ""}

    <div class="grid-2" style="margin-bottom:16px">
      <div class="card">
        <div class="card-head">
          <h3>待收款客户</h3>
          <button class="btn btn-xs btn-outline" onclick="goRoute('recon-customers')">查看全部</button>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>客户</th><th>业务员</th><th class="num">应收未收</th><th>操作</th></tr></thead>
            <tbody>
              ${d.pending_customers.length ? d.pending_customers.map((c) => `
                <tr>
                  <td><strong>${esc(c.partner_name)}</strong></td>
                  <td class="muted">${esc(c.salesperson || "-")}</td>
                  <td class="num text-orange"><strong>${fmtMoney(c.unpaid_amount)}</strong></td>
                  <td style="white-space:nowrap">
                    <button class="btn btn-xs btn-navy" onclick="openPayModal('in','${esc(c.partner_name)}','customer',${c.unpaid_amount})">收款</button>
                    <button class="btn btn-xs btn-outline" onclick="openCustomerOrdersManageModal('${esc(c.partner_name)}')">修改</button>
                    <button class="btn btn-xs btn-outline" onclick="openStatementModal('${esc(c.partner_name)}','customer')">对账</button>
                  </td>
                </tr>`).join("") : `<tr><td colspan="4" class="muted" style="text-align:center;padding:24px">所有客户款项已结清</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>待付款（供应商 / 加工厂）</h3>
          <button class="btn btn-xs btn-outline" onclick="goRoute('recon-payables')">查看全部</button>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>单位名称</th><th>类型</th><th class="num">应付未付</th><th>操作</th></tr></thead>
            <tbody>
              ${(d.pending_payables || []).length ? d.pending_payables.map((p) => `
                <tr>
                  <td><strong>${esc(p.partner_name)}</strong></td>
                  <td><span class="tag ${p.category === "processor" ? "tag-warn" : "tag-navy"}">${esc(p.sub_type)}</span></td>
                  <td class="num text-rose"><strong>${fmtMoney(p.unpaid_amount)}</strong></td>
                  <td style="white-space:nowrap">
                    <button class="btn btn-xs btn-navy" onclick="openPayModal('out','${esc(p.partner_name)}','${esc(p.category)}',${p.unpaid_amount})">付款</button>
                    <button class="btn btn-xs btn-outline" onclick="openStatementModal('${esc(p.partner_name)}','payable')">对账</button>
                  </td>
                </tr>`).join("") : `<tr><td colspan="4" class="muted" style="text-align:center;padding:24px">所有供应商/加工厂款项已结清</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>最近销售单据</h3>
        <button class="btn btn-xs btn-outline" onclick="goRoute('sales')">查看全部</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>单号</th><th>日期</th><th>客户</th><th>业务员</th><th class="num">金额</th><th>状态</th><th>操作</th></tr></thead>
          <tbody>
            ${d.recent_orders.length ? d.recent_orders.map((o) => `
              <tr>
                <td><code>${esc(o.bill_no)}</code></td>
                <td>${esc(o.date)}</td>
                <td><strong>${esc(o.customer_name)}</strong></td>
                <td class="muted">${esc(o.salesperson_name || "-")}</td>
                <td class="num"><strong>${fmtMoney(o.total_amount)}</strong></td>
                <td><span class="tag ${o.status === "已出库" ? "tag-ok" : o.status === "待发货" ? "tag-warn" : "tag-gray"}">${esc(o.status)}</span></td>
                <td style="white-space:nowrap">
                  ${o.status === "待发货" ? `<button class="btn btn-xs btn-navy" onclick="openShipSaleModal(${o.id})">配缸发货</button> ` : ""}
                  ${o.status !== "已红冲" ? `<button class="btn btn-xs btn-outline" onclick="openEditSaleModal(${o.id})">修改</button> ` : ""}
                  <button class="btn btn-xs btn-outline" onclick="openSalePrintPreviewById(${o.id})">打印预览</button>
                </td>
              </tr>`).join("") : `<tr><td colspan="7" class="muted" style="text-align:center;padding:24px">暂无单据</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;

  loadHomeAlerts(el.querySelector("#homeAlertsCard"), alertsPromise);
}

// ==================== 2. SALES ====================
async function renderSales(el) {
  const res = await api("/api/sales" + qsPeriod({ status: app.subState.salesStatus }));
  const orders = res.orders;
  const shipped = orders.filter((o) => o.status === "已出库");
  const pending = orders.filter((o) => o.status === "待发货");
  const totalSales = shipped.reduce((s, o) => s + o.total_amount, 0);
  const totalMeters = shipped.reduce((s, o) => s + o.total_meters, 0);
  const totalProfit = shipped.reduce((s, o) => s + o.gross_profit, 0);
  const totalComm = shipped.reduce((s, o) => s + o.commission_amount, 0);
  const pendingAmt = pending.reduce((s, o) => s + o.total_amount, 0);

  el.innerHTML = `
    <div class="kpi-strip cols-5">
      <div class="kpi-cell"><div class="kpi-label">已出库销售额</div><div class="kpi-val text-navy">${fmtMoney(totalSales)}</div><div class="kpi-sub">${shipped.length} 张已入账</div></div>
      <div class="kpi-cell"><div class="kpi-label">已出库数量</div><div class="kpi-val">${fmtNum(totalMeters)} 米</div><div class="kpi-sub">折合 ${fmtNum(totalMeters / YARD_TO_METER)} 码</div></div>
      <div class="kpi-cell"><div class="kpi-label">已出库毛利</div><div class="kpi-val text-emerald">${fmtMoney(totalProfit)}</div><div class="kpi-sub">毛利率 ${totalSales > 0 ? (totalProfit / totalSales * 100).toFixed(1) : "0.0"}%</div></div>
      <div class="kpi-cell"><div class="kpi-label">业务员提成</div><div class="kpi-val text-orange">${fmtMoney(totalComm)}</div><div class="kpi-sub">仅按已出库单核算</div></div>
      <div class="kpi-cell" style="cursor:pointer" onclick="app.subState.salesStatus='待发货';renderCurrentRoute()">
        <div class="kpi-label">待备货 / 待发货</div>
        <div class="kpi-val ${pending.length ? "text-orange" : "muted"}">${pending.length} 单</div>
        <div class="kpi-sub">${pending.length ? `约 ¥${fmtMoney(pendingAmt)}（不计应收）` : "暂无待发订单"}</div>
      </div>
    </div>

    <div class="card">
      <div class="card-head">
        <div class="seg-tabs">
          ${["", "待发货", "已出库", "已红冲"].map((st) => `
            <button class="seg-tab ${app.subState.salesStatus === st ? "active" : ""}" onclick="app.subState.salesStatus='${st}';renderCurrentRoute()">${st === "待发货" ? "待备货 / 待发货" : (st || "全部")}</button>
          `).join("")}
        </div>
        <button class="btn btn-sm btn-navy" onclick="openSaleModal()">＋ 开销售单</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr><th>单号</th><th>日期</th><th>客户</th><th>业务员</th><th>品名 / 缸号</th><th class="num">数量</th><th class="num">金额</th><th class="num">毛利</th><th class="num">提成</th><th>状态</th><th>操作</th></tr>
          </thead>
          <tbody>
            ${orders.length ? orders.map((o) => `
              <tr>
                <td><code>${esc(o.bill_no)}</code>${o.notes && o.notes.includes("分批出库") ? `<div class="muted" style="font-size:11px">${esc(o.notes.split("·")[0])}</div>` : ""}</td>
                <td>${esc(o.date)}</td>
                <td><strong>${esc(o.customer_name)}</strong></td>
                <td>${esc(o.salesperson_name || "-")}</td>
                <td>${(o.items || []).map((i) => `${esc(i.fabric_name)}${i.color ? ` <span class="tag ${i.grey_purchase_id || i.color === "白坯" ? "tag-warn" : "tag-gray"}">${esc(i.color)}</span>` : ""}${i.lot_no ? ` <span class="tag tag-navy">${esc(i.lot_no)}</span>` : ""}`).join("<br>")}</td>
                <td class="num">${fmtNum(o.total_qty)}${esc(o.unit)}<div class="muted">${o.total_rolls > 0 ? `${fmtNum(o.total_rolls)}支` : (o.status === "待发货" ? "待配缸" : "-")}</div></td>
                <td class="num"><strong>${fmtMoney(o.total_amount)}</strong></td>
                <td class="num ${o.status === "已出库" ? (o.gross_profit >= 0 ? "text-emerald" : "text-rose") : "muted"}">${o.status === "已出库" ? fmtMoney(o.gross_profit) : "待发核算"}</td>
                <td class="num muted">${o.status === "已出库" ? fmtMoney(o.commission_amount) : "-"}</td>
                <td>
                  <span class="tag ${o.status === "已出库" ? "tag-ok" : o.status === "待发货" ? "tag-warn" : "tag-gray"}">${o.status === "待发货" ? "待发货" : esc(o.status)}</span>
                  ${o.status === "待发货" ? `<div style="margin-top:4px">${renderOrderStockMatch(o)}</div>` : ""}
                </td>
                <td style="white-space:nowrap">
                  ${o.status === "待发货" ? `<button class="btn btn-xs btn-navy" onclick="openShipSaleModal(${o.id})">${o.avail_ready_m > 0.01 && o.shortage_m > 0.01 ? "先发现货" : "配缸发货"}</button>` : ""}
                  ${o.status !== "已红冲" ? `<button class="btn btn-xs btn-outline" onclick="openEditSaleModal(${o.id})">修改</button>` : ""}
                  <button class="btn btn-xs btn-outline" onclick="openSalePrintPreviewById(${o.id})">打印预览</button>
                  ${renderMoreMenu(`
                    ${o.status !== "已红冲" ? `<button class="popover-item" onclick="closePopovers();voidSale(${o.id})">红冲作废</button>` : ""}
                    ${app.user.role === "老板" ? `<button class="popover-item danger" onclick="closePopovers();deleteSale(${o.id})">删除单据</button>` : ""}
                  `)}
                </td>
              </tr>`).join("") : `<tr><td colspan="11" class="muted" style="text-align:center;padding:28px">暂无销售单，点击右上角「先接单（待备货）」或「现货开单出库」</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

window.shipSale = function (id) {
  openShipSaleModal(id);
};
window.voidSale = async function (id) {
  if (!(await appleConfirm("红冲将作废此销售单、退回对应缸货库存（若是分批出库单，数量也会自动退回原待发单），确认继续吗？", "红冲销售单", "确认红冲"))) return;
  const res = await api(`/api/sales/${id}/void`, { method: "POST" });
  toast(res && res.restored_parent_bill_no
    ? `已红冲并恢复库存，数量已自动退回原待发单 ${res.restored_parent_bill_no}`
    : "已红冲并恢复库存");
  renderCurrentRoute();
};
window.deleteSale = async function (id) {
  if (!(await appleConfirm("确定彻底删除此销售单吗？已出库的数量将自动退回对应缸号库存及原待发单。", "删除销售单", "彻底删除"))) return;
  try {
    const res = await api(`/api/sales/${id}`, { method: "DELETE" });
    toast(res && res.restored_parent_bill_no
      ? `已删除销售单并恢复库存，数量已自动退回原待发单 ${res.restored_parent_bill_no}`
      : "已删除销售单并恢复库存");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openSalePrintPreviewById = async function (orderId, useOverlay = false) {
  try {
    const res = await api("/api/sales");
    const order = (res.orders || []).find((o) => o.id === orderId);
    if (!order) return toast("未找到该销售单");
    // Query customer's receivable summary for 收款记录
    let paidAmt = 0;
    let unpaidAmt = order.total_amount;
    try {
      const st = await api("/api/reconciliation/statement?partner_type=customer&partner_name=" + encodeURIComponent(order.customer_name));
      if (st) {
        paidAmt = st.total_credit || 0;
        unpaidAmt = Math.max(0, st.ending_balance || 0);
      }
    } catch (_) {}
    openSalePrintPreview(order, paidAmt, unpaidAmt, useOverlay);
  } catch (err) { toast(err.message); }
};

window.closePreviewOverlay = function () {
  document.getElementById("previewBackdrop").classList.add("hidden");
  document.body.classList.remove("has-preview");
};

function parseRollNumbers(text) {
  return String(text || "")
    .trim()
    .split(/[\s,，、;；+\n\r]+/)
    .map((s) => s.trim())
    .filter((s) => s !== "" && !isNaN(Number(s)) && Number(s) > 0);
}

function formatRollDetailsPreview(text, maxShow = 5) {
  const nums = parseRollNumbers(text);
  if (!nums.length) return "";
  const head = nums.slice(0, maxShow).join("、");
  return `细码(${nums.length}支): ${head}${nums.length > maxShow ? "…" : ""}`;
}

function formatRollChunkLines(nums) {
  const lines = [];
  for (let i = 0; i < nums.length; i += 5) {
    const slice = nums.slice(i, i + 5);
    const hasMoreInChunk = i + 5 < nums.length;
    lines.push(slice.join("、") + (hasMoreInChunk ? "、" : ""));
  }
  return lines.join("<br>");
}

window.openSalePrintPreview = function (order, paidAmt = 0, unpaidAmt = 0, useOverlay = false) {
  const rawItems = order.items || [];
  // Merge grey fabric (白坯) lines with the same fabric_name + unit + unit_price into ONE row regardless of supplier/batch
  const items = [];
  const greyMergeMap = new Map();
  rawItems.forEach((it) => {
    const isGrey = Boolean(it.grey_purchase_id) || ["白坯", "白胚"].includes(String(it.color || "").trim());
    if (!isGrey) {
      items.push(it);
      return;
    }
    const key = `${String(it.fabric_name || "").trim().toLowerCase()}|${it.unit || order.unit || "米"}|${Number(it.unit_price || 0)}`;
    if (greyMergeMap.has(key)) {
      const m = greyMergeMap.get(key);
      m.quantity = Math.round((Number(m.quantity || 0) + Number(it.quantity || 0)) * 100) / 100;
      m.amount = Math.round((Number(m.amount || 0) + Number(it.amount || 0)) * 100) / 100;
      m.rolls = Math.round((Number(m.rolls || 0) + Number(it.rolls || 0)) * 100) / 100;
      const d1 = String(m.roll_details || "").trim();
      const d2 = String(it.roll_details || "").trim();
      if (d2) m.roll_details = d1 ? `${d1} ${d2}` : d2;
      if (!m.process_desc && it.process_desc) m.process_desc = it.process_desc;
    } else {
      const clone = { ...it, color: "白坯", _merged_grey: true };
      greyMergeMap.set(key, clone);
      items.push(clone);
    }
  });

  const totalRolls = items.reduce((s, i) => {
    const parsed = parseRollNumbers(i.roll_details);
    return s + (Number(i.rolls || 0) || parsed.length || 0);
  }, 0);
  const totalQty = items.reduce((s, i) => s + Number(i.quantity || 0), 0);
  const totalAmt = Number(order.total_amount || 0);
  const rmbUpper = numberToChineseRMB(totalAmt);
  const maker = localStorage.getItem("zy_print_maker") || "众裕";
  const printTime = nowDateTimeStr();

  const savedPhone = localStorage.getItem("zy_print_phone") || "13559427686";
  const savedAddr = localStorage.getItem("zy_print_addr") || "福建省泉州市石狮市富丰商城二期B1栋3楼320-321号";
  const showFooter = localStorage.getItem("zy_print_footer") !== "0";

  const rowsHtml = items.map((it, idx) => {
    const nums = parseRollNumbers(it.roll_details);
    const rollCount = Number(it.rolls || 0) || nums.length || (Number(it.quantity || 0) > 0 ? 1 : 0);
    const isGreyItem = Boolean(it._merged_grey) || Boolean(it.grey_purchase_id) || ["白坯", "白胚"].includes(String(it.color || "").trim());
    const remarkText = (it.process_desc || "").trim()
      || (isGreyItem
        ? "白坯"
        : (it.lot_no ? (String(it.lot_no).startsWith("缸号") ? it.lot_no : `缸号${it.lot_no}`) : ""));

    // Split every 10 rolls into continuation sub-rows matching the exact standard slip photo!
    const chunks = [];
    if (nums.length) {
      for (let i = 0; i < nums.length; i += 10) chunks.push(nums.slice(i, i + 10));
    } else {
      chunks.push([]);
    }

    return chunks.map((chunk, cIdx) => {
      const rollCellHtml = chunk.length ? formatRollChunkLines(chunk) : (cIdx === 0 ? esc(it.roll_details || fmtNum(it.quantity)) : "");
      if (cIdx === 0) {
        return `
          <tr>
            <td class="c">${idx + 1}</td>
            <td class="c">${esc(it.fabric_name)}</td>
            <td class="c">${esc(it.color || "")}</td>
            <td class="slip-rolls-cell">${rollCellHtml}</td>
            <td class="c">${rollCount ? fmtNum(rollCount) : ""}</td>
            <td class="c">${esc(it.unit || order.unit || "米")}</td>
            <td class="c">${fmtNum(it.quantity)}</td>
            <td class="c">${fmtNum(it.unit_price)}</td>
            <td class="c">${Number(it.amount || 0).toFixed(2)}</td>
            <td class="c">${esc(remarkText)}</td>
          </tr>`;
      }
      return `
        <tr>
          <td></td>
          <td></td>
          <td></td>
          <td class="slip-rolls-cell">${rollCellHtml}</td>
          <td></td>
          <td></td>
          <td></td>
          <td></td>
          <td></td>
          <td></td>
        </tr>`;
    }).join("");
  }).join("");

  const closeFn = useOverlay ? "closePreviewOverlay()" : "closeModal()";
  const slipHtml = `
    <div class="modal-head no-print">
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <h3>销售单打印预览（石狮市众裕布料商行标准格式）</h3>
        <span class="muted">严格按清晰版送货单 1:1 排布（每 5 支换行、满 10 支续行）</span>
      </div>
      <div style="display:flex;gap:8px;align-items:center">
        <button class="btn btn-sm btn-navy" onclick="window.print()">确认打印 / 存 PDF</button>
        <button class="link-btn" onclick="${closeFn}">✕</button>
      </div>
    </div>
    <div class="no-print" style="padding:10px 18px;background:#f8fafc;border-bottom:1px solid var(--border);display:flex;gap:10px;flex-wrap:wrap;align-items:center;font-size:12px">
      <label style="display:inline-flex;align-items:center;gap:4px"><input type="checkbox" ${showFooter ? "checked" : ""} onchange="localStorage.setItem('zy_print_footer',this.checked?'1':'0');document.getElementById('slipFooterBox').style.display=this.checked?'flex':'none'" /> 显示底部联系与签字栏</label>
      <label>订货电话：<input class="input-xs" style="width:125px" value="${esc(savedPhone)}" oninput="localStorage.setItem('zy_print_phone',this.value);document.getElementById('pvPhone').textContent=this.value" /></label>
      <label style="flex:1;min-width:220px">订货地址：<input class="input-xs" style="width:calc(100% - 70px)" value="${esc(savedAddr)}" oninput="localStorage.setItem('zy_print_addr',this.value);document.getElementById('pvAddr').textContent=this.value" /></label>
      <label>制单人：<input class="input-xs" style="width:76px" value="${esc(maker)}" oninput="localStorage.setItem('zy_print_maker',this.value);document.getElementById('pvMaker').textContent=this.value" /></label>
    </div>
    <div class="modal-body print-desk">
      <div class="slip-paper" id="saleSlipPaper">
        <div class="slip-company">石狮市众裕布料商行</div>
        <div class="slip-subtitle">销 售 单</div>
        <div class="slip-meta">
          <div>
            <div>NO.${esc(order.bill_no)}</div>
            <div>客户: ${esc(order.customer_name)}</div>
          </div>
          <div style="text-align:right">
            <div>销售日期: ${esc(order.date)}</div>
          </div>
        </div>

        <table class="slip-table">
          <thead>
            <tr>
              <th style="width:36px">编号</th>
              <th style="width:16%">产品</th>
              <th style="width:7%">颜色</th>
              <th style="width:32%">细码</th>
              <th style="width:44px">匹数</th>
              <th style="width:40px">单位</th>
              <th style="width:62px">总数量</th>
              <th style="width:52px">单价</th>
              <th style="width:84px">金额</th>
              <th style="width:11%">备注</th>
            </tr>
          </thead>
          <tbody>
            ${rowsHtml}
            <tr class="slip-total-row">
              <td></td>
              <td class="c"><strong>合计</strong></td>
              <td></td>
              <td></td>
              <td class="c"><strong>${totalRolls ? fmtNum(totalRolls) : ""}</strong></td>
              <td></td>
              <td class="c"><strong>${fmtNum(totalQty)}</strong></td>
              <td></td>
              <td class="c"><strong>${totalAmt.toFixed(2)}</strong></td>
              <td></td>
            </tr>
            <tr>
              <td colspan="10" class="c" style="padding:7px 8px">
                <strong>合计金额：${esc(rmbUpper)} ${totalAmt.toFixed(2)}</strong>
              </td>
            </tr>
            <tr>
              <td colspan="10" style="padding:6px 8px">
                收款记录：已收款：${Number(paidAmt || 0).toFixed(2)} 未收款：${Number(unpaidAmt || 0).toFixed(2)}
              </td>
            </tr>
            <tr>
              <td colspan="10" style="padding:6px 8px">
                备注：${esc(order.notes || "")}
              </td>
            </tr>
          </tbody>
        </table>

        <div class="slip-footer" id="slipFooterBox" style="display:${showFooter ? "flex" : "none"}">
          <div class="slip-footer-left">
            <div>订货电话：<span id="pvPhone">${esc(savedPhone)}</span></div>
            <div>订货地址：<span id="pvAddr">${esc(savedAddr)}</span></div>
            <div>重点说明：1、如有质量问题，请于七天之内与我司联系，逾期我司概不负责任。</div>
            <div style="padding-left:60px">2、如有质量问题若经裁剪，我司恕不负责。</div>
          </div>
          <div class="slip-footer-right">
            <div>制单人：<span id="pvMaker">${esc(maker)}</span></div>
            <div style="margin-top:8px">收货人(签字)：</div>
            <div style="margin-top:16px">打印时间：${esc(printTime)}</div>
          </div>
        </div>
      </div>
    </div>
  `;
  if (useOverlay) {
    const dlg = document.getElementById("previewDialog");
    dlg.className = "modal modal-xl";
    dlg.innerHTML = slipHtml;
    document.getElementById("previewBackdrop").classList.remove("hidden");
    document.body.classList.add("has-preview");
  } else {
    openModal(slipHtml, "modal-xl");
  }
};

// ==================== 3. PURCHASES ====================
async function renderPurchases(el) {
  const res = await api("/api/purchases" + qsPeriod({ category: app.subState.purchaseCat }));
  const list = res.purchases;
  const totalAmt = list.reduce((s, r) => s + r.amount, 0);
  const totalM = list.reduce((s, r) => s + r.meters, 0);
  const remM = list.filter((r) => r.category === "白坯").reduce((s, r) => s + r.remaining_meters, 0);
  const remAmt = list.filter((r) => r.category === "白坯").reduce((s, r) => s + r.remaining_meters * r.unit_price, 0);

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell"><div class="kpi-label">采购总额</div><div class="kpi-val text-navy">${fmtMoney(totalAmt)}</div><div class="kpi-sub">${list.length} 笔入库</div></div>
      <div class="kpi-cell"><div class="kpi-label">入库米数</div><div class="kpi-val">${fmtNum(totalM)} 米</div></div>
      <div class="kpi-cell"><div class="kpi-label">白坯当前在库</div><div class="kpi-val text-orange">${fmtNum(remM)} 米</div><div class="kpi-sub">待投坯使用</div></div>
      <div class="kpi-cell"><div class="kpi-label">在库白坯货值</div><div class="kpi-val">${fmtMoney(remAmt)}</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <h3>＋ 采购入库（白坯进主库 / 色布直采直接可售）</h3>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <div class="seg-tabs">
            ${["", "白坯", "色布", "小样布费"].map((c) => `
              <button class="seg-tab ${app.subState.purchaseCat === c ? "active" : ""}" onclick="app.subState.purchaseCat='${c}';renderCurrentRoute()">${c || "全部"}</button>
            `).join("")}
          </div>
          <button class="btn btn-sm btn-navy" onclick="openBatchPurchaseModal()">＋ 多供应商批量进白坯</button>
        </div>
      </div>
      <form class="inline-form-bar" id="purchaseQuickForm" onsubmit="submitPurchase(event)">
        <div class="f-col"><label>类别</label><select name="category"><option value="白坯">白坯(待投坯)</option><option value="色布">色布(直采现货)</option><option value="小样布费">小样/版费</option></select></div>
        <div class="f-col"><label>日期</label><input type="date" name="date" value="${todayStr()}" required /></div>
        <div class="f-col"><label>供应商 *</label>${renderComboInput({ name: "supplier_name", placeholder: "选择或输入供应商", required: true, options: getPartnerNames("supplier"), width: "145px", addAction: "openAddPartnerModal('supplier','白坯')", addLabel: "＋ 新增供应商" })}</div>
        <div class="f-col"><label>品名 *</label>${renderComboInput({ name: "fabric_name", placeholder: "选择或输入品名", required: true, options: (app.meta.fabrics || []).map((f) => f.name), width: "160px" })}</div>
        <div class="f-col"><label>支数</label><input type="number" step="0.1" name="rolls" placeholder="支" style="width:65px" /></div>
        <div class="f-col"><label>数量 *</label><input type="number" step="0.01" name="quantity" required placeholder="数量" style="width:90px" /></div>
        <div class="f-col"><label>单位</label><select name="unit"><option value="米">米</option><option value="码">码</option></select></div>
        <div class="f-col"><label>单价 *</label><input type="number" step="0.01" name="unit_price" required placeholder="元" style="width:80px" /></div>
        <div class="f-col"><label>备注</label><input type="text" name="notes" placeholder="选填" style="width:120px" /></div>
        <button type="submit" class="btn btn-sm btn-navy">保存入库</button>
      </form>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>单号</th><th>日期</th><th>类别</th><th>供应商</th><th>品名</th><th>入库仓</th><th class="num">入库米数</th><th class="num">剩余白坯</th><th class="num">单价</th><th class="num">金额</th><th>操作</th></tr></thead>
          <tbody>
            ${list.length ? list.map((r) => `
              <tr>
                <td><code>${esc(r.bill_no)}</code></td>
                <td>${esc(r.date)}</td>
                <td><span class="tag ${r.category === "白坯" ? "tag-navy" : "tag-ok"}">${esc(r.category)}</span></td>
                <td><strong>${esc(r.supplier_name)}</strong></td>
                <td>${esc(r.fabric_name)}</td>
                <td class="muted">${esc(r.warehouse_name)}</td>
                <td class="num">${fmtNum(r.meters)}米<div class="muted">${fmtNum(r.rolls)}支</div></td>
                <td class="num ${r.remaining_meters > 0 ? "text-orange" : "muted"}"><strong>${r.category === "白坯" ? fmtNum(r.remaining_meters) + "米" : "-"}</strong></td>
                <td class="num">${fmtNum(r.unit_price)}</td>
                <td class="num"><strong>${fmtMoney(r.amount)}</strong></td>
                <td style="white-space:nowrap">
                  ${r.category === "白坯" && r.remaining_meters > 0 ? `<button class="btn btn-xs btn-navy" onclick='openThrowModal(${JSON.stringify(r)})'>投坯</button>` : ""}
                  ${renderMoreMenu(`
                    <button class="popover-item" onclick="closePopovers();openPayModal('out','${esc(r.supplier_name)}','supplier',${r.amount})">给供应商付款</button>
                    <button class="popover-item" onclick='closePopovers();openEditPurchaseModal(${JSON.stringify(r)})'>修改采购单</button>
                    ${app.user.role === "老板" ? `<button class="popover-item danger" onclick="closePopovers();deletePurchase(${r.id})">删除单据</button>` : ""}
                  `)}
                </td>
              </tr>`).join("") : `<tr><td colspan="11" class="muted" style="text-align:center;padding:28px">暂无采购记录</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

window.submitPurchase = async function (e) {
  e.preventDefault();
  const f = e.target;
  try {
    await api("/api/purchases", {
      method: "POST",
      body: JSON.stringify({
        category: f.category.value,
        date: f.date.value,
        supplier_name: f.supplier_name.value.trim(),
        fabric_name: f.fabric_name.value.trim(),
        rolls: Number(f.rolls.value || 0),
        quantity: Number(f.quantity.value || 0),
        unit: f.unit.value,
        unit_price: Number(f.unit_price.value || 0),
        notes: f.notes.value.trim(),
      }),
    });
    await loadMeta();
    toast("采购入库成功");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openBatchPurchaseModal = function () {
  openModal(`
    <div class="modal-head">
      <div>
        <h3>多供应商批量进白坯（同品种一次录入多家织布厂）</h3>
        <div class="muted" style="font-size:12px;margin-top:2px">保存后自动拆成独立采购单，各自核算应付账款与独立白坯库存批次</div>
      </div>
      <button class="link-btn" onclick="closeModal()">✕</button>
    </div>
    <form class="modal-body" id="batchPurchaseForm" onsubmit="submitBatchPurchase(event)">
      <div class="form-grid-4">
        <div class="form-row"><label>入库日期 *</label><input type="date" name="date" value="${todayStr()}" required /></div>
        <div class="form-row"><label>类别</label><select name="category"><option value="白坯" selected>白坯(待投坯/直售)</option><option value="色布">色布(直采现货)</option></select></div>
        <div class="form-row"><label>统一品名 *</label>${renderComboInput({ name: "fabric_name", placeholder: "选择或输入品名", required: true, options: (app.meta.fabrics || []).map((f) => f.name) })}</div>
        <div class="form-row"><label>计价单位</label><select name="unit" onchange="recalcBatchPurchase()"><option value="米">米</option><option value="码">码</option></select></div>
      </div>
      <div style="display:flex;justify-content:space-between;align-items:center;margin:8px 0">
        <strong style="font-size:13px">各供应商采购明细</strong>
        <button type="button" class="btn btn-xs btn-outline" onclick="addBatchPurchaseRow()">＋ 加一家供应商</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="min-width:170px">供应商 *</th>
              <th style="width:70px">支数</th>
              <th style="width:96px">数量 *</th>
              <th style="width:86px">单价(元) *</th>
              <th class="num" style="width:96px">金额</th>
              <th>备注</th>
              <th style="width:28px"></th>
            </tr>
          </thead>
          <tbody id="batchPurchaseBody"></tbody>
        </table>
      </div>
      <div class="modal-foot" style="margin-top:14px">
        <div id="batchPurchaseSummary" class="muted" style="font-size:12.5px"></div>
        <div>
          <button type="button" class="btn btn-outline" onclick="closeModal()">取消</button>
          <button type="submit" class="btn btn-navy">全部保存入库</button>
        </div>
      </div>
    </form>
  `, "wide");
  addBatchPurchaseRow();
  addBatchPurchaseRow();
};

window.addBatchPurchaseRow = function () {
  const tbody = document.getElementById("batchPurchaseBody");
  if (!tbody) return;
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td>${renderComboInput({ className: "bp-sup", placeholder: "选择或输入供应商", required: true, options: getPartnerNames("supplier"), width: "165px", addAction: "openAddPartnerModal('supplier','白坯')", addLabel: "＋ 新增供应商" })}</td>
    <td><input class="bp-rolls" type="number" step="0.1" value="0" style="width:62px" /></td>
    <td><input class="bp-qty" type="number" step="0.01" required placeholder="数量" style="width:88px" oninput="recalcBatchPurchase()" /></td>
    <td><input class="bp-price" type="number" step="0.01" required placeholder="元" style="width:78px" oninput="recalcBatchPurchase()" /></td>
    <td class="num bp-amt"><strong>0.00</strong></td>
    <td><input class="bp-notes" placeholder="选填" style="width:100%" /></td>
    <td><button type="button" class="link-btn" onclick="this.closest('tr').remove();recalcBatchPurchase()">✕</button></td>
  `;
  tbody.appendChild(tr);
  recalcBatchPurchase();
};

window.recalcBatchPurchase = function () {
  const f = document.getElementById("batchPurchaseForm");
  if (!f) return;
  const unit = f.unit.value || "米";
  let cnt = 0, totQty = 0, totAmt = 0;
  f.querySelectorAll("#batchPurchaseBody tr").forEach((tr) => {
    const q = Number(tr.querySelector(".bp-qty")?.value || 0);
    const p = Number(tr.querySelector(".bp-price")?.value || 0);
    const amt = Math.round(q * p * 100) / 100;
    const amtEl = tr.querySelector(".bp-amt");
    if (amtEl) amtEl.innerHTML = `<strong>${fmtMoney(amt)}</strong>`;
    if (q > 0) cnt += 1;
    totQty += q;
    totAmt += amt;
  });
  const el = document.getElementById("batchPurchaseSummary");
  if (el) {
    const totM = unit === "码" ? Math.round(totQty * YARD_TO_METER * 100) / 100 : Math.round(totQty * 100) / 100;
    el.innerHTML = `共 <strong>${cnt} 家</strong> 供应商 · 合计 <strong>${fmtNum(totQty)} ${esc(unit)}</strong>${unit === "码" ? ` (折合 ${fmtNum(totM)}米)` : ""} · 总金额 <strong class="text-navy">¥${fmtMoney(totAmt)}</strong>`;
  }
};

window.submitBatchPurchase = async function (e) {
  e.preventDefault();
  const f = e.target;
  const items = [];
  f.querySelectorAll("#batchPurchaseBody tr").forEach((tr) => {
    const supplier_name = (tr.querySelector(".bp-sup")?.value || "").trim();
    const quantity = Number(tr.querySelector(".bp-qty")?.value || 0);
    if (!supplier_name && quantity <= 0) return;
    items.push({
      supplier_name,
      rolls: Number(tr.querySelector(".bp-rolls")?.value || 0),
      quantity,
      unit_price: Number(tr.querySelector(".bp-price")?.value || 0),
      notes: (tr.querySelector(".bp-notes")?.value || "").trim(),
    });
  });
  if (!items.length) return toast("请至少填写一家供应商和数量");
  try {
    const res = await api("/api/purchases/batch", {
      method: "POST",
      body: JSON.stringify({
        date: f.date.value,
        category: f.category.value,
        fabric_name: f.fabric_name.value.trim(),
        unit: f.unit.value,
        items,
      }),
    });
    closeModal();
    await loadMeta();
    toast(`批量入库成功！已生成 ${res.count} 张独立采购单并更新各自白坯库存与应付`);
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.openEditPurchaseModal = function (gp) {
  openModal(`
    <div class="modal-head"><h3>修改采购入库单 · ${esc(gp.bill_no)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitEditPurchase(event, ${gp.id})">
      <div style="background:var(--ice);padding:9px 12px;border-radius:6px;margin-bottom:12px;font-size:12px">
        类别：<strong>${esc(gp.category)}</strong>${gp.category === "白坯" ? ` · 已投坯领用 <strong>${fmtNum(gp.used_meters)} 米</strong>（修改后的入库米数不能小于此值；修改单价会自动同步重算关联缸号成本）` : ""}
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>日期 *</label><input type="date" name="date" value="${esc(gp.date)}" required /></div>
        <div class="form-row"><label>供应商 *</label>${renderComboInput({ name: "supplier_name", value: gp.supplier_name, required: true, options: getPartnerNames("supplier") })}</div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>品名 *</label>${renderComboInput({ name: "fabric_name", value: gp.fabric_name, required: true, options: (app.meta.fabrics || []).map((f) => f.name) })}</div>
        <div class="form-row"><label>支数</label><input type="number" step="0.1" name="rolls" value="${gp.rolls || 0}" /></div>
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>入库数量 *</label><input type="number" step="0.01" name="quantity" value="${gp.quantity}" required /></div>
        <div class="form-row"><label>单位</label><select name="unit"><option value="米" ${gp.unit === "米" ? "selected" : ""}>米</option><option value="码" ${gp.unit === "码" ? "selected" : ""}>码</option></select></div>
        <div class="form-row"><label>单价（元）*</label><input type="number" step="0.01" name="unit_price" value="${gp.unit_price}" required /></div>
      </div>
      <div class="form-row"><label>备注</label><input type="text" name="notes" value="${esc(gp.notes || "")}" /></div>
      <div class="modal-foot">
        <span></span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存修改</button></div>
      </div>
    </form>
  `);
};
window.submitEditPurchase = async function (e, id) {
  e.preventDefault();
  const f = e.target;
  try {
    await api(`/api/purchases/${id}`, {
      method: "PUT",
      body: JSON.stringify({
        date: f.date.value,
        supplier_name: f.supplier_name.value.trim(),
        fabric_name: f.fabric_name.value.trim(),
        rolls: Number(f.rolls.value || 0),
        quantity: Number(f.quantity.value),
        unit: f.unit.value,
        unit_price: Number(f.unit_price.value),
        notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    await loadMeta();
    toast("采购单修改成功");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.deletePurchase = async function (id) {
  if (!(await appleConfirm("确定删除此采购单吗？此操作无法撤销。", "删除采购单", "删除"))) return;
  await api(`/api/purchases/${id}`, { method: "DELETE" });
  toast("已删除");
  renderCurrentRoute();
};

// ==================== 3.5 PROCESS OVERVIEW (工序总览：按白坯批次 → 子订单流水线) ====================
function renderLotFlowChain(l) {
  const nodes = [];
  const curWh = l.warehouse_name || "";
  const curStock = Number(l.stock_meters || 0);
  const steps = l.steps || [];

  nodes.push(`
    <div class="flow-node fn-grey">
      <div class="fn-t">投坯用料</div>
      <div class="fn-v">投入 ${fmtNum(l.grey_meters)} 米</div>
      <div class="fn-t" style="margin-top:2px">已从白坯仓扣减</div>
    </div>
  `);

  if (l.dye_house_name) {
    const isHere = curWh.startsWith(l.dye_house_name) && l.warehouse_type === "染厂仓";
    const dyeVal = l.finished_meters > 0
      ? `产出 ${fmtNum(l.finished_meters)} 米 <span class="${l.loss_rate >= 20 ? "text-rose" : "muted"}">(损${l.loss_rate}%)</span>`
      : `<span class="text-orange">染色中</span>`;
    const whLine = isHere
      ? `<div class="fn-stock active-stock">${esc(curWh)} 实存 <strong>${fmtNum(curStock)}米</strong></div>`
      : `<div class="fn-stock empty-stock">${esc(l.dye_house_name)}仓 实存 0米（已转出）</div>`;
    nodes.push(`
      <div class="flow-node fn-dye">
        <div class="fn-t">染厂 · ${esc(l.dye_house_name)}</div>
        <div class="fn-v">${dyeVal}</div>
        ${whLine}
      </div>
    `);
  }

  steps.forEach((s, idx) => {
    const isLastStep = idx === steps.length - 1;
    const isHere = isLastStep && curWh.startsWith(s.finish_house_name) && l.warehouse_type === "后整仓";
    const finVal = s.output_meters > 0
      ? `投${fmtNum(s.input_meters)}→出<strong>${fmtNum(s.output_meters)}米</strong> <span class="${Math.abs(s.loss_rate) >= 5 ? "text-rose" : "muted"}">(损${s.loss_rate}%)</span>`
      : `<span class="text-orange">后整中(投${fmtNum(s.input_meters)}米)</span>`;
    const whLine = isHere
      ? `<div class="fn-stock active-stock">${esc(curWh)} 实存 <strong>${fmtNum(curStock)}米</strong></div>`
      : `<div class="fn-stock empty-stock">${esc(s.finish_house_name)}仓 实存 0米（已转出）</div>`;
    nodes.push(`
      <div class="flow-node fn-finish">
        <div class="fn-t">第${s.step_no}道 · ${esc(s.finish_house_name)} (${esc(s.process_name || "后整")})</div>
        <div class="fn-v">${finVal}</div>
        ${whLine}
      </div>
    `);
  });

  const salesBadge = (l.sales && l.sales.length)
    ? `<div class="fn-t" style="margin-top:2px;color:var(--emerald)">售给：${l.sales.map((s) => `${esc(s.customer_name)}(${fmtNum(s.quantity)}${esc(s.unit)})`).join("、")}</div>`
    : "";
  const mainStockLine = l.warehouse_type === "主库"
    ? `<div class="fn-stock active-stock">主库 实存 <strong>${fmtNum(curStock)}米</strong></div>`
    : `<div class="fn-stock empty-stock">当前停在 ${esc(curWh)} (${fmtNum(curStock)}米)</div>`;
  nodes.push(`
    <div class="flow-node fn-out">
      <div class="fn-t">销售与主库</div>
      <div class="fn-v">已售 <strong>${fmtNum(l.sold_meters)}米</strong></div>
      ${mainStockLine}
      ${salesBadge}
    </div>
  `);
  return nodes.join(`<span class="flow-arrow">→</span>`);
}

window.toggleGreyGroup = function (gpId) {
  const body = document.getElementById(`gp-children-${gpId}`);
  const icon = document.getElementById(`gp-arrow-${gpId}`);
  if (!body) return;
  const hidden = body.classList.toggle("hidden");
  if (icon) icon.textContent = hidden ? "▶" : "▼";
};

async function renderProcessOverview(el) {
  const res = await api("/api/process-overview");
  const ps = res.summary || {};
  const groups = res.grey_groups || [];
  const standalone = res.standalone_lots || [];

  el.innerHTML = `
    <div class="card">
      <div class="card-head">
        <h3>全局生产工序流水线</h3>
        <div style="display:flex;gap:6px">
          <button class="btn btn-xs btn-outline" onclick="goRoute('purchases')">＋ 采购白坯</button>
          <button class="btn btn-xs btn-outline" onclick="goRoute('dye-lots')">染厂工序</button>
          <button class="btn btn-xs btn-outline" onclick="goRoute('finish-lots')">后整工序</button>
        </div>
      </div>
      <div class="card-body">
        <div class="pipeline-summary" style="margin-bottom:0">
          <div class="ps-stage ps-grey" onclick="goRoute('grey-stock')">
            <div class="ps-step">工序 1 · 白坯仓</div>
            <div class="ps-main">剩 ${fmtNum(ps.grey_rem)} <span>米</span></div>
            <div class="ps-sub">进仓 ${fmtNum(ps.grey_in)} 米 · 已投染厂 ${fmtNum(ps.thrown)} 米</div>
          </div>
          <div class="ps-arrow">➜</div>
          <div class="ps-stage ps-dye" onclick="goRoute('dye-lots')">
            <div class="ps-step">工序 2 · 染厂仓</div>
            <div class="ps-main">剩 ${fmtNum(ps.dye_wh_rem)} <span>米</span></div>
            <div class="ps-sub">投坯 ${fmtNum(ps.thrown)} → 染出 ${fmtNum(ps.dyed_out)}米 (损${ps.dye_avg_loss || 0}%)</div>
          </div>
          <div class="ps-arrow">➜</div>
          <div class="ps-stage ps-finish" onclick="goRoute('finish-lots')">
            <div class="ps-step">工序 3 · 后整仓 (${ps.finish_steps_cnt || 0} 道)</div>
            <div class="ps-main">剩 ${fmtNum(ps.fin_wh_rem)} <span>米</span></div>
            <div class="ps-sub">投入 ${fmtNum(ps.finish_in)} → 产出 ${fmtNum(ps.finish_out)}米 (损${ps.finish_avg_loss || 0}%)</div>
          </div>
          <div class="ps-arrow">➜</div>
          <div class="ps-stage ps-out" onclick="goRoute('sales')">
            <div class="ps-step">工序 4 · 成品主库 & 销售</div>
            <div class="ps-main">已售 ${fmtNum(ps.sold_m)} <span>米</span></div>
            <div class="ps-sub">成品主库余 ${fmtNum(ps.main_wh_rem)} 米 · 全厂结存 ${fmtNum(ps.stock_m)} 米</div>
          </div>
        </div>
      </div>
    </div>

    <div class="gp-tree-list">
      ${groups.length ? groups.map((gp) => {
        const pctUsed = gp.meters > 0 ? Math.min(100, Math.round(gp.used_meters / gp.meters * 100)) : 0;
        const whMap = new Map();
        gp.lots.forEach((l) => {
          if (l.status !== "已清空" && Number(l.stock_meters || 0) > 0.01) {
            whMap.set(l.warehouse_name, (whMap.get(l.warehouse_name) || 0) + Number(l.stock_meters || 0));
          }
        });
        const whBadges = Array.from(whMap.entries())
          .map(([wname, m]) => `<span><strong>${esc(wname)}：</strong><b class="text-navy">${fmtNum(m)}米</b></span>`)
          .join("");
        const gSold = gp.lots.reduce((s, l) => s + Number(l.sold_meters || 0), 0);
        return `
          <div class="card gp-group-card">
            <div class="gp-parent-head" onclick="toggleGreyGroup(${gp.id})">
              <div class="gp-parent-left">
                <span class="gp-arrow" id="gp-arrow-${gp.id}">▼</span>
                <code><strong>${esc(gp.bill_no)}</strong></code>
                <strong style="font-size:15px;color:var(--navy)">${esc(gp.fabric_name)}</strong>
                <span class="tag tag-navy">${esc(gp.supplier_name)}</span>
                <span class="muted">${esc(gp.date)} · ${fmtNum(gp.rolls)}支 · 单价 ¥${fmtNum(gp.unit_price)}</span>
              </div>
              <div class="gp-parent-right">
                <div class="gp-stat"><span class="muted">进仓白坯</span><strong>${fmtNum(gp.meters)} 米</strong></div>
                <div class="gp-stat"><span class="muted">已投坯 (${pctUsed}%)</span><strong class="text-navy">${fmtNum(gp.used_meters)} 米</strong></div>
                <div class="gp-stat"><span class="muted">白坯仓剩余</span><strong class="${gp.remaining_meters > 0 ? "text-orange" : "muted"}">${fmtNum(gp.remaining_meters)} 米</strong></div>
                <div class="gp-stat"><span class="muted">使用订单</span><strong>${gp.lots.length} 缸</strong></div>
                ${gp.remaining_meters > 0 ? `<button class="btn btn-xs btn-navy" onclick='event.stopPropagation();openThrowModal(${JSON.stringify(gp)})'>＋ 投坯</button>` : `<span class="tag tag-ok">已投完</span>`}
              </div>
            </div>
            <div class="gp-stage-strip">
              <span><strong>各临时仓实时库存：</strong></span>
              <span>白坯主库：<b class="${gp.remaining_meters > 0 ? "text-orange" : "muted"}">${fmtNum(gp.remaining_meters)}米</b></span>
              ${whBadges || `<span class="muted">加工厂临时仓均已清空</span>`}
              <span>累计已售：<b class="text-emerald">${fmtNum(gSold)}米</b></span>
            </div>
            <div class="gp-children" id="gp-children-${gp.id}">
              ${gp.lots.length ? gp.lots.map((l) => `
                <div class="lot-flow-row child-lot-row">
                  <div class="lot-flow-meta">
                    <div>
                      <span class="tree-branch">└</span>
                      <code class="lot-link" title="点击查缸号全流程" onclick="openLotTraceModal(${l.id}, true)"><strong>${esc(l.lot_no)}</strong></code>
                      ${l.color ? `<span class="tag tag-gray">${esc(l.color)}</span>` : ""}
                      <span class="tag ${l.status === "在售" ? "tag-ok" : l.status === "已清空" ? "tag-gray" : "tag-warn"}">${esc(l.status)}</span>
                    </div>
                    <div class="muted" style="margin-top:3px;padding-left:16px">
                      经过 ${(l.dye_house_name ? 1 : 0) + (l.steps ? l.steps.length : 0)} 道加工 · 成本 ¥${l.unit_cost.toFixed(2)}/米
                    </div>
                  </div>
                  <div class="lot-flow-chain">${renderLotFlowChain(l)}</div>
                </div>
              `).join("") : `<div class="muted" style="padding:12px 20px">这批白坯尚未投坯使用，点击右上角「＋ 投坯」开始下缸加工</div>`}
            </div>
          </div>
        `;
      }).join("") : `<div class="card card-body muted" style="text-align:center;padding:36px">暂无白坯采购批次，请先去「采购入库」录入白坯</div>`}

      ${standalone.length ? `
        <div class="card gp-group-card">
          <div class="gp-parent-head">
            <div class="gp-parent-left">
              <strong style="color:var(--navy)">直采色布 / 其他独立批次 (${standalone.length} 批)</strong>
            </div>
          </div>
          <div class="gp-children">
            ${standalone.map((l) => `
              <div class="lot-flow-row child-lot-row">
                <div class="lot-flow-meta">
                  <div><code class="lot-link" title="点击查缸号全流程" onclick="openLotTraceModal(${l.id}, true)"><strong>${esc(l.lot_no)}</strong></code> <strong>${esc(l.fabric_name)}</strong> ${l.color ? `<span class="tag tag-gray">${esc(l.color)}</span>` : ""}</div>
                  <div class="muted" style="margin-top:2px">状态：${esc(l.status)} · 成本 ¥${l.unit_cost.toFixed(2)}/米</div>
                </div>
                <div class="lot-flow-chain">${renderLotFlowChain(l)}</div>
              </div>
            `).join("")}
          </div>
        </div>
      ` : ""}
    </div>
  `;
}

// ==================== 4. GREY STOCK & THROW ====================
async function renderGreyStock(el) {
  const res = await api("/api/grey-inventory");
  const allItems = res.items || [];
  app._greyStockItems = allItems;
  const fabFilter = app.subState.greyFabricFilter || "";
  const supFilter = app.subState.greySupplierFilter || "";

  const fabNames = Array.from(new Set(allItems.map((r) => r.fabric_name).filter(Boolean)));
  const supNames = Array.from(new Set(allItems.map((r) => r.supplier_name).filter(Boolean)));
  const items = allItems.filter((r) =>
    (!fabFilter || r.fabric_name === fabFilter) && (!supFilter || r.supplier_name === supFilter)
  );

  const totalM = items.reduce((s, r) => s + r.remaining_meters, 0);
  const totalAmt = items.reduce((s, r) => s + r.remaining_amount, 0);
  const avgPrice = totalM > 0 ? totalAmt / totalM : 0;

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell"><div class="kpi-label">在库白坯批次</div><div class="kpi-val text-navy">${items.length} 批</div></div>
      <div class="kpi-cell"><div class="kpi-label">可用白坯米数</div><div class="kpi-val text-orange">${fmtNum(totalM)} 米</div><div class="kpi-sub">支持单批投坯或跨批合并拼缸</div></div>
      <div class="kpi-cell"><div class="kpi-label">在库白坯资金</div><div class="kpi-val">${fmtMoney(totalAmt)} 元</div></div>
      <div class="kpi-cell"><div class="kpi-label">平均白坯单价</div><div class="kpi-val">${avgPrice.toFixed(2)} 元/米</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <h3>白坯库存明细</h3>
          <select class="input-xs" onchange="app.subState.greyFabricFilter=this.value;renderCurrentRoute()">
            <option value="">全部品名 (${fabNames.length})</option>
            ${fabNames.map((fn) => `<option value="${esc(fn)}" ${fabFilter === fn ? "selected" : ""}>${esc(fn)}</option>`).join("")}
          </select>
          <select class="input-xs" onchange="app.subState.greySupplierFilter=this.value;renderCurrentRoute()">
            <option value="">全部供应商 (${supNames.length})</option>
            ${supNames.map((sn) => `<option value="${esc(sn)}" ${supFilter === sn ? "selected" : ""}>${esc(sn)}</option>`).join("")}
          </select>
          ${fabFilter || supFilter ? `<button class="btn btn-xs btn-outline" onclick="app.subState.greyFabricFilter='';app.subState.greySupplierFilter='';renderCurrentRoute()">清空筛选</button>` : ""}
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button class="btn btn-sm btn-navy hidden" id="btnMergeThrow" onclick="openSelectedMergeThrowModal()">合并投坯成一缸</button>
          <button class="btn btn-sm btn-outline" onclick="openBatchPurchaseModal()">＋ 多供应商批量进白坯</button>
          <button class="btn btn-sm btn-outline" onclick="goRoute('purchases')">＋ 采购入库</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th style="width:34px">选</th><th>入库日期</th><th>单号</th><th>品名</th><th>供应商</th><th>所在仓</th><th class="num">入库米数</th><th class="num">已领用/售</th><th class="num">剩余可用(米)</th><th class="num">单价</th><th class="num">在库金额</th><th>操作</th></tr></thead>
          <tbody>
            ${items.length ? items.map((r) => `
              <tr>
                <td><input type="checkbox" class="gs-chk" value="${r.id}" data-fabric="${esc(r.fabric_name)}" onchange="updateGreyMergeBtn()" /></td>
                <td>${esc(r.date)}</td>
                <td><code>${esc(r.bill_no)}</code></td>
                <td><strong>${esc(r.fabric_name)}</strong></td>
                <td><span class="tag tag-navy">${esc(r.supplier_name)}</span></td>
                <td><span class="tag tag-gray">${esc(r.warehouse_name)}</span></td>
                <td class="num">${fmtNum(r.meters)}</td>
                <td class="num muted">${fmtNum(r.used_meters)}</td>
                <td class="num text-orange"><strong>${fmtNum(r.remaining_meters)}</strong></td>
                <td class="num">${fmtNum(r.unit_price)}</td>
                <td class="num"><strong>${fmtMoney(r.remaining_amount)}</strong></td>
                <td style="white-space:nowrap"><button class="btn btn-xs btn-navy" onclick='openThrowModal(${JSON.stringify(r)})'>＋ 投坯成一缸</button></td>
              </tr>`).join("") : `<tr><td colspan="12" class="muted" style="text-align:center;padding:28px">暂无符合条件的可用白坯库存</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="card-head"><h3>按品名汇总 · 各供应商白坯分布（点击供应商标签可快速筛选）</h3></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>品名</th><th>各供应商分布（余布 / 均价）</th><th class="num">批次数</th><th class="num">总在库米数</th><th class="num">在库金额</th><th class="num">占白坯资金</th></tr></thead>
          <tbody>
            ${res.by_fabric.length ? res.by_fabric.map((f) => `
              <tr>
                <td><strong style="cursor:pointer;color:var(--navy)" onclick="app.subState.greyFabricFilter='${esc(f.fabric_name)}';app.subState.greySupplierFilter='';renderCurrentRoute()">${esc(f.fabric_name)}</strong></td>
                <td>
                  <div style="display:flex;flex-wrap:wrap;gap:6px">
                    ${(f.suppliers || []).map((s) => `
                      <button type="button" class="trace-pill" style="padding:3px 9px;font-size:12px" onclick="app.subState.greyFabricFilter='${esc(f.fabric_name)}';app.subState.greySupplierFilter='${esc(s.supplier_name)}';renderCurrentRoute()">
                        <strong>${esc(s.supplier_name)}</strong>
                        <span class="text-orange">${fmtNum(s.remaining_meters)}米</span>
                        <span class="muted">¥${Number(s.avg_unit_price || 0).toFixed(2)}</span>
                      </button>
                    `).join("")}
                  </div>
                </td>
                <td class="num">${f.batch_count}</td>
                <td class="num"><strong>${fmtNum(f.remaining_meters)} 米</strong></td>
                <td class="num"><strong>${fmtMoney(f.remaining_amount)}</strong></td>
                <td class="num"><span class="tag tag-navy">${f.capital_share}%</span></td>
              </tr>`).join("") : `<tr><td colspan="6" class="muted" style="text-align:center;padding:20px">暂无在库白坯</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

window.updateGreyMergeBtn = function () {
  const chks = Array.from(document.querySelectorAll(".gs-chk:checked"));
  const btn = document.getElementById("btnMergeThrow");
  if (!btn) return;
  if (!chks.length) {
    btn.classList.add("hidden");
    return;
  }
  const all = app._greyStockItems || [];
  const picked = chks.map((c) => all.find((x) => String(x.id) === c.value)).filter(Boolean);
  const sumM = Math.round(picked.reduce((s, x) => s + Number(x.remaining_meters || 0), 0) * 100) / 100;
  btn.textContent = `合并投坯成一缸（已选 ${picked.length} 批 · ${fmtNum(sumM)}米）`;
  btn.classList.remove("hidden");
};

window.openSelectedMergeThrowModal = function () {
  const chks = Array.from(document.querySelectorAll(".gs-chk:checked"));
  if (!chks.length) return toast("请先勾选要合并投坯的白坯批次");
  const all = app._greyStockItems || [];
  const picked = chks.map((c) => all.find((x) => String(x.id) === c.value)).filter(Boolean);
  const fabs = new Set(picked.map((x) => (x.fabric_name || "").trim().toLowerCase()));
  if (fabs.size > 1) {
    return toast("合并投坯只能勾选「相同品名」的白坯批次，请取消不同品名的勾选");
  }
  openThrowModal(picked);
};

window.openThrowModal = async function (gpOrList) {
  const preList = Array.isArray(gpOrList) ? gpOrList : [gpOrList];
  if (!preList.length) return;
  const primary = preList[0];
  let allSameFabric = [];
  try {
    const invRes = await api("/api/grey-inventory");
    const fabKey = (primary.fabric_name || "").trim().toLowerCase();
    allSameFabric = (invRes.items || []).filter((x) => (x.fabric_name || "").trim().toLowerCase() === fabKey);
  } catch (_) {
    allSameFabric = [...preList];
  }
  const preIds = new Set(preList.map((x) => x.id));
  // Order: pre-selected first -> same supplier FIFO -> other suppliers FIFO
  allSameFabric.sort((a, b) => {
    const pa = preIds.has(a.id) ? 0 : (a.supplier_name === primary.supplier_name ? 1 : 2);
    const pb = preIds.has(b.id) ? 0 : (b.supplier_name === primary.supplier_name ? 1 : 2);
    if (pa !== pb) return pa - pb;
    return (a.date || "").localeCompare(b.date || "") || a.id - b.id;
  });

  const totalAvailFabricM = Math.round(allSameFabric.reduce((s, x) => s + Number(x.remaining_meters || 0), 0) * 100) / 100;
  const initTotalM = Math.round(preList.reduce((s, x) => s + Number(x.remaining_meters || 0), 0) * 100) / 100;
  const initRolls = Math.round(preList.reduce((s, x) => s + Number(x.rolls || 0), 0) * 10) / 10;

  app._throwCandidates = allSameFabric;
  app._throwAlloc = {};
  allSameFabric.forEach((x) => {
    app._throwAlloc[x.id] = preIds.has(x.id) ? Number(x.remaining_meters || 0) : 0;
  });

  openModal(`
    <div class="modal-head">
      <h3>投坯成一缸 · 支持尾布扫尾与跨批合并拼缸</h3>
      <button class="link-btn" onclick="closeModal()">✕</button>
    </div>
    <form class="modal-body" id="throwLotForm" onsubmit="submitThrow(event)">
      <div style="background:var(--ice);padding:10px 12px;border-radius:8px;margin-bottom:12px;font-size:12.5px">
        品名：<strong>${esc(primary.fabric_name)}</strong> · 当前同品名可用白坯共 <strong>${allSameFabric.length} 批</strong>，总计 <strong class="text-orange">${fmtNum(totalAvailFabricM)} 米</strong>
        ${allSameFabric.length > 1 ? `<span class="muted">（单批不够投时，直接填目标米数并点「一键补足缺口」即可跨批合并成一缸）</span>` : ""}
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>投坯日期 *</label><input type="date" name="throw_date" value="${todayStr()}" required /></div>
        <div class="form-row"><label>缸号（留空自动生成）</label><input type="text" name="lot_no" placeholder="如 G2608-001" /></div>
      </div>
      <div class="form-grid-2">
        <div class="form-row">
          <label>本次投坯目标米数 *（同品名总可用 ${fmtNum(totalAvailFabricM)} 米）</label>
          <input type="number" step="0.01" name="throw_meters" max="${totalAvailFabricM}" value="${initTotalM}" required oninput="onThrowTargetChange(this.value)" />
        </div>
        <div class="form-row"><label>投坯支数</label><input type="number" step="0.1" name="throw_rolls" value="${initRolls}" /></div>
      </div>

      <div style="margin:6px 0 12px;padding:10px 12px;background:#fafafa;border:0.5px solid var(--border);border-radius:10px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
          <strong style="font-size:12.5px">白坯来源批次配比（可单批扫尾 + 跨批/跨供应商补足）</strong>
          <button type="button" class="btn btn-xs btn-navy" id="btnAutoFillThrow" onclick="autoFillThrowShortage()">一键按先进先出配齐</button>
        </div>
        <div id="throwSourcesNotice" style="font-size:12px;margin-bottom:6px"></div>
        <div class="table-wrap" style="background:#fff;border:0.5px solid var(--border);border-radius:8px">
          <table class="data-table">
            <thead><tr><th>供应商</th><th>采购单号 / 日期</th><th class="num">剩余可用(米)</th><th class="num">进价</th><th style="width:120px">本缸领用(米)</th></tr></thead>
            <tbody id="throwSourcesBody">
              ${allSameFabric.map((x) => {
                const uc = Number(x.meters || 0) > 0 ? Number(x.amount || 0) / Number(x.meters) : Number(x.unit_price || 0);
                const val = app._throwAlloc[x.id] || 0;
                return `
                  <tr>
                    <td><strong>${esc(x.supplier_name)}</strong>${x.id === primary.id ? ` <span class="tag tag-navy">当前</span>` : ""}</td>
                    <td><code>${esc(x.bill_no)}</code> <span class="muted">${esc(x.date)}</span></td>
                    <td class="num text-orange"><strong>${fmtNum(x.remaining_meters)}</strong></td>
                    <td class="num muted">¥${uc.toFixed(2)}/米</td>
                    <td><input type="number" step="0.01" min="0" max="${x.remaining_meters}" class="input-xs ts-use" data-gp-id="${x.id}" value="${val > 0 ? val : ""}" placeholder="0" style="width:105px" oninput="onThrowSourceMetersInput(${x.id}, this.value)" /></td>
                  </tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>
        <div id="throwCostPreview" style="margin-top:8px;font-size:12.5px"></div>
      </div>

      <div class="form-grid-2">
        <div class="form-row">
          <label>发往染厂 *（自动转入该染厂临时库）</label>
          ${renderComboInput({ name: "dye_house_name", placeholder: "选择或输入染厂", required: true, options: getPartnerNames("processor", "染厂"), addAction: "openAddPartnerModal('processor','染厂')", addLabel: "＋ 新增染厂" })}
        </div>
        <div class="form-row"><label>色泽 / 色号</label><input type="text" name="color" placeholder="如 黑色 / 卡其 / 米白" /></div>
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>染色工艺</label><input type="text" name="dye_process" value="防水静电" /></div>
        <div class="form-row"><label>预计染费单价(元/米)</label><input type="number" step="0.01" name="dye_unit_price" value="1.10" /></div>
        <div class="form-row"><label>负责业务员</label>${renderComboInput({ name: "salesperson_name", placeholder: "选填", options: (app.meta.salespersons || []).map((s) => s.name) })}</div>
      </div>
      <div class="modal-foot">
        <span class="muted">保存后精准扣减所选每一批白坯库存，加权核算白坯成本并转入染厂仓</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">确认投坯</button></div>
      </div>
    </form>
  `, "wide");
  refreshThrowSourcesSummary();
};

window.onThrowTargetChange = function (val) {
  const target = Math.max(0, Number(val || 0));
  const cands = app._throwCandidates || [];
  if (cands.length === 1) {
    app._throwAlloc[cands[0].id] = Math.min(target, Number(cands[0].remaining_meters || 0));
    const inp = document.querySelector(`.ts-use[data-gp-id="${cands[0].id}"]`);
    if (inp) inp.value = app._throwAlloc[cands[0].id] || "";
  } else if (cands.length > 1) {
    // If currently only using first batch and user typed a smaller number, shrink first batch cleanly
    const usedIds = cands.filter((x) => Number(app._throwAlloc[x.id] || 0) > 0);
    if (usedIds.length <= 1 && cands[0]) {
      const cap = Number(cands[0].remaining_meters || 0);
      const take = Math.min(target, cap);
      app._throwAlloc[cands[0].id] = Math.round(take * 100) / 100;
      const inp = document.querySelector(`.ts-use[data-gp-id="${cands[0].id}"]`);
      if (inp) inp.value = app._throwAlloc[cands[0].id] || "";
    }
  }
  refreshThrowSourcesSummary();
};

window.onThrowSourceMetersInput = function (gpId, val) {
  app._throwAlloc[gpId] = Math.max(0, Number(val || 0));
  const f = document.getElementById("throwLotForm");
  if (f) {
    const sum = Math.round(Object.values(app._throwAlloc).reduce((s, v) => s + Number(v || 0), 0) * 100) / 100;
    f.throw_meters.value = sum;
  }
  refreshThrowSourcesSummary();
};

window.autoFillThrowShortage = function () {
  const f = document.getElementById("throwLotForm");
  if (!f) return;
  let rem = Math.max(0, Number(f.throw_meters.value || 0));
  const cands = app._throwCandidates || [];
  cands.forEach((x) => {
    const cap = Number(x.remaining_meters || 0);
    const take = Math.round(Math.min(rem, cap) * 100) / 100;
    app._throwAlloc[x.id] = take;
    rem = Math.round(Math.max(0, rem - take) * 100) / 100;
    const inp = document.querySelector(`.ts-use[data-gp-id="${x.id}"]`);
    if (inp) inp.value = take > 0 ? take : "";
  });
  refreshThrowSourcesSummary();
};

window.refreshThrowSourcesSummary = function () {
  const f = document.getElementById("throwLotForm");
  if (!f) return;
  const target = Math.max(0, Number(f.throw_meters.value || 0));
  const cands = app._throwCandidates || [];
  let allocM = 0, totalCost = 0, usedCount = 0;
  const sups = [];
  let overErr = "";
  cands.forEach((x) => {
    const u = Number(app._throwAlloc[x.id] || 0);
    if (u > 0.001) {
      usedCount += 1;
      allocM = Math.round((allocM + u) * 100) / 100;
      const uc = Number(x.meters || 0) > 0 ? Number(x.amount || 0) / Number(x.meters) : Number(x.unit_price || 0);
      totalCost = Math.round((totalCost + u * uc) * 100) / 100;
      if (x.supplier_name && !sups.includes(x.supplier_name)) sups.push(x.supplier_name);
      if (u > Number(x.remaining_meters || 0) + 0.01) {
        overErr = `${x.supplier_name}(${x.bill_no}) 领用超库存（最多 ${fmtNum(x.remaining_meters)}米）`;
      }
    }
  });
  const gap = Math.round((target - allocM) * 100) / 100;
  const noticeEl = document.getElementById("throwSourcesNotice");
  const btn = document.getElementById("btnAutoFillThrow");
  if (btn) {
    btn.textContent = gap > 0.01 ? `一键补足缺口 ${fmtNum(gap)} 米` : "一键按先进先出配齐";
  }
  if (noticeEl) {
    if (overErr) {
      noticeEl.innerHTML = `<span class="text-rose"><strong>${esc(overErr)}</strong></span>`;
    } else if (gap > 0.01) {
      noticeEl.innerHTML = `<span class="text-orange">当前已配 <strong>${fmtNum(allocM)} 米</strong>，距离目标 ${fmtNum(target)} 米还差 <strong>${fmtNum(gap)} 米</strong> → 点右侧「一键补足缺口」自动从其他批次补齐</span>`;
    } else if (sups.length > 1) {
      noticeEl.innerHTML = `<span class="text-orange">提示：本缸合并了多家供应商白坯（<strong>${esc(sups.join(" + "))}</strong>），请确认染厂可同缸染色</span>`;
    } else {
      noticeEl.innerHTML = `<span class="muted">已配齐 ${fmtNum(allocM)} 米（共 ${usedCount} 批），保存后将按各批实际米数扣减白坯库存</span>`;
    }
  }
  const costEl = document.getElementById("throwCostPreview");
  if (costEl) {
    const wUc = allocM > 0 ? totalCost / allocM : 0;
    costEl.innerHTML = `本缸领用 <strong>${usedCount} 批</strong> · 合计 <strong class="text-navy">${fmtNum(allocM)} 米</strong> · 加权白坯单价 <strong>¥${wUc.toFixed(2)}/米</strong> · 白坯总成本 <strong>¥${fmtMoney(totalCost)}</strong>`;
  }
};

window.submitThrow = async function (e) {
  e.preventDefault();
  const f = e.target;
  const cands = app._throwCandidates || [];
  const sources = [];
  for (const x of cands) {
    const u = Math.round(Number(app._throwAlloc[x.id] || 0) * 100) / 100;
    if (u > 0.001) {
      if (u > Number(x.remaining_meters || 0) + 0.01) {
        return toast(`${x.supplier_name}(${x.bill_no}) 领用超库存（最多 ${fmtNum(x.remaining_meters)}米）`);
      }
      sources.push({ grey_purchase_id: x.id, meters: u });
    }
  }
  if (!sources.length) return toast("请至少分配一批大于 0 的白坯领用米数");
  const allocM = Math.round(sources.reduce((s, x) => s + x.meters, 0) * 100) / 100;
  const targetM = Math.round(Number(f.throw_meters.value || 0) * 100) / 100;
  if (Math.abs(targetM - allocM) > 0.5) {
    return toast(`白坯来源合计 ${fmtNum(allocM)} 米与目标投坯 ${fmtNum(targetM)} 米不一致，请点「一键补足缺口」配齐后再提交`);
  }
  try {
    const res = await api("/api/dye-lots/throw", {
      method: "POST",
      body: JSON.stringify({
        sources,
        throw_date: f.throw_date.value,
        lot_no: f.lot_no.value.trim(),
        throw_rolls: Number(f.throw_rolls.value || 0),
        dye_house_name: f.dye_house_name.value.trim(),
        color: f.color.value.trim(),
        dye_process: f.dye_process.value.trim(),
        dye_unit_price: Number(f.dye_unit_price.value || 0),
        salesperson_name: f.salesperson_name.value.trim(),
      }),
    });
    closeModal();
    await loadMeta();
    toast(res.source_count > 1
      ? `合并投坯成功（共 ${res.source_count} 批白坯）！缸号 ${res.lot_no} 已转入染厂临时库`
      : `投坯成功！缸号 ${res.lot_no} 已转入染厂临时库`);
    goRoute("dye-lots");
  } catch (err) { toast(err.message); }
};

// ==================== 5. DYE LOTS (COST CARDS & LOSS — GROUPED PARENT + BRANCHES) ====================
window.toggleDyeGroup = function (rootNo) {
  app.subState.collapsedDyeGroups[rootNo] = !app.subState.collapsedDyeGroups[rootNo];
  renderCurrentRoute();
};

function groupDyeLots(lots) {
  const byNo = new Map(lots.map((l) => [l.lot_no, l]));
  const parentOf = (l) => {
    const m = String(l.notes || "").match(/^由\s+(\S+)\s+(?:拆段转出|调减后整投入退回染厂仓)/);
    if (m && byNo.has(m[1]) && m[1] !== l.lot_no) return m[1];
    const stripped = String(l.lot_no || "").replace(/-\d+$/, "");
    if (stripped !== l.lot_no && byNo.has(stripped)) return stripped;
    return null;
  };
  const rootOf = (l) => {
    let cur = l;
    const seen = new Set();
    while (cur && !seen.has(cur.lot_no)) {
      seen.add(cur.lot_no);
      const pNo = parentOf(cur);
      if (!pNo) return cur.lot_no;
      cur = byNo.get(pNo);
    }
    return l.lot_no;
  };
  const groups = new Map();
  for (const l of lots) {
    const r = rootOf(l);
    if (!groups.has(r)) groups.set(r, []);
    groups.get(r).push(l);
  }
  return [...groups.entries()].map(([rootNo, items]) => {
    const dyeLot = items.find((x) => x.warehouse_type === "染厂仓") || null;
    const master = dyeLot || items.find((x) => x.lot_no === rootNo) || items[0];
    // Every lot that went to finishing (or split out of the dye house) is a branch sub-row!
    const branches = items.filter((x) => x.warehouse_type !== "染厂仓" || x.id !== master.id);
    return { rootNo, master, dyeLot, branches, all: items };
  });
}

function renderLotActions(l, isOver) {
  return `
    ${l.status === "在制" ? `<button class="btn btn-xs btn-navy" onclick='openFinishDyeModal(${JSON.stringify(l)})'>染厂完工</button>` : ""}
    ${l.status === "在售" && l.stock_meters > 0.01 ? `<button class="btn btn-xs btn-outline" onclick='openSendFinishModal(${JSON.stringify(l)})'>${l.finish_house_name ? "下道后整" : "发往后整"}</button>` : ""}
    ${l.status === "后整中" ? `<button class="btn btn-xs btn-navy" onclick='openCompleteFinishModal(${JSON.stringify(l)})'>后整完工</button>` : ""}
    ${isOver ? `<button class="btn btn-xs btn-danger" onclick='openClaimModal(${JSON.stringify(l)}, "dye")'>超耗理赔</button>` : ""}
    ${renderMoreMenu(`
      ${l.dye_house_name ? `<button class="popover-item" onclick="closePopovers();openPayModal('out','${esc(l.dye_house_name)}','processor',${Math.round(((l.dye_fee || 0) + (l.dye_extra_fee || 0)) * 100) / 100})">给染厂付染费</button>` : ""}
      ${l.finished_meters > 0 && !isOver ? `<button class="popover-item" onclick='closePopovers();openClaimModal(${JSON.stringify(l)}, "dye")'>染厂理赔</button>` : ""}
      ${l.stock_meters > 0 ? `<button class="popover-item" onclick='closePopovers();openTransferModal(${JSON.stringify(l)})'>调拨转仓</button>` : ""}
      <button class="popover-item" onclick='closePopovers();openEditDyeLotModal(${JSON.stringify(l)})'>修改工序</button>
      ${app.user.role === "老板" ? `<button class="popover-item danger" onclick="closePopovers();deleteDyeLot(${l.id},'${esc(l.lot_no)}')">删除缸号</button>` : ""}
    `)}
  `;
}

async function renderDyeLots(el) {
  const onlyOverLoss = app.subState.lotStatus === "__overloss__";
  const qStatus = onlyOverLoss ? "" : app.subState.lotStatus;
  const res = await api("/api/dye-lots" + (qStatus ? `?status=${encodeURIComponent(qStatus)}` : ""));
  let lots = res.lots;
  const overLossAll = lots.filter((l) => l.finished_meters > 0 && l.loss_rate >= 20 && !(l.claim_amount > 0));
  if (onlyOverLoss) lots = overLossAll;

  const groups = groupDyeLots(lots);
  const allGroups = groupDyeLots(res.lots);
  const inProd = res.lots.filter((l) => l.status === "在制").length;
  const onSale = res.lots.filter((l) => l.status === "在售").length;
  const totalDyeFee = res.lots.reduce((s, l) => s + Number(l.dye_fee || 0) + Number(l.dye_extra_fee || 0), 0);
  const dyeWhM = res.lots.filter((l) => l.warehouse_type === "染厂仓").reduce((s, l) => s + Number(l.stock_meters || 0), 0);
  const totalClaim = res.lots.reduce((s, l) => s + Number(l.claim_amount || 0), 0);

  el.innerHTML = `
    <div class="kpi-strip cols-5">
      <div class="kpi-cell"><div class="kpi-label">投坯大缸数</div><div class="kpi-val text-navy">${allGroups.length} 缸</div><div class="kpi-sub">在染 ${inProd} · 已完工 ${onSale}</div></div>
      <div class="kpi-cell"><div class="kpi-label">染厂仓实际余布</div><div class="kpi-val text-navy">${fmtNum(dyeWhM)} <span class="unit-sm">米</span></div><div class="kpi-sub">≈ ${fmtNum(dyeWhM / YARD_TO_METER)} 码</div></div>
      <div class="kpi-cell"><div class="kpi-label">累计染费(按产出结算)</div><div class="kpi-val"><span class="yen">¥</span>${fmtMoney(totalDyeFee)}</div><div class="kpi-sub">已按实际产出核算</div></div>
      <div class="kpi-cell" style="cursor:pointer" onclick="app.subState.lotStatus='__overloss__';renderCurrentRoute()">
        <div class="kpi-label">超耗待理赔 (损耗≥20%)</div>
        <div class="kpi-val ${overLossAll.length ? "text-rose" : "text-emerald"}">${overLossAll.length} 缸</div>
        <div class="kpi-sub">${overLossAll.length ? "点击筛出立即理赔 →" : "暂无超耗待理赔"}</div>
      </div>
      <div class="kpi-cell"><div class="kpi-label">已追回理赔扣款</div><div class="kpi-val text-emerald"><span class="yen">¥</span>${fmtMoney(totalClaim)}</div><div class="kpi-sub">已自动抵扣应付账款</div></div>
    </div>

    <div class="dye-toolbar">
      <div class="seg-tabs">
        ${[["", "全部缸号"], ["在制", "染色中"], ["在售", "已完工可售"], ["__overloss__", `超耗待理赔 (${overLossAll.length})`], ["已清空", "已清空"]].map(([st, lbl]) => `
          <button class="seg-tab ${app.subState.lotStatus === st ? "active" : ""}" onclick="app.subState.lotStatus='${st}';renderCurrentRoute()">${lbl}</button>
        `).join("")}
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <button class="btn btn-sm btn-outline" onclick="openFactoryLedgerPrintModal('dye')">打印染厂存布明细表</button>
        <button class="btn btn-sm btn-navy" onclick="goRoute('grey-stock')">＋ 去白坯库投坯</button>
      </div>
    </div>

    <div class="dye-card-list">
      ${groups.length ? groups.map(({ rootNo, master: l, dyeLot, branches, all }) => {
        const hasBranches = branches.length > 0;
        const isCollapsed = !!app.subState.collapsedDyeGroups[rootNo];
        const sumGrey = all.reduce((s, x) => s + Number(x.grey_meters || 0), 0);
        const sumFin = all.reduce((s, x) => s + Number(x.finished_meters || 0), 0);
        const sumLoss = sumFin > 0 ? Math.max(0, sumGrey - sumFin) : 0;
        const sumLossRate = sumFin > 0 && sumGrey > 0 ? (sumLoss / sumGrey * 100).toFixed(1) : l.loss_rate;
        const sumDyeFee = all.reduce((s, x) => s + Number(x.dye_fee || 0) + Number(x.dye_extra_fee || 0), 0);
        const dyeRemainM = all.filter((x) => x.warehouse_type === "染厂仓").reduce((s, x) => s + Number(x.stock_meters || 0), 0);
        const sumStock = all.reduce((s, x) => s + Number(x.stock_meters || 0), 0);
        const branchSentM = branches.reduce((s, x) => s + Number(x.finished_meters || 0), 0);
        const branchStockM = branches.reduce((s, x) => s + Number(x.stock_meters || 0), 0);
        const isOver = l.finished_meters > 0 && l.loss_rate >= 20 && !(l.claim_amount > 0);
        const dyeWhName = dyeLot ? dyeLot.warehouse_name : (l.dye_house_name ? `${l.dye_house_name}·临时库` : l.warehouse_name);
        const statusLabel = l.status === "在制" ? "染色中" : (dyeRemainM > 0.01 ? "染厂有余" : "已全发后整");
        const statusClass = l.status === "在制" ? "tag-warn" : (dyeRemainM > 0.01 ? "tag-ok" : "tag-gray");

        return `
        <div class="dye-group-card">
          <div class="dye-card-head">
            <div class="dye-head-left">
              <span class="dye-head-lot lot-link" title="点击查缸号全流程" onclick="openLotTraceModal(${l.id}, true)">${esc(hasBranches ? rootNo : l.lot_no)}</span>
              <span class="dye-head-fabric">${esc(l.fabric_name)}</span>
              ${l.color ? `<span class="tag tag-gray">${esc(l.color)}</span>` : ""}
              <span class="dye-head-meta">染厂：<strong>${esc(l.dye_house_name || "-")}</strong> · 白坯：${esc(l.supplier_name || "-")} · ${esc(l.throw_date)}</span>
              ${l.claim_amount > 0 ? `<span class="tag tag-ok" title="${esc(l.claim_note || "")}">已赔 ¥${fmtNum(l.claim_amount)}</span>` : ""}
            </div>
            <div class="dye-head-right">
              <span class="tag ${statusClass}">${statusLabel}</span>
              ${dyeLot ? renderLotActions(dyeLot, isOver) : (!hasBranches ? renderLotActions(l, isOver) : "")}
            </div>
          </div>

          <div class="dye-card-metrics">
            <div class="dye-metric">
              <div class="dye-metric-label">总投坯</div>
              <div class="dye-metric-val">${fmtNum(sumGrey)} <span class="unit-sm">米</span></div>
              <div class="dye-metric-sub">${esc(dyeWhName)}</div>
            </div>
            <div class="dye-metric">
              <div class="dye-metric-label">染厂总产出</div>
              <div class="dye-metric-val">${sumFin > 0 ? `${fmtNum(sumFin)} <span class="unit-sm">米</span>` : `<span class="muted">待出仓</span>`}</div>
              <div class="dye-metric-sub">${sumFin > 0 ? `≈ ${fmtNum(sumFin / YARD_TO_METER)} 码` : "等待染厂完工"}</div>
            </div>
            <div class="dye-metric">
              <div class="dye-metric-label">染色损耗</div>
              <div class="dye-metric-val ${Number(sumLossRate) >= 20 ? "text-rose" : ""}">${sumFin > 0 ? `${sumLossRate}%` : "-"}</div>
              <div class="dye-metric-sub">${sumFin > 0 ? `损耗 -${fmtNum(sumLoss)} 米` : "完工后自动核算"}</div>
            </div>
            <div class="dye-metric">
              <div class="dye-metric-label">总染费(按产出)</div>
              <div class="dye-metric-val">¥${fmtMoney(sumDyeFee)}</div>
              <div class="dye-metric-sub">单位成本 ¥${l.unit_cost.toFixed(2)}/米</div>
            </div>
            <div class="dye-metric">
              <div class="dye-metric-label">染厂仓剩余库存</div>
              <div class="dye-metric-val ${dyeRemainM > 0.01 ? "text-navy" : "muted"}">${fmtNum(dyeRemainM)} <span class="unit-sm">米</span></div>
              <div class="dye-metric-sub">${hasBranches ? `全缸合计余 ${fmtNum(sumStock)} 米` : (dyeRemainM > 0.01 ? "可继续发往后整或销售" : "已全部发出")}</div>
            </div>
          </div>

          ${hasBranches ? `
            <div class="dye-branches-bar" onclick="toggleDyeGroup('${esc(rootNo)}')">
              <span><strong>${isCollapsed ? "▸ 展开" : "▾ 收起"} 后整分支明细</strong> · 共 ${branches.length} 批（发往后整 ${fmtNum(branchSentM)} 米 · 后整现余 ${fmtNum(branchStockM)} 米）</span>
              <span class="muted">${isCollapsed ? "点击展开" : "点击收起"}</span>
            </div>
            ${isCollapsed ? "" : `
              <div class="dye-branches-body">
                ${branches.map((b, idx) => {
                  const bOver = b.finished_meters > 0 && b.loss_rate >= 20 && !(b.claim_amount > 0);
                  return `
                  <div class="dye-branch-item">
                    <div class="dye-branch-id">
                      <span class="tree-branch">└</span>
                      <div style="min-width:0">
                        <div>
                          <span class="dye-branch-code">${esc(b.lot_no)}</span>
                          <span class="tag tag-gray" style="margin-left:4px">第 ${idx + 1} 批</span>
                        </div>
                        <div class="dye-branch-sub">${b.finish_house_name ? `后整：${esc(b.finish_house_name)}${b.finish_process ? ` · ${esc(b.finish_process)}` : ""}` : `转仓：${esc(b.warehouse_name)}`}</div>
                      </div>
                    </div>
                    <div class="dye-branch-tags">
                      <span class="tag ${b.warehouse_type === "后整仓" ? "tag-warn" : b.warehouse_type === "染厂仓" ? "tag-navy" : "tag-ok"}">${esc(b.warehouse_name)}</span>
                      <span class="tag ${b.status === "在售" ? "tag-ok" : b.status === "后整中" ? "tag-warn" : "tag-gray"}">${esc(b.status)}</span>
                    </div>
                    <div class="dye-branch-flow">
                      <div>投入 <strong>${fmtNum(b.finished_meters)}米</strong>${b.finish_output_meters > 0 ? ` → 产出 <strong>${fmtNum(b.finish_output_meters)}米</strong>` : ` <span class="muted">· 加工中</span>`}</div>
                      <div class="dye-branch-sub">分摊白坯 ${fmtNum(b.grey_meters)}米${b.finish_output_meters > 0 ? ` · 后整损耗 ${b.finish_loss_rate}%` : ""} · 成本 ¥${b.unit_cost.toFixed(2)}/米</div>
                    </div>
                    <div class="dye-branch-stock">
                      <div class="text-orange" style="font-size:15px;font-weight:600">余 ${fmtNum(b.stock_meters)} 米</div>
                      <div class="dye-branch-sub">染费 ¥${fmtMoney((b.dye_fee || 0) + (b.dye_extra_fee || 0))}</div>
                    </div>
                    <div class="dye-branch-actions">${renderLotActions(b, bOver)}</div>
                  </div>`;
                }).join("")}
              </div>
            `}
          ` : ""}
        </div>`;
      }).join("") : `<div class="card card-body muted" style="text-align:center;padding:36px">暂无符合条件的缸号记录</div>`}
    </div>
  `;
}

window.openFinishDyeModal = function (lot) {
  const whOpts = app.meta.warehouses.map((w) => `<option value="${w.id}" ${w.id === lot.warehouse_id ? "selected" : ""}>${esc(w.name)}${w.id === lot.warehouse_id ? "（留在染厂待发后整）" : ""}</option>`).join("");
  openModal(`
    <div class="modal-head"><h3>染厂出仓完工确认 · 自动核算损耗</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" id="finishDyeForm" onsubmit="submitFinishDye(event, ${lot.id}, ${lot.grey_meters})">
      <div style="background:var(--ice);padding:10px 12px;border-radius:6px;margin-bottom:12px;font-size:12.5px">
        缸号 <strong>${esc(lot.lot_no)}</strong> · ${esc(lot.fabric_name)}（染厂：${esc(lot.dye_house_name)}）· 原投白坯 <strong>${fmtNum(lot.grey_meters)} 米</strong>（≈ ${fmtNum(lot.grey_meters / YARD_TO_METER)} 码）
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>染厂实际出仓数量 *</label><input type="number" step="0.01" name="finished_meters" required placeholder="输入实际数量" oninput="previewLoss(${lot.grey_meters})" /></div>
        <div class="form-row"><label>结算单位</label><select name="finished_unit" onchange="previewLoss(${lot.grey_meters})"><option value="米">米</option><option value="码">码</option></select></div>
        <div class="form-row"><label>出仓支数</label><input type="number" step="0.1" name="finished_rolls" value="${lot.grey_rolls}" /></div>
      </div>
      <div id="lossPreview" style="margin-bottom:10px;font-size:12.5px;color:var(--orange)"></div>
      <div class="form-grid-3">
        <div class="form-row"><label>出仓日期</label><input type="date" name="dye_finish_date" value="${todayStr()}" /></div>
        <div class="form-row"><label>染费单价(按所选单位)</label><input type="number" step="0.01" name="dye_unit_price" value="${lot.dye_unit_price || 1.1}" /></div>
        <div class="form-row"><label>包缸/附加费(元)</label><input type="number" step="0.01" name="dye_extra_fee" value="${lot.dye_extra_fee || 0}" /></div>
      </div>
      <div class="form-row"><label>完工后存放仓库（如还需分批去后整，建议先留在当前染厂临时库）</label><select name="to_warehouse_id">${whOpts}</select></div>
      <div class="modal-foot">
        <span class="muted">确认后该缸变为「在售」，后续可分批发往后整厂</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">确认完工</button></div>
      </div>
    </form>
  `);
};
window.previewLoss = function (greyM) {
  const f = document.getElementById("finishDyeForm");
  if (!f) return;
  const raw = Number(f.finished_meters.value || 0);
  const unit = f.finished_unit.value;
  const fm = unit === "码" ? raw * YARD_TO_METER : raw;
  const el = document.getElementById("lossPreview");
  if (fm > 0 && greyM > 0) {
    const loss = Math.max(0, greyM - fm);
    const rate = (loss / greyM * 100).toFixed(1);
    el.innerHTML = `折合 <strong>${fm.toFixed(2)} 米</strong> · 预计损耗：<strong>${loss.toFixed(2)} 米</strong>，损耗率 <strong>${rate}%</strong>${Number(rate) >= 20 ? " ⚠️（损耗偏高，注意核对染厂理赔）" : ""}`;
  } else el.innerHTML = "";
};
window.submitFinishDye = async function (e, lotId) {
  e.preventDefault();
  const f = e.target;
  try {
    await api(`/api/dye-lots/${lotId}/finish-dye`, {
      method: "POST",
      body: JSON.stringify({
        finished_meters: Number(f.finished_meters.value),
        finished_unit: f.finished_unit.value,
        finished_rolls: Number(f.finished_rolls.value || 0),
        dye_finish_date: f.dye_finish_date.value,
        dye_unit_price: Number(f.dye_unit_price.value || 0),
        dye_extra_fee: Number(f.dye_extra_fee.value || 0),
        to_warehouse_id: Number(f.to_warehouse_id.value),
      }),
    });
    closeModal();
    toast("染厂完工已确认，损耗与成本已更新");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openSendFinishModal = function (lot) {
  const availM = Number(lot.stock_meters || 0);
  const availY = Math.round((availM / YARD_TO_METER) * 100) / 100;
  openModal(`
    <div class="modal-head"><h3>发料至后整仓（自动转入后整厂独立仓）· ${esc(lot.lot_no)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" id="postFinishForm" onsubmit="submitSendFinish(event, ${lot.id})">
      <div style="background:var(--ice);padding:10px 12px;border-radius:6px;margin-bottom:12px;font-size:12.5px">
        当前在 <strong>${esc(lot.warehouse_name)}</strong> 可发库存：<strong>${fmtNum(availM)} 米</strong>（≈ <strong>${fmtNum(availY)} 码</strong>）。<br>
        <span class="muted">若只发一部分去后整，系统会自动拆段转入「后整厂·后整仓」并进入「后整中」，剩余部分继续留在 ${esc(lot.warehouse_name)}！</span>
      </div>
      <div class="form-grid-2">
        <div class="form-row">
          <label>后整厂 *（自动建独立后整仓）</label>
          ${renderComboInput({ name: "finish_house_name", placeholder: "选择或输入后整厂", required: true, options: getPartnerNames("processor", "后整"), addAction: "openAddPartnerModal('processor','后整')", addLabel: "＋ 新增后整厂" })}
        </div>
        <div class="form-row"><label>后整工艺</label><input type="text" name="finish_process" value="贴膜1.5透明" /></div>
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>发料日期</label><input type="date" name="send_date" value="${todayStr()}" /></div>
        <div class="form-row"><label>单位</label><select name="finish_unit" onchange="onSendFinishUnitChange(${availM},'${esc(lot.warehouse_name)}')"><option value="米" selected>米</option><option value="码">码</option></select></div>
        <div class="form-row"><label>投入后整数量 *</label><input type="number" step="0.01" name="finish_qty" value="${availM}" required oninput="previewPostSplit(${availM},'${esc(lot.warehouse_name)}')" /></div>
      </div>
      <div id="postSplitPreview" style="margin-bottom:10px;font-size:12.5px;color:var(--navy)"></div>
      <div class="modal-foot">
        <span class="muted">发料后请在「后整工序」点「后整完工」录入实际产出数与损耗</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">确认发往后整</button></div>
      </div>
    </form>
  `);
  previewPostSplit(availM, lot.warehouse_name);
};
window.onSendFinishUnitChange = function (availM, whName) {
  const f = document.getElementById("postFinishForm");
  if (!f) return;
  const qty = Number(f.finish_qty.value || 0);
  if (qty > 0) {
    const unit = f.finish_unit.value;
    const converted = unit === "码" ? qty / YARD_TO_METER : qty * YARD_TO_METER;
    f.finish_qty.value = Math.round(converted * 100) / 100;
  }
  previewPostSplit(availM, whName);
};
window.previewPostSplit = function (availM, whName) {
  const f = document.getElementById("postFinishForm");
  if (!f) return;
  const qty = Number(f.finish_qty.value || 0);
  const unit = f.finish_unit.value;
  const sendM = unit === "码" ? qty * YARD_TO_METER : qty;
  const remM = Math.max(0, availM - sendM);
  const remY = remM / YARD_TO_METER;
  const el = document.getElementById("postSplitPreview");
  if (sendM > availM + 1) {
    el.innerHTML = `<span class="text-rose">⚠️ 超出可用库存（最多可发 ${availM.toFixed(2)} 米 / ${(availM / YARD_TO_METER).toFixed(2)} 码）</span>`;
  } else if (remM > 0.5) {
    el.innerHTML = `将自动拆段：投入后整 <strong>${qty}${unit} (${sendM.toFixed(2)}米)</strong>，在 <strong>${esc(whName)}</strong> 保留剩余 <strong class="text-orange">${remM.toFixed(2)} 米（≈ ${remY.toFixed(1)} 码）</strong>`;
  } else {
    el.innerHTML = `将整缸全部投入后整仓`;
  }
};
window.submitSendFinish = async function (e, lotId) {
  e.preventDefault();
  const f = e.target;
  try {
    const res = await api(`/api/dye-lots/${lotId}/send-finish`, {
      method: "POST",
      body: JSON.stringify({
        finish_house_name: f.finish_house_name.value.trim(),
        finish_process: f.finish_process.value.trim(),
        send_date: f.send_date.value,
        finish_unit: f.finish_unit.value,
        send_qty: Number(f.finish_qty.value),
        finish_unit_price: 0,
      }),
    });
    closeModal();
    await loadMeta();
    toast(res.split ? `已拆段 ${res.lot_no} 进入第${res.step_no}道后整，余数留在原仓库` : `已进入第${res.step_no}道后整（状态：后整中）`);
    goRoute("finish-lots");
  } catch (err) { toast(err.message); }
};

window.openCompleteFinishModal = function (lot, stepId = null) {
  const whOpts = app.meta.warehouses.map((w) => `<option value="${w.id}" ${w.id === lot.warehouse_id ? "selected" : ""}>${esc(w.name)}${w.id === lot.warehouse_id ? "（留在后整仓）" : ""}</option>`).join("");
  const inM = Number(lot.input_meters || lot.finish_input_meters || lot.stock_meters || 0);
  const inY = Math.round((inM / YARD_TO_METER) * 100) / 100;
  const lotId = lot.dye_lot_id || lot.id;
  const stepLabel = lot.step_no ? `第${lot.step_no}道 · ` : "";
  const fHouse = lot.finish_house_name || "";
  const fProc = lot.process_name || lot.finish_process || "";
  const fUnit = lot.output_unit || lot.finish_unit || "米";
  const fPrice = lot.unit_price || lot.finish_unit_price || 0.90;
  const defOutQty = fUnit === "码" ? inY : inM;
  const initDetails = lot.roll_details || "";
  const initNums = parseRollNumbers(initDetails);
  const initSum = initNums.length ? Math.round(initNums.reduce((a, b) => a + Number(b), 0) * 100) / 100 : 0;

  openModal(`
    <div class="modal-head"><h3>${stepLabel}后整完工确认 · 核对实际产出与细码</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" id="completeFinishForm" onsubmit="submitCompleteFinish(event, ${lotId}, ${stepId || "null"})">
      <div style="background:var(--ice);padding:10px 12px;border-radius:6px;margin-bottom:12px;font-size:12.5px">
        缸号 <strong>${esc(lot.lot_no)}</strong> · ${esc(lot.fabric_name)}${lot.color ? `（${esc(lot.color)}）` : ""}（后整厂：${esc(fHouse)} · ${esc(fProc)}）<br>
        本道投入数量：<strong>${fmtNum(inM)} 米</strong>（≈ <strong>${fmtNum(inY)} 码</strong>）
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>后整实际产出数量 *</label><input type="number" step="0.01" name="output_qty" value="${initSum > 0 ? initSum : defOutQty}" required oninput="previewFinishLoss(${inM})" /></div>
        <div class="form-row"><label>结算单位</label><select name="finish_unit" onchange="previewFinishLoss(${inM})"><option value="米" ${fUnit === "米" ? "selected" : ""}>米</option><option value="码" ${fUnit === "码" ? "selected" : ""}>码</option></select></div>
        <div class="form-row"><label>后整单价</label><input type="number" step="0.01" name="finish_unit_price" value="${fPrice}" required /></div>
      </div>
      <div id="finishLossPreview" style="margin-bottom:10px;font-size:12.5px;color:var(--orange)"></div>
      <div class="form-row" style="margin-bottom:12px">
        <label>每支布明细米数 / 细码（选填 · 销售配缸发货时自动带入销售单打印）</label>
        <textarea class="roll-details-area" name="roll_details" rows="3" placeholder="输入每支布明细米数，如：131 133 128 122 131 135 134...（空格/顿号/逗号/回车隔开，自动汇总支数和产出总数）" oninput="onFinishRollDetailsInput(this, ${inM})">${esc(initDetails)}</textarea>
        <div class="fin-roll-hint muted" style="font-size:11.5px;margin-top:4px">${initNums.length ? `<span class="text-navy">已录 <strong>${initNums.length} 支</strong> · 自动合计 <strong>${fmtNum(initSum)} ${esc(fUnit)}</strong>（销售配缸时将自动带入细码）</span>` : "支持空格、顿号、逗号或换行分隔；录入后自动统计支数并回填上方产出数量"}</div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>完工日期</label><input type="date" name="finish_date" value="${todayStr()}" /></div>
        <div class="form-row"><label>完工后存放仓库</label><select name="to_warehouse_id">${whOpts}</select></div>
      </div>
      <div class="modal-foot">
        <span class="muted">确认后实际库存与每支细码立即更新，销售发货将自动带出细码</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">确认后整完工</button></div>
      </div>
    </form>
  `);
  previewFinishLoss(inM);
};
window.onFinishRollDetailsInput = function (textarea, inM = 0) {
  const form = textarea.closest("form");
  if (!form) return;
  const nums = parseRollNumbers(textarea.value);
  const hint = form.querySelector(".fin-roll-hint");
  const unitEl = form.finish_unit || form.output_unit;
  const unit = (unitEl && unitEl.value) || "米";
  if (nums.length) {
    const sum = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
    if (form.output_qty) form.output_qty.value = sum;
    if (hint) hint.innerHTML = `<span class="text-navy">已录 <strong>${nums.length} 支</strong> · 自动合计 <strong>${fmtNum(sum)} ${esc(unit)}</strong>（销售配缸时将自动带入细码）</span>`;
    if (inM > 0 && form.id === "completeFinishForm") previewFinishLoss(inM);
  } else {
    if (hint) hint.textContent = "支持空格、顿号、逗号或换行分隔；录入后自动统计支数并回填上方产出数量";
  }
};
window.previewFinishLoss = function (inM) {
  const f = document.getElementById("completeFinishForm");
  if (!f) return;
  const raw = Number(f.output_qty.value || 0);
  const unit = f.finish_unit.value;
  const outM = unit === "码" ? raw * YARD_TO_METER : raw;
  const el = document.getElementById("finishLossPreview");
  if (outM > 0 && inM > 0) {
    const diff = inM - outM;
    const rate = (diff / inM * 100).toFixed(1);
    el.innerHTML = `实际产出折合 <strong>${outM.toFixed(2)} 米</strong> · 本道差额：<strong>${diff >= 0 ? "损耗 " + diff.toFixed(2) : "涨出 " + Math.abs(diff).toFixed(2)} 米</strong>（${rate}%）`;
  } else el.innerHTML = "";
};
window.submitCompleteFinish = async function (e, lotId, stepId) {
  e.preventDefault();
  const f = e.target;
  try {
    await api(`/api/dye-lots/${lotId}/complete-finish`, {
      method: "POST",
      body: JSON.stringify({
        step_id: stepId,
        output_qty: Number(f.output_qty.value),
        finish_unit: f.finish_unit.value,
        finish_unit_price: Number(f.finish_unit_price.value || 0),
        finish_date: f.finish_date.value,
        to_warehouse_id: Number(f.to_warehouse_id.value),
        roll_details: (f.roll_details ? f.roll_details.value : "").trim(),
      }),
    });
    closeModal();
    toast("本道后整完工已确认，实际库存、细码与后整厂应付已更新");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.deleteFinishStep = async function (stepId, stepNo) {
  if (!(await appleConfirm(`确定删除第 ${stepNo} 道后整工序记录吗？`, "删除后整工序", "删除"))) return;
  try {
    await api(`/api/finish-steps/${stepId}`, { method: "DELETE" });
    toast("已删除该道后整工序");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.openEditDyeLotModal = function (lot) {
  openModal(`
    <div class="modal-head"><h3>修改染厂工序 · ${esc(lot.lot_no)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitEditDyeLot(event, ${lot.id})">
      <div class="form-grid-3">
        <div class="form-row"><label>缸号 *</label><input name="lot_no" value="${esc(lot.lot_no)}" required /></div>
        <div class="form-row"><label>色泽 / 色号</label><input name="color" value="${esc(lot.color || "")}" /></div>
        <div class="form-row"><label>投坯日期</label><input type="date" name="throw_date" value="${esc(lot.throw_date)}" /></div>
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>染厂 *</label>${renderComboInput({ name: "dye_house_name", value: lot.dye_house_name || "", required: true, options: getPartnerNames("processor", "染厂") })}</div>
        <div class="form-row"><label>染色工艺</label><input name="dye_process" value="${esc(lot.dye_process || "")}" /></div>
        <div class="form-row"><label>出仓日期</label><input type="date" name="dye_finish_date" value="${esc(lot.dye_finish_date || "")}" /></div>
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>染厂产出数量</label><input type="number" step="0.01" name="finished_meters" value="${lot.finished_meters || 0}" /></div>
        <div class="form-row"><label>产出单位</label><select name="finished_unit"><option value="米">米</option><option value="码">码</option></select></div>
        <div class="form-row"><label>出仓支数</label><input type="number" step="0.1" name="finished_rolls" value="${lot.finished_rolls || 0}" /></div>
      </div>
      <div class="form-grid-3">
        <div class="form-row"><label>染费单价</label><input type="number" step="0.01" name="dye_unit_price" value="${lot.dye_unit_price || 0}" /></div>
        <div class="form-row"><label>包缸/附加费</label><input type="number" step="0.01" name="dye_extra_fee" value="${lot.dye_extra_fee || 0}" /></div>
        <div class="form-row"><label>运费(元)</label><input type="number" step="0.01" name="freight_fee" value="${lot.freight_fee || 0}" /></div>
      </div>
      <div class="form-row"><label>备注</label><input name="notes" value="${esc(lot.notes || "")}" /></div>
      <div class="modal-foot">
        <span class="muted">保存后自动重算损耗率、染费、单位成本与染厂应付</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存修改</button></div>
      </div>
    </form>
  `);
};
window.submitEditDyeLot = async function (e, id) {
  e.preventDefault();
  const f = e.target;
  try {
    await api(`/api/dye-lots/${id}`, {
      method: "PUT",
      body: JSON.stringify({
        lot_no: f.lot_no.value.trim(),
        color: f.color.value.trim(),
        throw_date: f.throw_date.value,
        dye_house_name: f.dye_house_name.value.trim(),
        dye_process: f.dye_process.value.trim(),
        dye_finish_date: f.dye_finish_date.value,
        finished_meters: Number(f.finished_meters.value || 0),
        finished_unit: f.finished_unit.value,
        finished_rolls: Number(f.finished_rolls.value || 0),
        dye_unit_price: Number(f.dye_unit_price.value || 0),
        dye_extra_fee: Number(f.dye_extra_fee.value || 0),
        freight_fee: Number(f.freight_fee.value || 0),
        notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    await loadMeta();
    toast("染厂工序修改成功");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.openEditFinishStepModal = function (s) {
  const initDetails = s.roll_details || "";
  const initNums = parseRollNumbers(initDetails);
  const initSum = initNums.length ? Math.round(initNums.reduce((a, b) => a + Number(b), 0) * 100) / 100 : 0;
  openModal(`
    <div class="modal-head"><h3>修改第${s.step_no}道后整工序 · ${esc(s.lot_no)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitEditFinishStep(event, ${s.id})">
      <div class="form-grid-2">
        <div class="form-row"><label>后整厂 *</label>${renderComboInput({ name: "finish_house_name", value: s.finish_house_name, required: true, options: getPartnerNames("processor", "后整") })}</div>
        <div class="form-row"><label>工艺名称</label><input name="process_name" value="${esc(s.process_name || "")}" /></div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>发料日期</label><input type="date" name="send_date" value="${esc(s.send_date)}" /></div>
        <div class="form-row"><label>完工日期</label><input type="date" name="complete_date" value="${esc(s.complete_date || "")}" /></div>
      </div>
      <div class="form-grid-4">
        <div class="form-row"><label>本道投入(米)</label><input type="number" step="0.01" name="input_meters" value="${s.input_meters || 0}" required /></div>
        <div class="form-row"><label>实际产出数量</label><input type="number" step="0.01" name="output_qty" value="${s.output_qty || 0}" /></div>
        <div class="form-row"><label>产出单位</label><select name="output_unit"><option value="米" ${s.output_unit === "米" ? "selected" : ""}>米</option><option value="码" ${s.output_unit === "码" ? "selected" : ""}>码</option></select></div>
        <div class="form-row"><label>后整单价</label><input type="number" step="0.01" name="unit_price" value="${s.unit_price || 0}" /></div>
      </div>
      <div class="form-row" style="margin-top:8px">
        <label>每支布明细米数 / 细码（选填 · 销售配缸发货时自动带入销售单打印）</label>
        <textarea class="roll-details-area" name="roll_details" rows="3" placeholder="输入每支布明细米数，如：131 133 128 122 131...（空格/顿号/逗号/回车隔开，自动汇总支数和产出总数）" oninput="onFinishRollDetailsInput(this, 0)">${esc(initDetails)}</textarea>
        <div class="fin-roll-hint muted" style="font-size:11.5px;margin-top:4px">${initNums.length ? `<span class="text-navy">已录 <strong>${initNums.length} 支</strong> · 自动合计 <strong>${fmtNum(initSum)} ${esc(s.output_unit || "米")}</strong>（销售配缸时将自动带入细码）</span>` : "支持空格、顿号、逗号或换行分隔；录入后自动统计支数并回填上方产出数量"}</div>
      </div>
      <div class="modal-foot">
        <span class="muted">保存后自动重算本道损耗、后整费、实际库存、细码与后整厂应付</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存修改</button></div>
      </div>
    </form>
  `);
};
window.submitEditFinishStep = async function (e, id) {
  e.preventDefault();
  const f = e.target;
  try {
    const res = await api(`/api/finish-steps/${id}`, {
      method: "PUT",
      body: JSON.stringify({
        finish_house_name: f.finish_house_name.value.trim(),
        process_name: f.process_name.value.trim(),
        send_date: f.send_date.value,
        complete_date: f.complete_date.value,
        input_meters: Number(f.input_meters.value || 0),
        output_qty: Number(f.output_qty.value || 0),
        output_unit: f.output_unit.value,
        unit_price: Number(f.unit_price.value || 0),
        roll_details: (f.roll_details ? f.roll_details.value : "").trim(),
      }),
    });
    closeModal();
    await loadMeta();
    if (res && res.split_remainder_meters > 0) {
      toast(`已保存修改，未投入后整的 ${fmtNum(res.split_remainder_meters)} 米已自动拆回 ${res.remainder_warehouse || "染厂仓"} (${res.remainder_lot_no})`);
    } else {
      toast("后整工序修改成功");
    }
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openClaimModal = function (lot, stage) {
  const isFin = stage === "finish";
  const lossM = isFin ? Math.max(0, Number(lot.finish_loss_meters || 0)) : Math.max(0, Number(lot.loss_meters || 0));
  const lossR = isFin ? Number(lot.finish_loss_rate || 0) : Number(lot.loss_rate || 0);
  const refUnit = isFin ? Number(lot.unit_cost || lot.grey_unit_cost || 0) : Number(lot.grey_unit_cost || 0);
  const estAmt = Math.round(lossM * refUnit * 100) / 100;

  const candidates = [];
  if (isFin && lot.finish_house_name) candidates.push({ name: lot.finish_house_name, cat: "processor", label: `后整厂 · ${lot.finish_house_name}` });
  if (lot.dye_house_name) candidates.push({ name: lot.dye_house_name, cat: "processor", label: `染厂 · ${lot.dye_house_name}` });
  if (!isFin && lot.finish_house_name) candidates.push({ name: lot.finish_house_name, cat: "processor", label: `后整厂 · ${lot.finish_house_name}` });
  if (lot.supplier_name) candidates.push({ name: lot.supplier_name, cat: "supplier", label: `白坯供应商 · ${lot.supplier_name}` });

  const optHtml = candidates.map((c) => `<option value="${esc(c.name)}||${c.cat}">${esc(c.label)}</option>`).join("");
  const summaryLine = isFin
    ? `后整投入 ${fmtNum(lot.finish_input_meters)}米 → 实际产出 ${fmtNum(lot.finish_output_meters)}米，损耗 <strong>${fmtNum(lossM)}米 (${lossR}%)</strong>`
    : `投坯 ${fmtNum(lot.grey_meters)}米 → 染厂产出 ${fmtNum(lot.finished_meters)}米，损耗 <strong>${fmtNum(lossM)}米 (${lossR}%)</strong>`;

  openModal(`
    <div class="modal-head"><h3>超耗 / 品质理赔扣款 · ${esc(lot.lot_no)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitClaim(event, ${lot.id})">
      <div style="background:var(--rose-soft);border:1px solid var(--rose-border);padding:10px 12px;border-radius:6px;margin-bottom:12px;font-size:12.5px">
        品名：<strong>${esc(lot.fabric_name)}</strong> · ${summaryLine}<br>
        <span class="muted">按当前单价估算损耗货值约 ¥${fmtMoney(estAmt)}（可根据实际协商修改最终赔款金额）</span>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>理赔责任方 *</label><select name="partner_pair" required>${optHtml}</select></div>
        <div class="form-row"><label>理赔日期</label><input type="date" name="date" value="${todayStr()}" required /></div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>理赔扣款金额（元）*</label><input type="number" step="0.01" name="amount" value="${estAmt > 0 ? estAmt : ""}" required placeholder="输入协商赔款金额" /></div>
        <div class="form-row"><label>理赔原因</label><select name="reason"><option value="${isFin ? "后整超耗理赔" : "缩率超标理赔"}">${isFin ? "后整超耗理赔" : "缩率超标理赔"}</option><option value="横档/次品理赔">横档/次品理赔</option><option value="缸皱/色差理赔">缸皱/色差理赔</option><option value="其他品质理赔">其他品质理赔</option></select></div>
      </div>
      <div class="form-row"><label>备注说明</label><input type="text" name="notes" value="缸号 ${esc(lot.lot_no)} ${esc(lot.fabric_name)} ${isFin ? "后整" : "染色"}损耗${lossR}%理赔扣款" /></div>
      <div class="modal-foot">
        <span class="muted">确认后自动抵扣该厂应付账款，并冲减本缸成本</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">确认理赔扣款</button></div>
      </div>
    </form>
  `);
};
window.submitClaim = async function (e, lotId) {
  e.preventDefault();
  const f = e.target;
  const [partner_name, partner_category] = f.partner_pair.value.split("||");
  try {
    await api(`/api/dye-lots/${lotId}/claim`, {
      method: "POST",
      body: JSON.stringify({
        partner_name,
        partner_category,
        date: f.date.value,
        amount: Number(f.amount.value),
        reason: f.reason.value,
        notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    toast(`已登记 ${partner_name} 理赔扣款，应付账款与本缸成本已自动更新`);
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

async function renderFinishLots(el) {
  const res = await api("/api/finish-steps");
  const steps = res.steps || [];
  const inProgress = steps.filter((s) => s.status === "后整中");
  const overLossFin = steps.filter((s) => s.output_meters > 0 && s.loss_rate >= 5);
  const totalFee = steps.reduce((sum, s) => sum + Number(s.fee || 0), 0);
  const uniqueLatestInFinWh = new Map();
  steps.forEach((s) => {
    if (s.step_no === s.max_step_no && s.warehouse_type === "后整仓") {
      uniqueLatestInFinWh.set(s.dye_lot_id, Number(s.stock_meters || 0));
    }
  });
  let inFinishWhM = 0;
  uniqueLatestInFinWh.forEach((v) => { inFinishWhM += v; });

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell accent-amber"><div class="kpi-label">后整加工中</div><div class="kpi-val text-orange">${inProgress.length} 道</div><div class="kpi-sub">等待录入实际产出数</div></div>
      <div class="kpi-cell accent-indigo"><div class="kpi-label">后整仓当前实际库存</div><div class="kpi-val text-navy">${fmtNum(inFinishWhM)} <span class="unit-sm">米</span></div><div class="kpi-sub">≈ ${fmtNum(inFinishWhM / YARD_TO_METER)} 码</div></div>
      <div class="kpi-cell accent-navy"><div class="kpi-label">累计后整加工费(按产出)</div><div class="kpi-val"><span class="yen">¥</span>${fmtMoney(totalFee)}</div><div class="kpi-sub">共 ${steps.length} 道后整工序，各厂独立结算</div></div>
      <div class="kpi-cell accent-rose"><div class="kpi-label">后整超耗提醒 (≥5%)</div><div class="kpi-val ${overLossFin.length ? "text-rose" : "text-emerald"}">${overLossFin.length} 道</div><div class="kpi-sub">完工后可点「下道后整」继续串联</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div>
          <h3>多道后整工序明细</h3>
          <div class="muted" style="font-size:12px;margin-top:2px">支持印花 → 贴膜 → 水洗等多道串联，各厂独立核算应付</div>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button class="btn btn-sm btn-navy" onclick="openFactoryLedgerPrintModal('finish')">打印后整存布明细表</button>
          <button class="btn btn-sm btn-outline" onclick="goRoute('dye-lots')">← 去染厂工序发第1道</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>缸号 / 道次</th><th>品名 / 色泽</th><th>本道后整厂 / 工艺</th><th>所在仓 / 状态</th><th class="num">本道投入</th><th class="num">本道产出</th><th class="num">本道损耗</th><th class="num">后整费 / 结存</th><th>操作</th></tr></thead>
          <tbody>
            ${steps.length ? steps.map((s) => {
              const isLatest = s.step_no === s.max_step_no;
              const isOver = s.output_meters > 0 && s.loss_rate >= 5;
              const lotLike = {
                id: s.dye_lot_id,
                lot_no: s.lot_no,
                fabric_name: s.fabric_name,
                color: s.color,
                supplier_name: s.supplier_name,
                dye_house_name: s.dye_house_name,
                finish_house_name: s.finish_house_name,
                finish_input_meters: s.input_meters,
                finish_output_meters: s.output_meters,
                finish_loss_meters: s.loss_meters,
                finish_loss_rate: s.loss_rate,
                stock_meters: s.stock_meters,
                unit_cost: s.unit_cost,
                grey_unit_cost: s.grey_unit_cost,
                warehouse_id: s.warehouse_id,
                warehouse_name: s.warehouse_name,
              };
              return `
              <tr>
                <td style="white-space:nowrap">
                  <code class="lot-link" title="点击查缸号全流程" onclick="openLotTraceModal(${s.dye_lot_id}, true)"><strong>${esc(s.lot_no)}</strong></code>
                  <span class="tag tag-navy" style="margin-left:4px">第${s.step_no}道</span>
                  <div class="muted">${esc(s.complete_date || s.send_date)}</div>
                </td>
                <td style="white-space:nowrap"><strong>${esc(s.fabric_name)}</strong> ${s.color ? `<span class="tag tag-gray">${esc(s.color)}</span>` : ""}</td>
                <td><strong>${esc(s.finish_house_name)}</strong><div class="muted">${esc(s.process_name || "-")}</div></td>
                <td style="white-space:nowrap">
                  <span class="tag ${s.warehouse_type === "后整仓" ? "tag-warn" : "tag-navy"}">${esc(s.warehouse_name)}</span>
                  <span class="tag ${s.status === "后整中" ? "tag-warn" : "tag-ok"}" style="margin-left:4px">${esc(s.status)}</span>
                </td>
                <td class="num" style="white-space:nowrap">${fmtNum(s.input_meters)}米<div class="muted">≈${fmtNum(s.input_meters / YARD_TO_METER)}码</div></td>
                <td class="num" style="white-space:nowrap">
                  ${s.output_meters > 0 ? `<strong>${fmtNum(s.output_meters)}米</strong><div class="muted">≈${fmtNum(s.output_meters / YARD_TO_METER)}码</div>` : `<span class="muted">待完工</span>`}
                  ${formatRollDetailsPreview(s.roll_details) ? `<div class="muted" style="font-size:11px;max-width:190px;white-space:normal;line-height:1.35;margin-top:2px;text-align:right" title="${esc(s.roll_details)}">${esc(formatRollDetailsPreview(s.roll_details, 5))}</div>` : ""}
                </td>
                <td class="num ${Math.abs(s.loss_rate) >= 5 ? "text-rose" : "muted"}" style="white-space:nowrap">
                  ${s.output_meters > 0 ? `<strong>${s.loss_rate}%</strong><div class="muted">${s.loss_meters >= 0 ? "-" : "+"}${fmtNum(Math.abs(s.loss_meters))}米</div>` : "-"}
                </td>
                <td class="num" style="white-space:nowrap">
                  <strong>¥${fmtMoney(s.fee)}</strong>
                  <div class="${isLatest ? "text-navy" : "muted"}">${isLatest ? `余 ${fmtNum(s.stock_meters)}米` : "已入下道"}</div>
                </td>
                <td style="white-space:nowrap">
                  ${s.status === "后整中" ? `<button class="btn btn-xs btn-navy" onclick='openCompleteFinishModal(${JSON.stringify(s)}, ${s.id})'>后整完工</button>` : ""}
                  ${s.status === "已完工" && isLatest && s.stock_meters > 0.01 ? `<button class="btn btn-xs btn-navy" onclick='openSendFinishModal(${JSON.stringify(lotLike)})'>＋下道后整</button>` : ""}
                  ${s.status === "已完工" && isOver ? `<button class="btn btn-xs btn-danger" onclick='openClaimModal(${JSON.stringify(lotLike)}, "finish")'>超耗理赔</button>` : ""}
                  ${renderMoreMenu(`
                    ${s.finish_house_name ? `<button class="popover-item" onclick="closePopovers();openPayModal('out','${esc(s.finish_house_name)}','processor',${Number(s.fee || 0)})">给后整厂付款</button>` : ""}
                    ${s.status === "已完工" && !isOver ? `<button class="popover-item" onclick='closePopovers();openClaimModal(${JSON.stringify(lotLike)}, "finish")'>后整理赔</button>` : ""}
                    ${isLatest && s.stock_meters > 0.01 ? `<button class="popover-item" onclick='closePopovers();openTransferModal(${JSON.stringify(lotLike)})'>调拨转仓</button>` : ""}
                    <button class="popover-item" onclick='closePopovers();openEditFinishStepModal(${JSON.stringify(s)})'>修改工序</button>
                    ${app.user.role === "老板" ? `<button class="popover-item danger" onclick="closePopovers();deleteFinishStep(${s.id}, ${s.step_no})">删除工序</button>` : ""}
                  `)}
                </td>
              </tr>`;
            }).join("") : `<tr><td colspan="9" class="muted" style="text-align:center;padding:28px">暂无后整工序记录，请先在「染厂工序」对已完工缸号点「发往后整」</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

window.openTransferModal = function (lot) {
  const whOpts = app.meta.warehouses.map((w) => `<option value="${w.id}" ${w.id === lot.warehouse_id ? "disabled" : ""}>${esc(w.name)}${w.id === lot.warehouse_id ? " (当前仓)" : ""}</option>`).join("");
  const availM = Number(lot.stock_meters || 0);
  openModal(`
    <div class="modal-head"><h3>手工调拨转仓（支持部分转仓）· ${esc(lot.lot_no)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitTransfer(event, ${lot.id})">
      <div class="form-row"><label>当前仓库</label><input type="text" value="${esc(lot.warehouse_name)}（结存 ${fmtNum(availM)} 米 ≈ ${fmtNum(availM / YARD_TO_METER)} 码）" disabled /></div>
      <div class="form-grid-3">
        <div class="form-row"><label>本次调拨数量 *</label><input type="number" step="0.01" name="quantity" value="${availM}" required /></div>
        <div class="form-row"><label>单位</label><select name="unit"><option value="米">米</option><option value="码">码</option></select></div>
        <div class="form-row"><label>调拨日期</label><input type="date" name="date" value="${todayStr()}" /></div>
      </div>
      <div class="form-row"><label>调入目标仓 *</label><select name="to_warehouse_id" required>${whOpts}</select></div>
      <div class="form-row"><label>备注</label><input type="text" name="notes" placeholder="如：先拉一半回主库 / 转后整厂" /></div>
      <div class="modal-foot">
        <span class="muted">填部分数量会自动拆出子段转入目标仓，余数留在原仓</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">确认调拨</button></div>
      </div>
    </form>
  `);
};
window.submitTransfer = async function (e, lotId) {
  e.preventDefault();
  const f = e.target;
  try {
    const res = await api("/api/transfers", {
      method: "POST",
      body: JSON.stringify({
        dye_lot_id: lotId,
        quantity: Number(f.quantity.value),
        unit: f.unit.value,
        to_warehouse_id: Number(f.to_warehouse_id.value),
        date: f.date.value,
        notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    toast(res.split ? `部分调拨成功！已拆出 ${res.lot_no}，余数留在原仓` : "整缸调拨转仓成功");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.deleteDyeLot = async function (id, lotNo) {
  if (!(await appleConfirm(`确定删除缸号 ${lotNo} 吗？对应的投坯白坯米数将自动退回白坯库存。`, "删除缸号", "删除"))) return;
  try {
    await api(`/api/dye-lots/${id}`, { method: "DELETE" });
    toast("已删除缸号并退回白坯库存");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.deleteTransfer = async function (id) {
  if (!(await appleConfirm("确定删除这条调拨记录吗？", "删除调拨记录", "删除"))) return;
  try {
    await api(`/api/transfers/${id}`, { method: "DELETE" });
    toast("已删除调拨记录");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

// ==================== 6. TRANSFERS ====================
async function renderTransfers(el) {
  const res = await api("/api/transfers" + (app.subState.manualTransfersOnly ? "?manual_only=1" : ""));
  const list = res.transfers;
  const totalM = list.reduce((s, t) => s + t.meters, 0);
  const backMain = list.filter((t) => t.to_warehouse_name === "主库").reduce((s, t) => s + t.meters, 0);

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell"><div class="kpi-label">调拨单数</div><div class="kpi-val text-navy">${list.length} 张</div></div>
      <div class="kpi-cell"><div class="kpi-label">累计调拨米数</div><div class="kpi-val">${fmtNum(totalM)} 米</div></div>
      <div class="kpi-cell"><div class="kpi-label">加工回主库</div><div class="kpi-val text-emerald">${fmtNum(backMain)} 米</div></div>
      <div class="kpi-cell"><div class="kpi-label">说明</div><div class="kpi-sub" style="margin-top:4px">投坯、染厂出仓、后整均自动生成转仓单</div></div>
    </div>
    <div class="card">
      <div class="card-head">
        <h3>调拨与转仓流水</h3>
        <label style="font-size:12.5px;cursor:pointer">
          <input type="checkbox" ${app.subState.manualTransfersOnly ? "checked" : ""} onchange="app.subState.manualTransfersOnly=this.checked;renderCurrentRoute()" /> 只看手工调拨单
        </label>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>调拨单号</th><th>日期</th><th>类型</th><th>缸号 / 批号</th><th>品名</th><th>调出仓 → 调入仓</th><th class="num">数量(米)</th><th>经办</th><th>备注</th><th>操作</th></tr></thead>
          <tbody>
            ${list.length ? list.map((t) => `
              <tr>
                <td><code>${esc(t.bill_no)}</code></td>
                <td>${esc(t.date)}</td>
                <td><span class="tag tag-navy">${esc(t.transfer_type)}</span></td>
                <td><code>${esc(t.ref_no)}</code></td>
                <td><strong>${esc(t.fabric_name)}</strong></td>
                <td>${esc(t.from_warehouse_name)} → <strong>${esc(t.to_warehouse_name)}</strong></td>
                <td class="num"><strong>${fmtNum(t.meters)}</strong></td>
                <td class="muted">${esc(t.operator || "-")}</td>
                <td class="muted">${esc(t.notes || "-")}</td>
                <td>${app.user.role === "老板" ? `<button class="btn btn-xs btn-danger" onclick="deleteTransfer(${t.id})">删</button>` : ""}</td>
              </tr>`).join("") : `<tr><td colspan="10" class="muted" style="text-align:center;padding:28px">暂无调拨记录</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

// ==================== 7. INVENTORY (OVERVIEW & WAREHOUSES) ====================
async function renderInvOverview(el) {
  const res = await api("/api/inventory");
  const items = res.items;
  const st = res.stage_totals || {};

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell accent-amber"><div class="kpi-label">1. 白坯仓实际米数</div><div class="kpi-val">${fmtNum(st.grey_meters)} <span class="unit-sm">米</span></div><div class="kpi-sub">货值 ¥${fmtMoney(st.grey_amount)}</div></div>
      <div class="kpi-cell accent-indigo"><div class="kpi-label">2. 染厂仓实际米数</div><div class="kpi-val text-navy">${fmtNum(st.dye_wh_meters)} <span class="unit-sm">米</span></div><div class="kpi-sub">≈ ${fmtNum(st.dye_wh_meters / YARD_TO_METER)} 码 · 货值 ¥${fmtMoney(st.dye_wh_amount)}</div></div>
      <div class="kpi-cell accent-orange"><div class="kpi-label">3. 后整仓实际米数</div><div class="kpi-val text-orange">${fmtNum(st.finish_wh_meters)} <span class="unit-sm">米</span></div><div class="kpi-sub">≈ ${fmtNum(st.finish_wh_meters / YARD_TO_METER)} 码 · 货值 ¥${fmtMoney(st.finish_wh_amount)}</div></div>
      <div class="kpi-cell accent-emerald"><div class="kpi-label">4. 成品主库实际米数</div><div class="kpi-val text-emerald">${fmtNum(st.main_finished_meters)} <span class="unit-sm">米</span></div><div class="kpi-sub">货值 ¥${fmtMoney(st.main_finished_amount)}</div></div>
    </div>

    <div class="card">
      <div class="card-head"><h3>全工序分仓库存明细（白坯仓 · 染厂仓 · 后整仓 · 成品主库）</h3></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>所在仓</th><th>仓库类型</th><th>缸号 / 单号</th><th>品名</th><th>色泽</th><th>阶段</th><th>供应商</th><th class="num">实际在库(米)</th><th class="num">单位成本</th><th class="num">在库金额</th><th>入库/投坯日</th></tr></thead>
          <tbody>
            ${items.length ? items.map((i) => `
              <tr>
                <td><strong>${esc(i.warehouse_name)}</strong></td>
                <td><span class="tag ${i.warehouse_type === "后整仓" ? "tag-warn" : i.warehouse_type === "染厂仓" ? "tag-navy" : "tag-ok"}">${esc(i.warehouse_type)}</span></td>
                <td>${i.item_type === "缸货" ? `<code class="lot-link" title="点击查缸号全流程" onclick="openLotTraceModal('${esc(i.ref_no)}')">${esc(i.ref_no)}</code>` : `<code>${esc(i.ref_no)}</code>`}</td>
                <td><strong>${esc(i.fabric_name)}</strong></td>
                <td>${esc(i.color || "-")}</td>
                <td><span class="tag ${i.stage_label.includes("中") ? "tag-warn" : "tag-gray"}">${esc(i.stage_label)}</span></td>
                <td class="muted">${esc(i.supplier_name || "-")}</td>
                <td class="num">
                  <strong>${fmtNum(i.stock_meters)}</strong>
                  ${formatRollDetailsPreview(i.roll_details) ? `<div class="muted" style="font-size:11px;max-width:185px;white-space:normal;line-height:1.35;margin-top:2px;text-align:right" title="${esc(i.roll_details)}">${esc(formatRollDetailsPreview(i.roll_details, 5))}</div>` : ""}
                </td>
                <td class="num">${Number(i.unit_cost).toFixed(2)}</td>
                <td class="num"><strong>${fmtMoney(i.stock_amount)}</strong></td>
                <td class="muted">${esc(i.in_date)}</td>
              </tr>`).join("") : `<tr><td colspan="11" class="muted" style="text-align:center;padding:28px">当前无库存</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

async function renderInvWarehouses(el) {
  const res = await api("/api/inventory");
  const whs = res.warehouses;
  if (!app.subState.selectedWarehouseId && whs.length) app.subState.selectedWarehouseId = whs[0].id;
  const selWh = whs.find((w) => w.id === app.subState.selectedWarehouseId) || whs[0];
  const selItems = selWh ? res.items.filter((i) => i.warehouse_id === selWh.id) : [];

  el.innerHTML = `
    <div class="grid-split">
      <div class="card">
        <div class="card-head">
          <h3>仓库列表 (${whs.length})</h3>
          <button class="btn btn-xs btn-outline" onclick="syncWarehouses()">同步临时库</button>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>仓库</th><th class="num">在库(米)</th><th class="num">金额</th></tr></thead>
            <tbody>
              ${whs.map((w) => `
                <tr class="${selWh && selWh.id === w.id ? "selected-row" : ""}" style="cursor:pointer" onclick="app.subState.selectedWarehouseId=${w.id};renderCurrentRoute()">
                  <td><strong>${esc(w.name)}</strong><div class="muted">${esc(w.type)}</div></td>
                  <td class="num">${fmtNum(w.stock_meters)}</td>
                  <td class="num">${fmtMoney(w.stock_amount)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head">
          <h3>${selWh ? esc(selWh.name) : ""} · 在库明细</h3>
          <span class="muted">共 ${selItems.length} 项 · 合计 ${selWh ? fmtNum(selWh.stock_meters) : 0} 米 / ${selWh ? fmtMoney(selWh.stock_amount) : "0.00"} 元</span>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>类型</th><th>缸号 / 单号</th><th>品名</th><th>色泽</th><th>阶段</th><th class="num">在库(米)</th><th class="num">单价</th><th class="num">金额</th></tr></thead>
            <tbody>
              ${selItems.length ? selItems.map((i) => `
                <tr>
                  <td><span class="tag tag-gray">${esc(i.item_type)}</span></td>
                  <td>${i.item_type === "缸货" ? `<code class="lot-link" title="点击查缸号全流程" onclick="openLotTraceModal('${esc(i.ref_no)}')">${esc(i.ref_no)}</code>` : `<code>${esc(i.ref_no)}</code>`}</td>
                  <td><strong>${esc(i.fabric_name)}</strong></td>
                  <td>${esc(i.color || "-")}</td>
                  <td>${esc(i.stage_label)}</td>
                  <td class="num">
                    <strong>${fmtNum(i.stock_meters)}</strong>
                    ${formatRollDetailsPreview(i.roll_details) ? `<div class="muted" style="font-size:11px;max-width:180px;white-space:normal;line-height:1.35;margin-top:2px;text-align:right" title="${esc(i.roll_details)}">${esc(formatRollDetailsPreview(i.roll_details, 5))}</div>` : ""}
                  </td>
                  <td class="num">${Number(i.unit_cost).toFixed(2)}</td>
                  <td class="num"><strong>${fmtMoney(i.stock_amount)}</strong></td>
                </tr>`).join("") : `<tr><td colspan="8" class="muted" style="text-align:center;padding:36px">该仓库目前为空</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  `;
}
window.syncWarehouses = async function () {
  await api("/api/settings/sync-warehouses", { method: "POST" });
  await loadMeta();
  toast("已为全部染厂/后整厂同步临时库");
  renderCurrentRoute();
};

// ==================== 8. RECONCILIATION (CUSTOMERS & PAYABLES) ====================
async function renderReconCustomers(el) {
  const mode = app.subState.custMode;
  const mYear = app.year || String(new Date().getFullYear());
  const mMonth = app.month || String(new Date().getMonth() + 1).padStart(2, "0");
  const q = mode === "monthly"
    ? `?mode=monthly&year=${mYear}&month=${mMonth}&salesperson=${encodeURIComponent(app.subState.custSalesperson)}`
    : qsPeriod({ mode: "ledger", salesperson: app.subState.custSalesperson });
  const res = await api("/api/reconciliation/customers" + q);
  const rows = res.rows;

  const isM = mode === "monthly";
  const kTotal = rows.reduce((s, r) => s + (isM ? r.current_amount : r.total_amount), 0);
  const kPaid = rows.reduce((s, r) => s + (isM ? r.current_paid : r.paid_amount), 0);
  const kUnpaid = rows.reduce((s, r) => s + (isM ? r.ending : r.unpaid_amount), 0);
  const kOpen = isM ? rows.reduce((s, r) => s + r.opening, 0) : 0;
  const shownRows = rows.filter((r) => {
    const bal = isM ? r.ending : r.unpaid_amount;
    if (app.subState.custBalFilter === "unpaid") return bal > 0.01;
    if (app.subState.custBalFilter === "settled") return bal <= 0.01;
    return true;
  });

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell"><div class="kpi-label">${isM ? "月末未结应收" : "累计未结应收"}</div><div class="kpi-val text-orange">${fmtMoney(kUnpaid)}</div><div class="kpi-sub">${rows.filter((r) => (isM ? r.ending : r.unpaid_amount) > 0.01).length} 家有欠款</div></div>
      <div class="kpi-cell"><div class="kpi-label">${isM ? "月初结转" : "累计应收总额"}</div><div class="kpi-val text-navy">${fmtMoney(isM ? kOpen : kTotal)}</div></div>
      <div class="kpi-cell"><div class="kpi-label">${isM ? "本月销售" : "已收款"}</div><div class="kpi-val ${isM ? "" : "text-emerald"}">${fmtMoney(isM ? kTotal : kPaid)}</div></div>
      <div class="kpi-cell"><div class="kpi-label">${isM ? "本月已收" : "结清率"}</div><div class="kpi-val text-emerald">${isM ? fmtMoney(kPaid) : (kTotal > 0 ? (kPaid / kTotal * 100).toFixed(1) + "%" : "0%")}</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
          <div class="seg-tabs">
            <button class="seg-tab ${mode === "ledger" ? "active" : ""}" onclick="app.subState.custMode='ledger';renderCurrentRoute()">台账汇总</button>
            <button class="seg-tab ${mode === "monthly" ? "active" : ""}" onclick="app.subState.custMode='monthly';renderCurrentRoute()">月度结转 (${mYear}-${mMonth})</button>
          </div>
          <div class="seg-tabs">
            ${[["", "全部"], ["unpaid", "待收款"], ["settled", "已结清"]].map(([k, lbl]) => `
              <button class="seg-tab ${app.subState.custBalFilter === k ? "active" : ""}" onclick="app.subState.custBalFilter='${k}';renderCurrentRoute()">${lbl}</button>
            `).join("")}
          </div>
          <select class="input-xs" onchange="app.subState.custSalesperson=this.value;renderCurrentRoute()">
            <option value="">全部业务员</option>
            ${app.meta.salespersons.map((s) => `<option value="${esc(s.name)}" ${app.subState.custSalesperson === s.name ? "selected" : ""}>${esc(s.name)}</option>`).join("")}
          </select>
        </div>
        <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
          <button class="btn btn-sm btn-outline" onclick="openAddPartnerModal('customer','公司')">＋ 新增客户</button>
          ${app.user.role === "老板" ? `<button class="btn btn-sm btn-outline" onclick="openManageCustomersModal()">管理 / 删除客户</button>` : ""}
          ${app.user.role === "老板" ? `<button class="btn btn-sm btn-outline" onclick="openManageSalespersonsModal()">管理业务员</button>` : ""}
          <button class="btn btn-sm btn-navy" onclick="openOpeningBalanceModal('customer')">＋ 录入期初欠款</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            ${isM
              ? `<tr><th>客户名称</th><th>业务员</th><th class="num">月初未结</th><th class="num">本月销售</th><th class="num">本月调账</th><th class="num">本月已收</th><th class="num">月末未结</th><th>操作</th></tr>`
              : `<tr><th>客户名称</th><th>业务员</th><th class="num">累计应收</th><th class="num">已收款</th><th class="num">未结应收</th><th class="num">单数</th><th>操作</th></tr>`}
          </thead>
          <tbody>
            ${shownRows.length ? shownRows.map((r) => {
              const bal = isM ? r.ending : r.unpaid_amount;
              const totAmt = isM ? (Math.abs(r.opening) + Math.abs(r.current_amount) + Math.abs(r.current_paid)) : (Math.abs(r.total_amount) + Math.abs(r.paid_amount));
              const hasTx = totAmt > 0.01;
              const settled = bal <= 0.01;
              const statusBadge = bal > 0.01
                ? `<span class="tag tag-warn" style="margin-left:6px">待收款</span>`
                : bal < -0.01
                  ? `<span class="tag tag-navy" style="margin-left:6px">有预收款</span>`
                  : hasTx
                    ? `<span class="tag tag-ok" style="margin-left:6px">已结清</span>`
                    : `<span class="tag tag-gray" style="margin-left:6px">暂无应收</span>`;
              const pendHint = Number(r.pending_amount || 0) > 0.01
                ? `<div class="muted" style="font-size:11.5px;margin-top:2px">在手待发 ${r.pending_count || 1} 单 · 约 ¥${fmtMoney(r.pending_amount)}（未发不计欠款）</div>`
                : "";
              const custRec = (app.meta.partners || []).find((p) => p.name === r.partner_name && p.category === "customer");
              return `
                <tr>
                  <td>
                    <strong style="cursor:pointer;color:var(--navy)" onclick="openStatementModal('${esc(r.partner_name)}','customer')">${esc(r.partner_name)}</strong>
                    ${statusBadge}
                    ${pendHint}
                  </td>
                  <td class="muted">${esc(r.salesperson || "-")}</td>
                  ${isM
                    ? `<td class="num">${fmtMoney(r.opening)}</td><td class="num">${fmtMoney(r.current_amount)}</td><td class="num">${fmtMoney(r.current_adj)}</td><td class="num text-emerald">${fmtMoney(r.current_paid)}</td><td class="num ${settled ? "muted" : "text-orange"}"><strong>${fmtMoney(r.ending)}</strong></td>`
                    : `<td class="num">${fmtMoney(r.total_amount)}</td><td class="num text-emerald">${fmtMoney(r.paid_amount)}</td><td class="num ${settled ? "muted" : "text-orange"}"><strong>${fmtMoney(bal)}</strong></td><td class="num">${r.order_count}</td>`}
                  <td style="white-space:nowrap">
                    ${settled
                      ? `<button class="btn btn-xs btn-outline" onclick="openPayModal('in','${esc(r.partner_name)}','customer',0)">预收</button>`
                      : `<button class="btn btn-xs btn-navy" onclick="openPayModal('in','${esc(r.partner_name)}','customer',${Math.max(0, bal)})">收款</button>`}
                    <button class="btn btn-xs btn-outline" onclick="openCustomerOrdersManageModal('${esc(r.partner_name)}')">修改</button>
                    <button class="btn btn-xs btn-outline" onclick="openAdjustModal('${esc(r.partner_name)}','customer')">调账</button>
                    <button class="btn btn-xs btn-outline" onclick="openStatementModal('${esc(r.partner_name)}','customer')">对账单</button>
                    ${app.user.role === "老板" && custRec ? `<button class="btn btn-xs btn-danger" onclick="deletePartnerById(${custRec.id},'${esc(custRec.name)}')">删</button>` : ""}
                  </td>
                </tr>`;
            }).join("") : `<tr><td colspan="8" class="muted" style="text-align:center;padding:28px">暂无符合条件的客户往来记录</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

async function renderReconPayables(el) {
  const mode = app.subState.payMode;
  const mYear = app.year || String(new Date().getFullYear());
  const mMonth = app.month || String(new Date().getMonth() + 1).padStart(2, "0");
  const q = mode === "monthly"
    ? `?mode=monthly&year=${mYear}&month=${mMonth}&sub_filter=${encodeURIComponent(app.subState.payFilter)}`
    : qsPeriod({ mode: "ledger", sub_filter: app.subState.payFilter });
  const res = await api("/api/reconciliation/payables" + q);
  const rows = res.rows;

  const isM = mode === "monthly";
  const kTotal = rows.reduce((s, r) => s + (isM ? r.current_amount : r.total_amount), 0);
  const kPaid = rows.reduce((s, r) => s + (isM ? r.current_paid : r.paid_amount), 0);
  const kUnpaid = rows.reduce((s, r) => s + (isM ? r.ending : r.unpaid_amount), 0);
  const shownRows = rows.filter((r) => {
    const bal = isM ? r.ending : r.unpaid_amount;
    if (app.subState.payBalFilter === "unpaid") return bal > 0.01;
    if (app.subState.payBalFilter === "settled") return bal <= 0.01;
    return true;
  });

  el.innerHTML = `
    <div class="kpi-strip cols-4">
      <div class="kpi-cell"><div class="kpi-label">${isM ? "月末未付合计" : "累计未付合计"}</div><div class="kpi-val text-rose">${fmtMoney(kUnpaid)}</div><div class="kpi-sub">${rows.filter((r) => (isM ? r.ending : r.unpaid_amount) > 0.01).length} 家待付款</div></div>
      <div class="kpi-cell"><div class="kpi-label">${isM ? "本月应付发生" : "累计应付总额"}</div><div class="kpi-val text-navy">${fmtMoney(kTotal)}</div><div class="kpi-sub">货款 + 染费 + 后整费</div></div>
      <div class="kpi-cell"><div class="kpi-label">${isM ? "本月已付" : "已付总额"}</div><div class="kpi-val text-emerald">${fmtMoney(kPaid)}</div></div>
      <div class="kpi-cell"><div class="kpi-label">往来单位数</div><div class="kpi-val">${rows.length} 家</div></div>
    </div>

    <div class="card">
      <div class="card-head">
        <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
          <div class="seg-tabs">
            <button class="seg-tab ${mode === "ledger" ? "active" : ""}" onclick="app.subState.payMode='ledger';renderCurrentRoute()">台账汇总</button>
            <button class="seg-tab ${mode === "monthly" ? "active" : ""}" onclick="app.subState.payMode='monthly';renderCurrentRoute()">月度结转 (${mYear}-${mMonth})</button>
          </div>
          <div class="seg-tabs">
            ${[["", "全部"], ["白坯", "白坯商"], ["色布", "色布商"], ["染厂", "染厂"], ["后整", "后整厂"]].map(([k, lbl]) => `
              <button class="seg-tab ${app.subState.payFilter === k ? "active" : ""}" onclick="app.subState.payFilter='${k}';renderCurrentRoute()">${lbl}</button>
            `).join("")}
          </div>
          <div class="seg-tabs">
            ${[["", "全部状态"], ["unpaid", "待付款"], ["settled", "已结清"]].map(([k, lbl]) => `
              <button class="seg-tab ${app.subState.payBalFilter === k ? "active" : ""}" onclick="app.subState.payBalFilter='${k}';renderCurrentRoute()">${lbl}</button>
            `).join("")}
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          <button class="btn btn-sm btn-outline" onclick="openAddPartnerModal('processor','染厂')">＋ 新增供应商 / 加工厂</button>
          ${app.user.role === "老板" ? `<button class="btn btn-sm btn-outline" onclick="openManagePartnersModal()">管理 / 删除</button>` : ""}
          <button class="btn btn-sm btn-navy" onclick="openOpeningBalanceModal('payable')">＋ 录入期初欠款</button>
        </div>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            ${isM
              ? `<tr><th>单位名称</th><th>类型</th><th class="num">月初未付</th><th class="num">本月发生</th><th class="num">本月调账</th><th class="num">本月已付</th><th class="num">月末未付</th><th>操作</th></tr>`
              : `<tr><th>单位名称</th><th>类型</th><th>最近往来</th><th class="num">累计应付</th><th class="num">已付</th><th class="num">未付余额</th><th>操作</th></tr>`}
          </thead>
          <tbody>
            ${shownRows.length ? shownRows.map((r) => {
              const bal = isM ? r.ending : r.unpaid_amount;
              const totAmt = isM ? (Math.abs(r.opening) + Math.abs(r.current_amount) + Math.abs(r.current_paid)) : (Math.abs(r.total_amount) + Math.abs(r.paid_amount));
              const hasTx = totAmt > 0.01;
              const settled = bal <= 0.01;
              const statusBadge = bal > 0.01
                ? `<span class="tag tag-warn" style="margin-left:6px">待付款</span>`
                : bal < -0.01
                  ? `<span class="tag tag-navy" style="margin-left:6px">有预付款</span>`
                  : hasTx
                    ? `<span class="tag tag-ok" style="margin-left:6px">已结清</span>`
                    : `<span class="tag tag-gray" style="margin-left:6px">暂无应付</span>`;
              const partnerRec = (app.meta.partners || []).find((p) => p.name === r.partner_name && p.category === r.category);
              return `
                <tr>
                  <td>
                    <strong style="cursor:pointer;color:var(--navy)" onclick="openStatementModal('${esc(r.partner_name)}','payable')">${esc(r.partner_name)}</strong>
                    ${statusBadge}
                  </td>
                  <td><span class="tag ${r.category === "processor" ? "tag-warn" : "tag-navy"}">${esc(r.sub_type)}</span></td>
                  ${isM
                    ? `<td class="num">${fmtMoney(r.opening)}</td><td class="num">${fmtMoney(r.current_amount)}</td><td class="num">${fmtMoney(r.current_adj)}</td><td class="num text-emerald">${fmtMoney(r.current_paid)}</td><td class="num ${settled ? "muted" : "text-rose"}"><strong>${fmtMoney(r.ending)}</strong></td>`
                    : `<td class="muted">${esc(r.latest_date || "-")}</td><td class="num">${fmtMoney(r.total_amount)}</td><td class="num text-emerald">${fmtMoney(r.paid_amount)}</td><td class="num ${settled ? "muted" : "text-rose"}"><strong>${fmtMoney(bal)}</strong></td>`}
                  <td style="white-space:nowrap">
                    ${settled
                      ? `<button class="btn btn-xs btn-outline" onclick="openPayModal('out','${esc(r.partner_name)}','${esc(r.category)}',0)">预付</button>`
                      : `<button class="btn btn-xs btn-navy" onclick="openPayModal('out','${esc(r.partner_name)}','${esc(r.category)}',${Math.max(0, bal)})">付款</button>`}
                    <button class="btn btn-xs btn-outline" onclick="openAdjustModal('${esc(r.partner_name)}','${esc(r.category)}')">调账</button>
                    <button class="btn btn-xs btn-outline" onclick="openStatementModal('${esc(r.partner_name)}','payable')">对账单</button>
                    ${app.user.role === "老板" && partnerRec ? `<button class="btn btn-xs btn-danger" onclick="deletePartnerById(${partnerRec.id},'${esc(partnerRec.name)}')">删</button>` : ""}
                  </td>
                </tr>`;
            }).join("") : `<tr><td colspan="8" class="muted" style="text-align:center;padding:28px">暂无符合条件的供应商或加工厂记录</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

// ==================== PAYMENT / ADJUSTMENT / STATEMENT MODALS ====================
window.quickSettlePayment = async function (direction, partnerName, category, amount) {
  const amt = Math.round(Number(amount || 0) * 100) / 100;
  if (amt <= 0) return toast("当前余额已为 0，无需结清");
  const verb = direction === "in" ? "收款结清" : "付款结清";
  const defAcc = (app.meta.accounts && app.meta.accounts[0] && app.meta.accounts[0].name) || "微信";
  if (!(await appleConfirm(`确定按「${defAcc}」账户一键${verb}【${partnerName}】全部未结余额 ¥${fmtMoney(amt)} 吗？`, `一键${verb}`, `确认${verb}`))) return;
  try {
    await api("/api/payments", {
      method: "POST",
      body: JSON.stringify({
        direction,
        partner_name: partnerName,
        partner_category: category,
        date: todayStr(),
        account_name: defAcc,
        amount: amt,
        notes: `一键${verb}`,
      }),
    });
    toast(`${partnerName} 已一键${verb} ¥${fmtMoney(amt)}`);
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openPayModal = function (direction, partnerName, category, defaultAmt) {
  const title = direction === "in" ? `登记客户收款 · ${partnerName}` : `登记付款 · ${partnerName}`;
  const accOpts = app.meta.accounts.map((a) => `<option value="${esc(a.name)}">${esc(a.name)}</option>`).join("");
  const baseAmt = Math.round(Number(defaultAmt || 0) * 100) / 100;
  const halfAmt = Math.round(baseAmt * 50) / 100;
  const p30Amt = Math.round(baseAmt * 30) / 100;
  const floor100 = Math.floor(baseAmt / 100) * 100;
  openModal(`
    <div class="modal-head"><h3>${esc(title)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" id="payModalForm" onsubmit="submitPayment(event,'${direction}','${esc(partnerName)}','${esc(category)}')">
      <div class="form-grid-2">
        <div class="form-row"><label>日期</label><input type="date" name="date" value="${todayStr()}" required /></div>
        <div class="form-row"><label>结算账户</label><select name="account_name">${accOpts}</select></div>
      </div>
      <div class="form-row">
        <label>${direction === "in" ? "收款" : "付款"}金额（元）*</label>
        <input type="number" step="0.01" name="amount" value="${baseAmt || ""}" required />
        ${baseAmt > 0 ? `
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px">
            <button type="button" class="btn btn-xs btn-outline" onclick="document.querySelector('#payModalForm [name=amount]').value=${baseAmt}">全额结清 ¥${fmtNum(baseAmt)}</button>
            <button type="button" class="btn btn-xs btn-outline" onclick="document.querySelector('#payModalForm [name=amount]').value=${halfAmt}">付一半 ¥${fmtNum(halfAmt)}</button>
            <button type="button" class="btn btn-xs btn-outline" onclick="document.querySelector('#payModalForm [name=amount]').value=${p30Amt}">30% ¥${fmtNum(p30Amt)}</button>
            ${floor100 > 0 && floor100 < baseAmt ? `<button type="button" class="btn btn-xs btn-outline" onclick="document.querySelector('#payModalForm [name=amount]').value=${floor100}">抹零 ¥${fmtNum(floor100)}</button>` : ""}
          </div>
        ` : ""}
      </div>
      <div class="form-row"><label>备注</label><input type="text" name="notes" placeholder="如：微信转账 / 货款结清" /></div>
      <div class="modal-foot">
        <span></span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存核销</button></div>
      </div>
    </form>
  `);
};
window.submitPayment = async function (e, direction, partnerName, category) {
  e.preventDefault();
  const f = e.target;
  try {
    await api("/api/payments", {
      method: "POST",
      body: JSON.stringify({
        direction, partner_name: partnerName, partner_category: category,
        date: f.date.value, account_name: f.account_name.value,
        amount: Number(f.amount.value), notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    toast(direction === "in" ? "收款登记成功" : "付款登记成功");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openOpeningBalanceModal = function (side) {
  const isCust = side === "customer";
  const dlId = isCust ? "dlCustomers" : "";
  const partnerHints = isCust
    ? ""
    : `<datalist id="dlPayableAll">${app.meta.partners.filter((p) => p.category !== "customer").map((p) => `<option value="${esc(p.name)}"></option>`).join("")}</datalist>`;
  openModal(`
    <div class="modal-head"><h3>录入期初欠款（${isCust ? "客户应收期初" : "供应商 / 加工厂应付期初"}）</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    ${partnerHints}
    <form class="modal-body" onsubmit="submitOpeningBalance(event, '${side}')">
      <div style="background:var(--ice);padding:10px 12px;border-radius:6px;margin-bottom:12px;font-size:12.5px">
        用于把老账本里<strong>历史结转欠款</strong>直接录入系统，自动计入该单位应收/应付余额与对账单的「期初结转」。
      </div>
      <div class="form-grid-2">
        <div class="form-row">
          <label>${isCust ? "客户名称 *" : "供应商 / 加工厂名称 *"}</label>
          <input type="text" name="partner_name" list="${isCust ? "dlCustomers" : "dlPayableAll"}" required placeholder="选择或直接输入新单位" />
        </div>
        ${isCust
          ? `<div class="form-row"><label>期初结转日期 *</label><input type="date" name="date" value="${new Date().getFullYear()}-01-01" required /></div>`
          : `<div class="form-row"><label>单位类型 *</label><select name="sub_type"><option value="白坯">供应商 · 白坯</option><option value="色布">供应商 · 色布</option><option value="染厂">加工厂 · 染厂</option><option value="后整">加工厂 · 后整</option></select></div>`}
      </div>
      <div class="form-grid-2">
        ${isCust ? "" : `<div class="form-row"><label>期初结转日期 *</label><input type="date" name="date" value="${new Date().getFullYear()}-01-01" required /></div>`}
        <div class="form-row"><label>期初欠款金额（元）*</label><input type="number" step="0.01" name="amount" required placeholder="输入历史欠款总额" /></div>
        <div class="form-row"><label>备注</label><input type="text" name="notes" value="老账本结转期初欠款" /></div>
      </div>
      <div class="modal-foot">
        <span class="muted">录错可在该单位「对账单」中一键删除</span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存期初欠款</button></div>
      </div>
    </form>
  `);
};
window.submitOpeningBalance = async function (e, side) {
  e.preventDefault();
  const f = e.target;
  const sub = f.sub_type ? f.sub_type.value : "公司";
  const cat = side === "customer" ? "customer" : (sub === "染厂" || sub === "后整" ? "processor" : "supplier");
  try {
    await api("/api/adjustments", {
      method: "POST",
      body: JSON.stringify({
        partner_name: f.partner_name.value.trim(),
        partner_category: cat,
        sub_type: sub,
        date: f.date.value,
        reason: "期初结转",
        adjust_dir: "increase",
        amount: Number(f.amount.value),
        notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    await loadMeta();
    toast("期初欠款已录入");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openAdjustModal = function (partnerName, category) {
  openModal(`
    <div class="modal-head"><h3>金额调整（调账）· ${esc(partnerName)}</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitAdjustment(event,'${esc(partnerName)}','${esc(category)}')">
      <div class="muted" style="margin-bottom:10px">调账只改往来未结金额（如短码扣款、次品理赔、抹零折让、录入期初欠款），不动原单据和库存。</div>
      <div class="form-grid-2">
        <div class="form-row"><label>日期</label><input type="date" name="date" value="${todayStr()}" required /></div>
        <div class="form-row"><label>调整原因</label><select name="reason"><option>短码扣款</option><option>次品理赔</option><option>折让抹零</option><option>回修核减</option><option>期初结转</option><option>其他调账</option></select></div>
      </div>
      <div class="form-grid-2">
        <div class="form-row"><label>方向</label><select name="adjust_dir"><option value="decrease">减少未结（扣款/折让/理赔）</option><option value="increase">增加未结（补差/期初欠款）</option></select></div>
        <div class="form-row"><label>金额（元）*</label><input type="number" step="0.01" name="amount" required /></div>
      </div>
      <div class="form-row"><label>备注</label><input type="text" name="notes" placeholder="填写原因说明" /></div>
      <div class="modal-foot">
        <span></span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存调账</button></div>
      </div>
    </form>
  `);
};
window.submitAdjustment = async function (e, partnerName, category) {
  e.preventDefault();
  const f = e.target;
  try {
    await api("/api/adjustments", {
      method: "POST",
      body: JSON.stringify({
        partner_name: partnerName, partner_category: category,
        date: f.date.value, reason: f.reason.value,
        adjust_dir: f.adjust_dir.value, amount: Number(f.amount.value),
        notes: f.notes.value.trim(),
      }),
    });
    closeModal();
    toast("调账已保存");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

window.openStatementModal = async function (partnerName, partnerType) {
  const st = await api("/api/reconciliation/statement" + qsPeriod({ partner_name: partnerName, partner_type: partnerType }));
  const isCust = partnerType === "customer";
  const exportUrl = "/api/export/statement-csv" + qsPeriod({ partner_name: partnerName, partner_type: partnerType });

  openModal(`
    <div class="modal-head no-print">
      <h3>往来对账单 · ${esc(partnerName)}</h3>
      <div style="display:flex;gap:8px">
        <a class="btn btn-xs btn-outline" href="${exportUrl}">导出 CSV</a>
        <button class="btn btn-xs btn-navy" onclick="window.print()">打印 / 存 PDF</button>
        <button class="link-btn" onclick="closeModal()">✕</button>
      </div>
    </div>
    <div class="modal-body statement-sheet">
      <div class="statement-title">石狮市众裕布料商行（${isCust ? "应收款对账单" : "应付款对账单"}）</div>
      <div class="statement-meta">
        <span>往来单位：<strong>${esc(partnerName)}</strong></span>
        <span>账期：${app.year || "全部"}${app.month ? "-" + app.month : ""} · 打印日：${todayStr()}</span>
      </div>
      <table class="data-table">
        <thead>
          <tr><th>日期</th><th>单号 / 缸号</th><th>品名 / 摘要</th><th class="num">支数</th><th class="num">数量</th><th class="num">单价</th><th class="num">${isCust ? "销售/调账" : "货款/加工费"}</th><th class="num">${isCust ? "收款" : "付款"}</th><th class="num">累计结欠</th><th>备注</th><th class="no-print">操作</th></tr>
        </thead>
        <tbody>
          <tr style="background:#f8fafc"><td colspan="8"><strong>上期结转（期初余额）</strong></td><td class="num"><strong>${fmtMoney(st.opening_balance)}</strong></td><td></td><td class="no-print"></td></tr>
          ${st.entries.map((e) => {
            const delBtn = app.user.role === "老板" && e.id && (e.kind === "收款" || e.kind === "付款" || e.kind === "调账")
              ? `<button class="btn btn-xs btn-danger" onclick="deleteStatementEntry('${e.kind === "调账" ? "adjustments" : "payments"}',${e.id},'${esc(partnerName)}','${partnerType}')">删</button>`
              : "";
            return `
            <tr>
              <td style="white-space:nowrap">${esc(e.date)}</td>
              <td><code>${esc(e.bill_no)}</code></td>
              <td>${esc(e.fabric_name)}${e.color ? ` (${esc(e.color)})` : ""}</td>
              <td class="num">${e.rolls ? fmtNum(e.rolls) : "-"}</td>
              <td class="num">${e.quantity ? fmtNum(e.quantity) + esc(e.unit) : "-"}</td>
              <td class="num">${e.unit_price ? fmtNum(e.unit_price) : "-"}</td>
              <td class="num">${e.debit ? fmtMoney(e.debit) : "-"}</td>
              <td class="num text-emerald">${e.credit ? fmtMoney(e.credit) : "-"}</td>
              <td class="num"><strong>${fmtMoney(e.balance)}</strong></td>
              <td class="muted">${esc(e.notes)}</td>
              <td class="no-print">${delBtn}</td>
            </tr>`;
          }).join("")}
          <tr style="background:var(--ice)">
            <td colspan="6"><strong>本期合计</strong></td>
            <td class="num"><strong>${fmtMoney(st.total_debit)}</strong></td>
            <td class="num text-emerald"><strong>${fmtMoney(st.total_credit)}</strong></td>
            <td class="num text-orange"><strong>${fmtMoney(st.ending_balance)}</strong></td>
            <td></td>
            <td class="no-print"></td>
          </tr>
        </tbody>
      </table>
    </div>
  `, "modal-xl");
};

window.deleteStatementEntry = async function (type, id, partnerName, partnerType) {
  if (!(await appleConfirm("确定删除这条对账记录吗？", "删除记录", "删除"))) return;
  try {
    await api(`/api/${type}/${id}`, { method: "DELETE" });
    toast("已删除记录");
    await openStatementModal(partnerName, partnerType);
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};

// ==================== 9. SALE MODAL (先填客户订单 → 下方实时展示可调用库存现货并一键配发) ====================
function _normalizeGreyStockItem(g) {
  const m = Number(g.meters || 0);
  const rem = Number(g.remaining_meters != null ? g.remaining_meters : Math.max(0, m - Number(g.used_meters || 0)));
  const uc = m > 0 ? Math.round((Number(g.amount || 0) / m) * 10000) / 10000 : Number(g.unit_price || 0);
  return {
    id: g.id,
    key: `gp:${g.id}`,
    is_grey: true,
    grey_purchase_id: g.id,
    dye_lot_id: null,
    lot_no: g.bill_no,
    fabric_name: g.fabric_name,
    color: "白坯",
    supplier_name: g.supplier_name || "",
    in_date: g.date || "",
    warehouse_name: g.warehouse_name || "主库",
    warehouse_type: "白坯仓",
    stock_meters: Math.round(rem * 100) / 100,
    unit_cost: uc,
    roll_details: "",
  };
}

function _normalizeLotStockItem(l) {
  return {
    ...l,
    key: `lot:${l.id}`,
    is_grey: false,
    grey_purchase_id: null,
    dye_lot_id: l.id,
  };
}

window.openSaleModal = async function () {
  const [lotRes, greyRes] = await Promise.all([api("/api/dye-lots?status=在售"), api("/api/grey-inventory")]);
  const lots = (lotRes.lots || []).filter((l) => l.stock_meters > 0.01).map(_normalizeLotStockItem);
  const greyItems = (greyRes.items || []).filter((g) => Number(g.remaining_meters || 0) > 0.01).map(_normalizeGreyStockItem);
  app._saleLots = lots;
  app._saleGreyItems = greyItems;
  app._saleAllocState = {};

  openModal(`
    <div class="modal-head">
      <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
        <h3>新建销售单</h3>
        <div class="seg-tabs">
          <button type="button" class="seg-tab active" id="saleKindFinished" onclick="setSaleKind('成品')">色布 / 成品</button>
          <button type="button" class="seg-tab" id="saleKindGrey" onclick="setSaleKind('白坯')">白坯直售</button>
        </div>
        <div class="seg-tabs">
          <button type="button" class="seg-tab active" id="saleUnitM" onclick="setSaleUnit('米')">按米计价</button>
          <button type="button" class="seg-tab" id="saleUnitY" onclick="setSaleUnit('码')">按码计价</button>
        </div>
      </div>
      <button class="link-btn" onclick="closeModal()">✕</button>
    </div>
    <form class="modal-body" id="saleOrderForm" onsubmit="submitSaleOrder(event)">
      <input type="hidden" name="unit" value="米" />
      <input type="hidden" name="sale_kind" value="成品" />
      <div class="form-grid-4">
        <div class="form-row">
          <label>客户 *</label>
          ${renderComboInput({ name: "customer_name", placeholder: "选择或输入客户", required: true, options: getPartnerNames("customer"), onchange: "onSaleCustomerChange(this.value)", addAction: "openAddPartnerModal('customer','公司')", addLabel: "＋ 新增客户" })}
        </div>
        <div class="form-row">
          <label>业务员 *</label>
          ${renderComboInput({ name: "salesperson_name", placeholder: "关联提成", required: true, options: (app.meta.salespersons || []).map((s) => s.name), addAction: "openAddSalespersonModal()", addLabel: "＋ 新增业务员" })}
        </div>
        <div class="form-row"><label>日期</label><input type="date" name="date" value="${todayStr()}" required /></div>
        <div class="form-row"><label>运费（元）</label><input type="number" step="0.01" name="freight_fee" value="0" oninput="recalcSalePreview()" /></div>
      </div>

      <div style="display:flex;justify-content:space-between;align-items:center;margin:6px 0 8px">
        <strong style="font-size:13.5px;color:var(--text)" id="saleStep1Title">1. 客户下单明细（选品名、录每支细码自动算匹数和总数量）</strong>
        <button type="button" class="btn btn-xs btn-outline" onclick="addSaleRow()">＋ 加一行品名</button>
      </div>
      <div class="table-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width:168px">品名 *</th>
              <th style="width:78px">颜色/类型</th>
              <th style="min-width:230px">每支明细码数（空格/顿号/回车隔开，自动算匹数总数）</th>
              <th style="width:56px">匹数</th>
              <th style="width:86px">总数量 *</th>
              <th style="width:76px">单价 *</th>
              <th class="num" style="width:84px">金额</th>
              <th style="width:92px">行备注/缸号</th>
              <th style="width:32px"></th>
            </tr>
          </thead>
          <tbody id="saleRowsBody"></tbody>
        </table>
      </div>

      <div style="margin-top:16px;padding:14px 16px;background:#fafafa;border:0.5px solid var(--border);border-radius:12px">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:8px">
          <div>
            <strong style="font-size:13.5px;color:var(--text)" id="saleStep2Title">2. 可调用的库存现货（按上方品名与色泽自动匹配）</strong>
            <div class="muted" style="font-size:12px;margin-top:2px" id="saleCallableSummary">请先在上方选择品名和订购数量，系统将自动列出各仓库可调用现货</div>
          </div>
          <div style="display:flex;gap:6px;flex-shrink:0">
            <button type="button" class="btn btn-xs btn-navy" onclick="autoSelectAllSaleStock()">一键调用全部现货</button>
            <button type="button" class="btn btn-xs btn-outline" onclick="clearAllSaleStock()">暂不调现货</button>
          </div>
        </div>
        <div id="saleCallableStockPanel"></div>
      </div>

      <div class="form-row" style="margin-top:12px"><label>备注（交期要求 / 物流单号 / 特殊工艺）</label><input type="text" name="notes" placeholder="选填" /></div>
      <div class="modal-foot">
        <div id="saleLiveSummary" style="font-size:12.5px"></div>
        <div>
          <button type="button" class="btn btn-outline" onclick="closeModal()">取消</button>
          <button type="button" class="btn btn-outline" onclick="previewDraftSaleOrder()">打印预览</button>
          <button type="submit" class="btn btn-outline" onclick="document.getElementById('saleOrderForm').dataset.printAfter='0'">仅保存</button>
          <button type="submit" class="btn btn-navy" onclick="document.getElementById('saleOrderForm').dataset.printAfter='1'">保存并打印</button>
        </div>
      </div>
    </form>
  `, "modal-xl");
  addSaleRow();
};

window.setSaleKind = function (kind) {
  const f = document.getElementById("saleOrderForm");
  if (!f) return;
  f.sale_kind.value = kind;
  document.getElementById("saleKindFinished")?.classList.toggle("active", kind === "成品");
  document.getElementById("saleKindGrey")?.classList.toggle("active", kind === "白坯");
  const t2 = document.getElementById("saleStep2Title");
  if (t2) {
    t2.textContent = kind === "白坯"
      ? "2. 可调用的白坯库存现货（按入库先后排序，勾选出库自动扣减白坯库存，打印按同品名合并一行）"
      : "2. 可调用的库存现货（按上方品名与色泽自动匹配）";
  }
  f.querySelectorAll("#saleRowsBody tr").forEach((tr) => {
    const colEl = tr.querySelector(".sr-color");
    if (!colEl) return;
    if (kind === "白坯") {
      if (!colEl.value.trim()) colEl.value = "白坯";
    } else if (["白坯", "白胚"].includes(colEl.value.trim())) {
      colEl.value = "";
    }
  });
  recalcSalePreview();
};

window.setSaleUnit = function (u) {
  const f = document.getElementById("saleOrderForm");
  if (!f) return;
  f.unit.value = u;
  document.getElementById("saleUnitM").classList.toggle("active", u === "米");
  document.getElementById("saleUnitY").classList.toggle("active", u === "码");
  recalcSalePreview();
};
window.onSaleCustomerChange = function (name) {
  const p = app.meta.partners.find((x) => x.name === name && x.category === "customer");
  if (p && p.default_salesperson) {
    document.getElementById("saleOrderForm").salesperson_name.value = p.default_salesperson;
    recalcSalePreview();
  }
};
window.addSaleRow = function () {
  const f = document.getElementById("saleOrderForm");
  const isGrey = f && f.sale_kind && f.sale_kind.value === "白坯";
  const tbody = document.getElementById("saleRowsBody");
  const fabricOpts = getFabricOptions([...(app._saleLots || []), ...(app._saleGreyItems || [])]);
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td>${renderComboInput({ className: "sr-fabric", placeholder: "选择或输入品名", required: true, options: fabricOpts, width: "160px", oninput: "recalcSalePreview()", onchange: "recalcSalePreview()" })}</td>
    <td><input class="sr-color" style="width:72px" value="${isGrey ? "白坯" : ""}" placeholder="${isGrey ? "白坯" : "颜色/白坯"}" oninput="recalcSalePreview()" /></td>
    <td>
      <textarea class="roll-details-area sr-details" rows="2" placeholder="选填每支码数，如：131 133 128 122 131..." oninput="onSaleRowDetailsInput(this)"></textarea>
      <div class="sr-details-hint muted" style="font-size:11px;margin-top:2px">先接单可留空直接填总数量</div>
    </td>
    <td><input class="sr-rolls" type="number" step="1" style="width:52px" value="0" /></td>
    <td><input class="sr-qty" type="number" step="0.01" style="width:82px" required placeholder="数量" oninput="recalcSalePreview()" /></td>
    <td><input class="sr-price" type="number" step="0.01" style="width:72px" required placeholder="元" oninput="recalcSalePreview()" /></td>
    <td class="num sr-amt"><strong>0.00</strong></td>
    <td><input class="sr-remark" style="width:88px" placeholder="${isGrey ? "如 白坯直售" : "如 缸号4032"}" /></td>
    <td><button type="button" class="link-btn" onclick="this.closest('tr').remove();recalcSalePreview()">✕</button></td>
  `;
  tbody.appendChild(tr);
  recalcSalePreview();
};

window.onSaleRowDetailsInput = function (textarea) {
  const tr = textarea.closest("tr");
  const nums = parseRollNumbers(textarea.value);
  const hint = tr.querySelector(".sr-details-hint");
  if (nums.length) {
    const sum = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
    tr.querySelector(".sr-rolls").value = nums.length;
    tr.querySelector(".sr-qty").value = sum;
    if (hint) hint.innerHTML = `<span class="text-navy">已录 <strong>${nums.length} 匹</strong> · 自动合计 <strong>${fmtNum(sum)}</strong></span>`;
  } else {
    if (hint) hint.textContent = "先接单可留空直接填总数量";
  }
  recalcSalePreview();
};

function _getSaleOrderRows() {
  const f = document.getElementById("saleOrderForm");
  if (!f) return [];
  const rows = [];
  f.querySelectorAll("#saleRowsBody tr").forEach((tr, idx) => {
    const fab = (tr.querySelector(".sr-fabric")?.value || "").trim();
    const col = (tr.querySelector(".sr-color")?.value || "").trim();
    const details = (tr.querySelector(".sr-details")?.value || "").trim();
    const rolls = Number(tr.querySelector(".sr-rolls")?.value || 0);
    const qty = Number(tr.querySelector(".sr-qty")?.value || 0);
    const price = Number(tr.querySelector(".sr-price")?.value || 0);
    const remark = (tr.querySelector(".sr-remark")?.value || "").trim();
    rows.push({ idx, tr, fab, col, details, rolls, qty, price, remark });
  });
  return rows;
}

function _getMatchedSaleStockEntries() {
  const f = document.getElementById("saleOrderForm");
  const unit = (f && f.unit.value) || "米";
  const saleKind = (f && f.sale_kind && f.sale_kind.value) || "成品";
  const rows = _getSaleOrderRows().filter((r) => r.fab);
  const lots = app._saleLots || [];
  const greys = app._saleGreyItems || [];
  const seenKey = new Set();
  const matched = [];
  rows.forEach((r) => {
    const fabKey = r.fab.toLowerCase();
    const colKey = r.col.toLowerCase();
    const wantGrey = saleKind === "白坯" || colKey === "白坯" || colKey === "白胚";
    const pool = wantGrey ? greys : lots;
    pool.forEach((l) => {
      if (seenKey.has(l.key)) return;
      const fabOk = (l.fabric_name || "").trim().toLowerCase() === fabKey;
      const colOk = wantGrey ? true : (!colKey || (l.color || "").trim().toLowerCase() === colKey);
      if (fabOk && colOk) {
        seenKey.add(l.key);
        const maxInUnit = unit === "码" ? Math.floor((l.stock_meters / YARD_TO_METER) * 100) / 100 : l.stock_meters;
        matched.push({ lot: l, key: l.key, rowIdx: r.idx, orderRow: r, maxInUnit });
      }
    });
  });
  return matched;
}

window.toggleSaleAllocCheck = function (stockKey, checked) {
  const entry = _getMatchedSaleStockEntries().find((e) => e.key === stockKey);
  const lotDet = (entry && entry.lot.roll_details || "").trim();
  const lotNums = parseRollNumbers(lotDet);
  const st = app._saleAllocState[stockKey] || { checked: false, qty: 0, rolls: lotNums.length, details: lotDet };
  st.checked = checked;
  if (checked && !st.details && lotDet) {
    st.details = lotDet;
    st.rolls = lotNums.length;
  }
  if (checked && !(st.qty > 0)) {
    if (entry) {
      const otherUsed = Object.entries(app._saleAllocState)
        .filter(([k, s]) => k !== stockKey && s.checked && s.rowIdx === entry.rowIdx)
        .reduce((sum, [, s]) => sum + Number(s.qty || 0), 0);
      const remNeed = Math.max(0, Math.round((entry.orderRow.qty - otherUsed) * 100) / 100);
      const detSum = lotNums.length ? Math.round(lotNums.reduce((a, b) => a + Number(b), 0) * 100) / 100 : 0;
      if (detSum > 0 && detSum <= entry.maxInUnit + 0.01 && (remNeed <= 0 || detSum <= remNeed + 0.01)) {
        st.qty = detSum;
      } else {
        st.qty = remNeed > 0 ? Math.min(remNeed, entry.maxInUnit) : entry.maxInUnit;
      }
      st.rowIdx = entry.rowIdx;
    }
  }
  app._saleAllocState[stockKey] = st;
  recalcSalePreview();
};

window.onSaleAllocQtyInput = function (stockKey, val) {
  const st = app._saleAllocState[stockKey] || { checked: true, qty: 0, rolls: 0, details: "" };
  st.qty = Number(val || 0);
  if (st.qty > 0) st.checked = true;
  app._saleAllocState[stockKey] = st;
  _updateSaleBottomSummary();
};

window.onSaleAllocDetailsInput = function (stockKey, textarea) {
  const st = app._saleAllocState[stockKey] || { checked: true, qty: 0, rolls: 0, details: "" };
  st.details = textarea.value;
  const nums = parseRollNumbers(textarea.value);
  const tr = textarea.closest("tr");
  const hint = tr?.querySelector(".sa-details-hint");
  if (nums.length) {
    st.rolls = nums.length;
    st.qty = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
    st.checked = true;
    const qtyEl = tr?.querySelector(".sa-qty");
    if (qtyEl) qtyEl.value = st.qty;
    if (hint) hint.innerHTML = `<span class="text-navy"><strong>${nums.length} 匹</strong> · 合计 ${fmtNum(st.qty)}</span>`;
  } else {
    if (hint) hint.textContent = "每支码数(空格/顿号隔开)";
  }
  app._saleAllocState[stockKey] = st;
  _updateSaleBottomSummary();
};

window.autoSelectAllSaleStock = function () {
  const matched = _getMatchedSaleStockEntries();
  if (!matched.length) return toast("当前没有匹配该品名的在售库存现货");
  const usedByRow = {};
  matched.forEach((e) => {
    const need = Number(e.orderRow.qty || 0);
    const already = usedByRow[e.rowIdx] || 0;
    const rem = Math.max(0, Math.round((need - already) * 100) / 100);
    if (rem > 0.01) {
      const lotDet = (e.lot.roll_details || "").trim();
      const lotNums = parseRollNumbers(lotDet);
      const take = Math.min(rem, e.maxInUnit);
      const prev = app._saleAllocState[e.key] || { rolls: lotNums.length, details: lotDet };
      if (!prev.details && lotDet) {
        prev.details = lotDet;
        prev.rolls = lotNums.length;
      }
      app._saleAllocState[e.key] = { ...prev, checked: true, qty: take, rowIdx: e.rowIdx };
      usedByRow[e.rowIdx] = Math.round((already + take) * 100) / 100;
    } else {
      const lotDet = (e.lot.roll_details || "").trim();
      const lotNums = parseRollNumbers(lotDet);
      const prev = app._saleAllocState[e.key] || { rolls: lotNums.length, details: lotDet };
      app._saleAllocState[e.key] = { ...prev, checked: false, qty: 0, rowIdx: e.rowIdx };
    }
  });
  recalcSalePreview();
};

window.clearAllSaleStock = function () {
  Object.keys(app._saleAllocState).forEach((k) => {
    app._saleAllocState[k].checked = false;
  });
  recalcSalePreview();
};

function _updateSaleBottomSummary() {
  const f = document.getElementById("saleOrderForm");
  if (!f) return;
  const unit = f.unit.value || "米";
  const rows = _getSaleOrderRows();
  let orderQty = 0, orderAmt = 0;
  rows.forEach((r) => {
    const amt = r.qty * r.price;
    r.tr.querySelector(".sr-amt").innerHTML = `<strong>${fmtMoney(amt)}</strong>`;
    orderQty += r.qty;
    orderAmt += amt;
  });

  const matched = _getMatchedSaleStockEntries();
  const totalAvail = Math.round(matched.reduce((s, e) => s + e.maxInUnit, 0) * 100) / 100;
  let allocQty = 0, allocAmt = 0, allocCost = 0;
  matched.forEach((e) => {
    const st = app._saleAllocState[e.key];
    if (st && st.checked && Number(st.qty || 0) > 0) {
      const q = Number(st.qty);
      const m = unit === "码" ? q * YARD_TO_METER : q;
      allocQty += q;
      allocAmt += q * Number(e.orderRow.price || 0);
      allocCost += m * Number(e.lot.unit_cost || 0);
    }
  });
  allocQty = Math.round(allocQty * 100) / 100;
  const remPending = Math.max(0, Math.round((orderQty - allocQty) * 100) / 100);

  const sumEl = document.getElementById("saleCallableSummary");
  if (sumEl) {
    if (!rows.some((r) => r.fab)) {
      sumEl.textContent = "请先在上方选择品名和订购数量，系统将自动列出各仓库可调用现货";
    } else if (!matched.length) {
      sumEl.innerHTML = `<span class="text-orange">当前各仓库暂无匹配的现货库存</span> · 全部 <strong>${fmtNum(orderQty)}${esc(unit)}</strong> 保存为「待备货订单」（不计应收），后续补货后再配货发货`;
    } else {
      sumEl.innerHTML = `匹配到 <strong>${matched.length} 笔现货（共 ${fmtNum(totalAvail)}${esc(unit)}）</strong> · 本次已选调用 <strong class="text-navy">${fmtNum(allocQty)}${esc(unit)}</strong> · 剩余缺口 <strong class="${remPending > 0.01 ? "text-orange" : "text-emerald"}">${fmtNum(remPending)}${esc(unit)}</strong>`;
    }
  }

  const liveEl = document.getElementById("saleLiveSummary");
  if (liveEl) {
    if (allocQty > 0.01) {
      const freight = Number(f.freight_fee.value || 0);
      const profit = allocAmt - allocCost - freight;
      liveEl.innerHTML = remPending > 0.5
        ? `本次先发现货 <strong>${fmtNum(allocQty)}${esc(unit)}</strong>（¥${fmtMoney(allocAmt)} · 毛利 <strong class="${profit >= 0 ? "text-emerald" : "text-rose"}">¥${fmtMoney(profit)}</strong>），余 <strong class="text-orange">${fmtNum(remPending)}${esc(unit)}</strong> 自动留待备货`
        : `本次全部现货出库 <strong>${fmtNum(allocQty)}${esc(unit)}</strong>（¥${fmtMoney(allocAmt)} · 成本 ¥${fmtMoney(allocCost)} · 毛利 <strong class="${profit >= 0 ? "text-emerald" : "text-rose"}">¥${fmtMoney(profit)}</strong>）`;
    } else {
      liveEl.innerHTML = `待备货订单预计 <strong>¥${fmtMoney(orderAmt)}</strong>（暂不扣库存、不计应收，货好后再配货发货）`;
    }
  }
}

window.recalcSalePreview = function () {
  const f = document.getElementById("saleOrderForm");
  if (!f) return;
  const unit = f.unit.value || "米";
  const matched = _getMatchedSaleStockEntries();
  const panel = document.getElementById("saleCallableStockPanel");
  if (panel) {
    if (!matched.length) {
      panel.innerHTML = `<div class="muted" style="font-size:12.5px;padding:8px 2px">暂无可调用的同品名现货库存</div>`;
    } else {
      panel.innerHTML = `
        <div class="table-wrap" style="background:#fff;border:0.5px solid var(--border);border-radius:10px">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:40px">调用</th>
                <th>所在仓库</th>
                <th>缸号 / 白坯批次</th>
                <th>品名 / 色泽</th>
                <th class="num">可调最大库存</th>
                <th class="num">单位成本</th>
                <th style="min-width:210px">每支明细码数（选填）</th>
                <th style="width:106px">本次调用(${esc(unit)})</th>
              </tr>
            </thead>
            <tbody>
              ${matched.map((e) => {
                const l = e.lot;
                const lotDet = (l.roll_details || "").trim();
                const lotNums = parseRollNumbers(lotDet);
                const st = app._saleAllocState[e.key] || { checked: false, qty: e.maxInUnit, rolls: lotNums.length, details: lotDet, rowIdx: e.rowIdx };
                st.rowIdx = e.rowIdx;
                app._saleAllocState[e.key] = st;
                const over = st.checked && Number(st.qty || 0) > e.maxInUnit + 0.01;
                const allocNums = parseRollNumbers(st.details);
                return `
                  <tr>
                    <td><input type="checkbox" ${st.checked ? "checked" : ""} onchange="toggleSaleAllocCheck('${esc(e.key)}', this.checked)" /></td>
                    <td><span class="tag ${l.is_grey ? "tag-warn" : l.warehouse_type === "后整仓" ? "tag-warn" : l.warehouse_type === "染厂仓" ? "tag-navy" : "tag-ok"}">${l.is_grey ? `白坯 · ${esc(l.warehouse_name)}` : esc(l.warehouse_name)}</span></td>
                    <td>${l.is_grey ? `<strong>${esc(l.supplier_name || "白坯")}</strong><div class="muted" style="font-size:11px"><code>${esc(l.lot_no)}</code>${l.in_date ? ` · ${esc(l.in_date)}` : ""}</div>` : `<code>${esc(l.lot_no)}</code>`}</td>
                    <td><strong>${esc(l.fabric_name)}</strong> ${l.color ? `<span class="tag ${l.is_grey ? "tag-warn" : "tag-gray"}">${esc(l.color)}</span>` : ""}</td>
                    <td class="num text-navy"><strong>${fmtNum(e.maxInUnit)} ${esc(unit)}</strong>${unit === "码" ? `<div class="muted">${fmtNum(l.stock_meters)}米</div>` : ""}</td>
                    <td class="num muted">¥${Number(l.unit_cost || 0).toFixed(2)}/米</td>
                    <td>
                      <textarea class="roll-details-area" rows="2" placeholder="如：131 133 128 122..." oninput="onSaleAllocDetailsInput('${esc(e.key)}', this)">${esc(st.details || "")}</textarea>
                      <div class="sa-details-hint muted" style="font-size:11px;margin-top:2px">${allocNums.length ? `<span class="text-navy"><strong>${allocNums.length} 匹</strong> · 合计 ${fmtNum(st.qty)}</span>` : "每支码数(空格/顿号隔开)"}</div>
                    </td>
                    <td>
                      <input type="number" step="0.01" class="input-xs sa-qty" style="width:94px" value="${st.checked ? st.qty : ""}" placeholder="最多${fmtNum(e.maxInUnit)}" oninput="onSaleAllocQtyInput('${esc(e.key)}', this.value)" />
                      ${over ? `<div class="text-rose" style="font-size:11px">超库存</div>` : ""}
                    </td>
                  </tr>`;
              }).join("")}
            </tbody>
          </table>
        </div>
      `;
    }
  }
  _updateSaleBottomSummary();
};

window.previewDraftSaleOrder = function () {
  const f = document.getElementById("saleOrderForm");
  if (!f) return;
  const unit = f.unit.value || "米";
  const matched = _getMatchedSaleStockEntries();
  const checkedAlloc = matched.filter((e) => {
    const st = app._saleAllocState[e.key];
    return st && st.checked && Number(st.qty || 0) > 0;
  });
  let items = [];
  let totalAmt = 0;
  if (checkedAlloc.length) {
    checkedAlloc.forEach((e) => {
      const st = app._saleAllocState[e.key];
      const qty = Number(st.qty || 0);
      const price = Number(e.orderRow.price || 0);
      const amt = Math.round(qty * price * 100) / 100;
      totalAmt += amt;
      const details = (st.details || "").trim() || (checkedAlloc.filter((x) => x.rowIdx === e.rowIdx).length === 1 ? e.orderRow.details : "");
      const rolls = Number(st.rolls || 0) || parseRollNumbers(details).length || e.orderRow.rolls || 0;
      items.push({
        grey_purchase_id: e.lot.is_grey ? e.lot.id : null,
        fabric_name: e.lot.fabric_name,
        color: e.lot.color || e.orderRow.col,
        roll_details: details,
        rolls,
        unit,
        quantity: qty,
        unit_price: price,
        amount: amt,
        lot_no: e.lot.lot_no,
        process_desc: e.orderRow.remark || "",
      });
    });
  } else {
    _getSaleOrderRows().forEach((r) => {
      const amt = Math.round(r.qty * r.price * 100) / 100;
      totalAmt += amt;
      items.push({
        fabric_name: r.fab || "（未填品名）",
        color: r.col,
        roll_details: r.details,
        rolls: r.rolls || parseRollNumbers(r.details).length,
        unit,
        quantity: r.qty,
        unit_price: r.price,
        amount: amt,
        lot_no: "",
        process_desc: r.remark || "",
      });
    });
  }
  openSalePrintPreview({
    bill_no: "预览草稿",
    date: f.date.value || todayStr(),
    customer_name: f.customer_name.value.trim() || "（未填客户）",
    salesperson_name: f.salesperson_name.value.trim(),
    unit,
    total_amount: Math.round(totalAmt * 100) / 100,
    notes: f.notes.value.trim(),
    items,
  }, 0, Math.round(totalAmt * 100) / 100, true);
};

window.submitSaleOrder = async function (e) {
  e.preventDefault();
  const f = e.target;
  const unit = f.unit.value || "米";
  const rows = _getSaleOrderRows();
  const items = rows.map((r) => ({
    dye_lot_id: null,
    grey_purchase_id: null,
    fabric_name: r.fab,
    color: r.col,
    process_desc: r.remark || "",
    roll_details: r.details || "",
    rolls: r.rolls || parseRollNumbers(r.details).length,
    quantity: r.qty,
    unit_price: r.price,
  }));

  const matched = _getMatchedSaleStockEntries();
  const checkedAlloc = matched.filter((e) => {
    const st = app._saleAllocState[e.key];
    return st && st.checked && Number(st.qty || 0) > 0;
  });
  for (const e of checkedAlloc) {
    const st = app._saleAllocState[e.key];
    if (Number(st.qty) > e.maxInUnit + 0.01) {
      return toast(`${e.lot.warehouse_name} (${e.lot.lot_no}) 调用数量超出可调余布（最多 ${fmtNum(e.maxInUnit)}${unit}）`);
    }
  }

  try {
    // 1. Always create the customer order first as 待发货
    const res = await api("/api/sales", {
      method: "POST",
      body: JSON.stringify({
        customer_name: f.customer_name.value.trim(),
        salesperson_name: f.salesperson_name.value.trim(),
        date: f.date.value,
        unit,
        freight_fee: Number(f.freight_fee.value || 0),
        is_pending: true,
        notes: f.notes.value.trim(),
        items,
      }),
    });

    const wantPrint = f.dataset.printAfter === "1";
    let printOrderId = res.id;

    // 2. If user checked ready-stock lots or grey batches in section 2, immediately ship them!
    if (checkedAlloc.length) {
      const itemIds = res.item_ids || [];
      const shipItems = checkedAlloc.map((e) => {
        const st = app._saleAllocState[e.key];
        const inheritedDetails = (st.details || "").trim() || (checkedAlloc.filter((x) => x.rowIdx === e.rowIdx).length === 1 ? e.orderRow.details : "");
        const inheritedRolls = Number(st.rolls || 0) || parseRollNumbers(inheritedDetails).length || e.orderRow.rolls || 0;
        return {
          source_item_id: itemIds[e.rowIdx] || null,
          dye_lot_id: e.lot.is_grey ? null : e.lot.id,
          grey_purchase_id: e.lot.is_grey ? e.lot.id : null,
          fabric_name: e.lot.fabric_name,
          color: e.lot.color || e.orderRow.col,
          process_desc: e.orderRow.remark || "",
          roll_details: inheritedDetails,
          rolls: inheritedRolls,
          quantity: Number(st.qty),
          unit_price: Number(e.orderRow.price || 0),
        };
      });
      const shipRes = await api(`/api/sales/${res.id}/ship`, {
        method: "POST",
        body: JSON.stringify({
          ship_date: f.date.value,
          freight_fee: Number(f.freight_fee.value || 0),
          notes: f.notes.value.trim(),
          is_final: false,
          items: shipItems,
        }),
      });
      printOrderId = shipRes.shipped_order_id || res.id;
      closeModal();
      await loadMeta();
      toast(shipRes.partial
        ? `已调用现货出库（${shipRes.shipped_bill_no}），尚缺 ${fmtNum(shipRes.remaining_qty)}${unit} 已自动留待备货`
        : `销售单 ${shipRes.shipped_bill_no} 已全部配现货出库入账`);
    } else {
      closeModal();
      await loadMeta();
      toast(`待备货订单 ${res.bill_no} 已登记（暂不计应收，后续可点配缸发货）`);
    }

    await renderCurrentRoute();
    if (wantPrint && printOrderId) {
      openSalePrintPreviewById(printOrderId);
    }
  } catch (err) { toast(err.message); }
};

// ==================== 9B. 配缸 / 白坯分批发货弹窗 (BATCH ALLOCATE & SHIP) ====================
window.openShipSaleModal = async function (orderId) {
  try {
    const [salesRes, lotRes, greyRes] = await Promise.all([
      api("/api/sales"),
      api("/api/dye-lots?status=在售"),
      api("/api/grey-inventory"),
    ]);
    const order = (salesRes.orders || []).find((o) => o.id === orderId);
    if (!order) return toast("未找到该待发货订单");
    const lots = (lotRes.lots || []).filter((l) => l.stock_meters > 0.01).map(_normalizeLotStockItem);
    const greys = (greyRes.items || []).filter((g) => Number(g.remaining_meters || 0) > 0.01).map(_normalizeGreyStockItem);
    app._shipOrder = order;
    app._shipLots = [...lots, ...greys];

    const orderAvailM = Number(order.avail_ready_m || 0);
    const orderShortM = Number(order.shortage_m || 0);
    openModal(`
      <div class="modal-head">
        <div>
          <h3>配缸分批发货 · ${esc(order.bill_no)}</h3>
          <div class="muted" style="font-size:12px;margin-top:3px">
            客户：<strong>${esc(order.customer_name)}</strong> · 业务员：${esc(order.salesperson_name || "-")} · 原单尚欠待发 <strong>${fmtNum(order.total_qty)} ${esc(order.unit)}</strong>
            · <span class="${orderAvailM > 0.01 ? "text-navy" : "text-orange"}"><strong>当前可发现货 ${fmtNum(orderAvailM)} 米</strong></span>${orderShortM > 0.01 ? `（尚缺 ${fmtNum(orderShortM)} 米待备货）` : "（现货充足）"}
          </div>
        </div>
        <button class="link-btn" onclick="closeModal()">✕</button>
      </div>
      <form class="modal-body" id="shipSaleForm" onsubmit="submitShipSale(event, ${order.id})">
        <div class="form-grid-3">
          <div class="form-row"><label>本次发货日期 *</label><input type="date" name="ship_date" value="${todayStr()}" required /></div>
          <div class="form-row"><label>本批运费（元）</label><input type="number" step="0.01" name="freight_fee" value="${order.freight_fee || 0}" oninput="recalcShipPreview()" /></div>
          <div class="form-row"><label>本批备注（物流/车牌）</label><input type="text" name="notes" value="${esc(order.notes || "")}" placeholder="选填" /></div>
        </div>
        <div style="display:flex;justify-content:space-between;align-items:center;margin:8px 0;gap:10px;flex-wrap:wrap">
          <label style="font-size:12.5px"><input type="checkbox" name="is_final" onchange="recalcShipPreview()" /> 本次即为尾批结单（若有少量尾差，不再保留待发余数）</label>
          <button type="button" class="btn btn-xs btn-outline" onclick="addShipRow()">＋ 拆一行配另一缸</button>
        </div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th style="width:230px">匹配现货库存（按品名色泽）</th><th>品名</th><th>色泽</th><th style="width:155px">实发细码(空格隔开)</th><th style="width:55px">支数</th><th style="width:92px">本次实发(${esc(order.unit)})</th><th style="width:74px">单价</th><th class="num">本批金额</th><th></th></tr></thead>
            <tbody id="shipRowsBody"></tbody>
          </table>
        </div>
        <div id="shipSplitNotice" style="margin-top:10px;font-size:12.5px;color:var(--navy)"></div>
        <div class="modal-foot">
          <div id="shipLiveSummary" style="font-size:12.5px"></div>
          <div>
            <button type="button" class="btn btn-outline" onclick="closeModal()">取消</button>
            <button type="button" class="btn btn-outline" onclick="previewDraftShipSlip()">打印预览</button>
            <button type="submit" class="btn btn-outline" onclick="document.getElementById('shipSaleForm').dataset.printAfter='0'">确认发货</button>
            <button type="submit" class="btn btn-navy" onclick="document.getElementById('shipSaleForm').dataset.printAfter='1'">确认发货并打印</button>
          </div>
        </div>
      </form>
    `, "modal-xl");

    (order.items || []).forEach((it) => addShipRow(it));
    recalcShipPreview();
  } catch (err) { toast(err.message); }
};

function buildShipLotOptionsHtml(lots, fab, col, selectedKey = null) {
  const fabKey = (fab || "").trim().toLowerCase();
  const colKey = (col || "").trim().toLowerCase();
  const wantGrey = colKey === "白坯" || colKey === "白胚";
  const fmtOpt = (l) => `<option value="${esc(l.key)}" ${selectedKey === l.key ? "selected" : ""}>${l.is_grey ? "[白坯] " : ""}${esc(l.fabric_name)}${!l.is_grey && l.color ? ` ${esc(l.color)}` : ""} · 余${fmtNum(l.stock_meters)}米 · ${esc(l.warehouse_name)} [${esc(l.lot_no)}]</option>`;

  const exactFinished = wantGrey
    ? []
    : (fabKey
        ? lots.filter((l) => !l.is_grey && (l.fabric_name || "").trim().toLowerCase() === fabKey && (!colKey || (l.color || "").trim().toLowerCase() === colKey))
        : lots.filter((l) => !l.is_grey));
  const exactGrey = (wantGrey || !colKey)
    ? (fabKey
        ? lots.filter((l) => l.is_grey && (l.fabric_name || "").trim().toLowerCase() === fabKey)
        : lots.filter((l) => l.is_grey))
    : [];
  const exact = wantGrey ? exactGrey : [...exactFinished, ...exactGrey];

  const emptyLabel = exact.length
    ? "-- 请选择匹配的现货库存 --"
    : `-- 当前无「${esc(fab || "该品名")}${col ? ` ${esc(col)}` : ""}」在售现货 --`;
  let html = `<option value="">${emptyLabel}</option>`;
  if (exactGrey.length && wantGrey) {
    html += `<optgroup label="匹配白坯库存 (${exactGrey.length})">${exactGrey.map(fmtOpt).join("")}</optgroup>`;
  } else {
    if (exactFinished.length) {
      html += `<optgroup label="匹配成品现货 (${exactFinished.length})">${exactFinished.map(fmtOpt).join("")}</optgroup>`;
    }
    if (exactGrey.length) {
      html += `<optgroup label="匹配白坯库存 (${exactGrey.length})">${exactGrey.map(fmtOpt).join("")}</optgroup>`;
    }
  }
  return { html, exact };
}

window.addShipRow = function (srcItem = null) {
  const tbody = document.getElementById("shipRowsBody");
  if (!tbody) return;
  const lots = app._shipLots || [];
  const order = app._shipOrder;
  // When clicking "+ 拆一行配另一缸", inherit fabric/color/price from original order's first item
  const baseItem = srcItem || (order && order.items && order.items[0]) || null;
  const fab = baseItem ? (baseItem.fabric_name || "") : "";
  const col = baseItem ? (baseItem.color || "") : "";
  const usedKeys = new Set(
    Array.from(tbody.querySelectorAll(".sh-lot"))
      .map((s) => s.value)
      .filter(Boolean)
  );

  // Strictly match by fabric_name + color (or grey fabric batches for 白坯!)
  const { exact } = buildShipLotOptionsHtml(lots, fab, col, null);
  const availExact = exact.filter((l) => !usedKeys.has(l.key));
  const srcKey = srcItem && srcItem.grey_purchase_id
    ? `gp:${srcItem.grey_purchase_id}`
    : (srcItem && srcItem.dye_lot_id ? `lot:${srcItem.dye_lot_id}` : null);
  let preKey = srcKey && exact.some((l) => l.key === srcKey) && !usedKeys.has(srcKey)
    ? srcKey
    : (availExact.length ? availExact[0].key : null);
  const { html: lotOpts } = buildShipLotOptionsHtml(lots, fab, col, preKey);
  const fabricOpts = getFabricOptions(lots);

  // Remaining unallocated order quantity across existing rows
  const allocatedSoFar = Array.from(tbody.querySelectorAll(".sh-qty")).reduce((s, inp) => s + Number(inp.value || 0), 0);
  const defaultQty = srcItem
    ? Number(srcItem.quantity || 0)
    : Math.max(0, Math.round((Number((order && order.total_qty) || 0) - allocatedSoFar) * 100) / 100);

  const tr = document.createElement("tr");
  tr.dataset.sourceId = baseItem && baseItem.id ? String(baseItem.id) : "";
  tr.dataset.unitCost = "0";
  tr.dataset.maxMeters = "";
  tr.innerHTML = `
    <td>
      <select class="sh-lot" style="width:100%" onchange="onShipLotPick(this, true)">${lotOpts}</select>
      <div class="sh-lot-avail muted" style="font-size:11.5px;margin-top:3px">${exact.length ? "" : "当前无该品名色泽现货"}</div>
    </td>
    <td>${renderComboInput({ className: "sh-fabric", value: fab, placeholder: "品名", required: true, options: fabricOpts, width: "145px", oninput: "refreshShipRowLots(this)", onchange: "refreshShipRowLots(this)" })}</td>
    <td><input class="sh-color" value="${esc(col)}" style="width:65px" oninput="refreshShipRowLots(this)" /></td>
    <td>
      <textarea class="roll-details-area sh-details" rows="2" placeholder="如：131 133 128 122..." oninput="onShipDetailsInput(this)">${esc(srcItem ? (srcItem.roll_details || "") : "")}</textarea>
      <div class="sh-details-hint muted" style="font-size:11px;margin-top:2px">${(() => {
        const initN = parseRollNumbers(srcItem ? (srcItem.roll_details || "") : "");
        if (!initN.length) return "每支码数(选缸号自动带入后整细码)";
        const s = Math.round(initN.reduce((a, b) => a + Number(b), 0) * 100) / 100;
        return `<span class="text-navy">已录 <strong>${initN.length} 支</strong> · 合计 <strong>${fmtNum(s)}</strong></span>`;
      })()}</div>
    </td>
    <td><input class="sh-rolls" type="number" step="0.1" value="${srcItem ? (srcItem.rolls || 0) : 0}" style="width:52px" /></td>
    <td>
      <input class="sh-qty" type="number" step="0.01" value="${defaultQty}" required style="width:86px" oninput="recalcShipPreview()" />
      <div class="sh-qty-warn text-rose" style="font-size:11px;margin-top:2px"></div>
    </td>
    <td><input class="sh-price" type="number" step="0.01" value="${baseItem ? (baseItem.unit_price || 0) : 0}" required style="width:70px" oninput="recalcShipPreview()" /></td>
    <td class="num sh-amt"><strong>0.00</strong></td>
    <td><button type="button" class="link-btn" onclick="this.closest('tr').remove();recalcShipPreview()">✕</button></td>
  `;
  tbody.appendChild(tr);
  if (preKey) onShipLotPick(tr.querySelector(".sh-lot"), true);
};

window.refreshShipRowLots = function (input) {
  const tr = input.closest("tr");
  const sel = tr.querySelector(".sh-lot");
  const fab = tr.querySelector(".sh-fabric").value.trim();
  const col = tr.querySelector(".sh-color").value.trim();
  const curVal = sel.value || null;
  const { html, exact } = buildShipLotOptionsHtml(app._shipLots || [], fab, col, curVal);
  sel.innerHTML = html;
  if (!curVal && exact.length) {
    sel.value = exact[0].key;
    onShipLotPick(sel, true);
  }
};

window.onShipLotPick = function (sel, autoCap = false) {
  const tr = sel.closest("tr");
  const lot = (app._shipLots || []).find((l) => l.key === sel.value);
  const availEl = tr.querySelector(".sh-lot-avail");
  const unit = (app._shipOrder && app._shipOrder.unit) || "米";
  const detEl = tr.querySelector(".sh-details");
  const hintEl = tr.querySelector(".sh-details-hint");
  const rollsEl = tr.querySelector(".sh-rolls");
  if (lot) {
    if (!tr.querySelector(".sh-fabric").value.trim()) tr.querySelector(".sh-fabric").value = lot.fabric_name;
    if (!tr.querySelector(".sh-color").value.trim()) tr.querySelector(".sh-color").value = lot.color || "";
    tr.dataset.unitCost = String(lot.unit_cost || 0);
    tr.dataset.maxMeters = String(lot.stock_meters || 0);
    const maxInUnit = unit === "码" ? Math.floor((lot.stock_meters / YARD_TO_METER) * 100) / 100 : lot.stock_meters;
    if (availEl) {
      availEl.innerHTML = lot.is_grey
        ? `<span class="text-orange"><strong>可发白坯 ${fmtNum(lot.stock_meters)}米</strong></span>${unit === "码" ? ` (≈${fmtNum(maxInUnit)}码)` : ""} · ${esc(lot.warehouse_name)} · 批次 ${esc(lot.lot_no)}`
        : `<span class="text-navy"><strong>可发现货 ${fmtNum(lot.stock_meters)}米</strong></span>${unit === "码" ? ` (≈${fmtNum(maxInUnit)}码)` : ""} · ${esc(lot.warehouse_name)} · 缸号 ${esc(lot.lot_no)}`;
    }
    let remNeed = maxInUnit;
    const qtyInput = tr.querySelector(".sh-qty");
    if (autoCap && qtyInput) {
      const tbody = tr.closest("tbody");
      const otherAllocated = tbody
        ? Array.from(tbody.querySelectorAll("tr"))
            .filter((r) => r !== tr)
            .reduce((s, r) => s + Number(r.querySelector(".sh-qty")?.value || 0), 0)
        : 0;
      const orderTotal = Number((app._shipOrder && app._shipOrder.total_qty) || 0);
      remNeed = orderTotal > 0 ? Math.max(0, Math.round((orderTotal - otherAllocated) * 100) / 100) : maxInUnit;
      qtyInput.value = remNeed > 0 ? Math.min(remNeed, maxInUnit) : maxInUnit;
    }
    const lotDet = (lot.roll_details || "").trim();
    if (detEl && (!detEl.value.trim() || detEl.dataset.autoFromLot)) {
      if (lotDet) {
        detEl.value = lotDet;
        detEl.dataset.autoFromLot = String(lot.id);
        const nums = parseRollNumbers(lotDet);
        if (nums.length) {
          const sum = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
          if (rollsEl) rollsEl.value = nums.length;
          if (autoCap && qtyInput && sum <= maxInUnit + 0.01 && (remNeed <= 0 || sum <= remNeed + 0.01)) {
            qtyInput.value = sum;
            if (hintEl) hintEl.innerHTML = `<span class="text-navy">已带入后整细码 <strong>${nums.length} 支</strong> · 合计 <strong>${fmtNum(sum)}</strong></span>`;
          } else if (hintEl) {
            hintEl.innerHTML = `<span class="text-navy">已带入整缸细码 <strong>${nums.length} 支</strong>(共${fmtNum(sum)})</span>${sum > remNeed + 0.01 ? " · 部分发货可删减细码" : ""}`;
          }
        }
      } else if (detEl.dataset.autoFromLot) {
        detEl.value = "";
        delete detEl.dataset.autoFromLot;
        if (rollsEl) rollsEl.value = 0;
        if (hintEl) hintEl.textContent = "每支码数(选缸号自动带入后整细码)";
      }
    }
  } else {
    tr.dataset.unitCost = "0";
    tr.dataset.maxMeters = "";
    if (availEl) availEl.textContent = "未选缸号（不扣缸货库存）";
    if (detEl && detEl.dataset.autoFromLot) {
      detEl.value = "";
      delete detEl.dataset.autoFromLot;
      if (rollsEl) rollsEl.value = 0;
      if (hintEl) hintEl.textContent = "每支码数(选缸号自动带入后整细码)";
    }
  }
  recalcShipPreview();
};

window.onShipDetailsInput = function (input) {
  delete input.dataset.autoFromLot;
  const tr = input.closest("tr");
  const nums = parseRollNumbers(input.value);
  const hint = tr.querySelector(".sh-details-hint");
  if (nums.length) {
    const sum = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
    tr.querySelector(".sh-rolls").value = nums.length;
    tr.querySelector(".sh-qty").value = sum;
    if (hint) hint.innerHTML = `<span class="text-navy">已录 <strong>${nums.length} 匹</strong> · 自动合计 <strong>${fmtNum(sum)}</strong></span>`;
    recalcShipPreview();
  } else if (hint) {
    hint.textContent = "每支码数(选缸号自动带入后整细码)";
  }
};

window.recalcShipPreview = function () {
  const f = document.getElementById("shipSaleForm");
  const order = app._shipOrder;
  if (!f || !order) return;
  const unit = order.unit || "米";
  let totalQty = 0, totalAmt = 0, totalCost = 0;
  f.querySelectorAll("#shipRowsBody tr").forEach((tr) => {
    const qty = Number(tr.querySelector(".sh-qty").value || 0);
    const price = Number(tr.querySelector(".sh-price").value || 0);
    const uc = Number(tr.dataset.unitCost || 0);
    const amt = qty * price;
    const m = unit === "码" ? qty * YARD_TO_METER : qty;
    tr.querySelector(".sh-amt").innerHTML = `<strong>${fmtMoney(amt)}</strong>`;
    const warnEl = tr.querySelector(".sh-qty-warn");
    const maxM = tr.dataset.maxMeters ? Number(tr.dataset.maxMeters) : null;
    if (warnEl) {
      if (maxM !== null && m > maxM + 0.01) {
        warnEl.textContent = `超库存(最多${fmtNum(maxM)}米)`;
      } else {
        warnEl.textContent = "";
      }
    }
    totalQty += qty;
    totalAmt += amt;
    totalCost += m * uc;
  });
  const freight = Number(f.freight_fee.value || 0);
  const profit = totalAmt - totalCost - freight;
  const margin = totalAmt > 0 ? (profit / totalAmt * 100).toFixed(1) : "0.0";
  document.getElementById("shipLiveSummary").innerHTML =
    `本批 <strong>¥${fmtMoney(totalAmt)}</strong> · 真实成本 ¥${fmtMoney(totalCost)} · 毛利 <strong class="${profit >= 0 ? "text-emerald" : "text-rose"}">¥${fmtMoney(profit)} (${margin}%)</strong>`;

  const remQty = Math.round((Number(order.total_qty || 0) - totalQty) * 100) / 100;
  const isFinal = f.is_final.checked;
  const notice = document.getElementById("shipSplitNotice");
  if (notice) {
    if (!isFinal && remQty > 0.5) {
      notice.innerHTML = `将按<strong>分批出库</strong>处理：本次独立生成已出库送货单（实发 <strong>${fmtNum(totalQty)} ${esc(unit)}</strong>），原单 ${esc(order.bill_no)} 自动保留剩余 <strong class="text-orange">${fmtNum(remQty)} ${esc(unit)}</strong> 继续待发。`;
    } else {
      notice.innerHTML = `将作为<strong>尾批/整单结清</strong>处理：确认后原单 ${esc(order.bill_no)} 立即转为「已出库」并计入客户应收与业绩。`;
    }
  }
};

window.previewDraftShipSlip = function () {
  const f = document.getElementById("shipSaleForm");
  const order = app._shipOrder;
  if (!f || !order) return;
  const unit = order.unit || "米";
  const items = [];
  let totalAmt = 0;
  f.querySelectorAll("#shipRowsBody tr").forEach((tr) => {
    const qty = Number(tr.querySelector(".sh-qty").value || 0);
    if (qty <= 0) return;
    const price = Number(tr.querySelector(".sh-price").value || 0);
    const amt = Math.round(qty * price * 100) / 100;
    totalAmt += amt;
    const lotObj = (app._shipLots || []).find((l) => l.key === tr.querySelector(".sh-lot").value);
    items.push({
      grey_purchase_id: lotObj && lotObj.is_grey ? lotObj.id : null,
      fabric_name: tr.querySelector(".sh-fabric").value.trim(),
      color: tr.querySelector(".sh-color").value.trim(),
      roll_details: tr.querySelector(".sh-details").value.trim(),
      rolls: Number(tr.querySelector(".sh-rolls").value || 0),
      unit,
      quantity: qty,
      unit_price: price,
      amount: amt,
      lot_no: lotObj ? lotObj.lot_no : "",
    });
  });
  openSalePrintPreview({
    bill_no: `${order.bill_no}(出货预览)`,
    date: f.ship_date.value || todayStr(),
    customer_name: order.customer_name,
    salesperson_name: order.salesperson_name,
    unit,
    total_amount: Math.round(totalAmt * 100) / 100,
    notes: f.notes.value.trim(),
    items,
  }, 0, Math.round(totalAmt * 100) / 100, true);
};

window.submitShipSale = async function (e, orderId) {
  e.preventDefault();
  const f = e.target;
  const items = [];
  f.querySelectorAll("#shipRowsBody tr").forEach((tr) => {
    const qty = Number(tr.querySelector(".sh-qty").value || 0);
    if (qty <= 0) return;
    const rawKey = tr.querySelector(".sh-lot").value || "";
    const isGp = rawKey.startsWith("gp:");
    const isLot = rawKey.startsWith("lot:");
    items.push({
      source_item_id: tr.dataset.sourceId ? Number(tr.dataset.sourceId) : null,
      dye_lot_id: isLot ? Number(rawKey.slice(4)) : null,
      grey_purchase_id: isGp ? Number(rawKey.slice(3)) : null,
      fabric_name: tr.querySelector(".sh-fabric").value.trim(),
      color: tr.querySelector(".sh-color").value.trim(),
      roll_details: tr.querySelector(".sh-details").value.trim(),
      rolls: Number(tr.querySelector(".sh-rolls").value || 0),
      quantity: qty,
      unit_price: Number(tr.querySelector(".sh-price").value || 0),
    });
  });
  const hasUnlinked = items.some((x) => !x.dye_lot_id && !x.grey_purchase_id);
  if (hasUnlinked) {
    if (!(await appleConfirm("当前有发货行未选择匹配的现货缸号或白坯批次（可能是暂无现货），继续出货将不扣库存且成本记为 ¥0。确定要强制手工出货吗？", "未匹配现货库存", "仍要发货"))) {
      return;
    }
  }
  try {
    const res = await api(`/api/sales/${orderId}/ship`, {
      method: "POST",
      body: JSON.stringify({
        ship_date: f.ship_date.value,
        freight_fee: Number(f.freight_fee.value || 0),
        notes: f.notes.value.trim(),
        is_final: f.is_final.checked,
        items,
      }),
    });
    const wantPrint = f.dataset.printAfter === "1";
    closeModal();
    await loadMeta();
    toast(res.partial
      ? `分批发货成功！已生成送货单 ${res.shipped_bill_no}，原单尚余 ${fmtNum(res.remaining_qty)} 待发`
      : `已配缸发货出库（${res.shipped_bill_no}），已扣库存并计入应收`);
    await renderCurrentRoute();
    if (wantPrint && res.shipped_order_id) {
      openSalePrintPreviewById(res.shipped_order_id);
    }
  } catch (err) { toast(err.message); }
};

window.openCustomerOrdersManageModal = async function (customerName) {
  try {
    const res = await api("/api/sales");
    const orders = (res.orders || []).filter((o) => o.customer_name === customerName && o.status !== "已红冲");
    openModal(`
      <div class="modal-head">
        <h3>修改销售单 · ${esc(customerName)}（共 ${orders.length} 张有效单据）</h3>
        <button class="link-btn" onclick="closeModal()">✕</button>
      </div>
      <div class="modal-body">
        ${orders.length ? `
          <div class="table-wrap">
            <table class="data-table">
              <thead><tr><th>单号</th><th>日期</th><th>品名 / 色泽 / 缸号</th><th class="num">数量</th><th class="num">金额</th><th>状态</th><th>操作</th></tr></thead>
              <tbody>
                ${orders.map((o) => `
                  <tr>
                    <td><code><strong>${esc(o.bill_no)}</strong></code></td>
                    <td style="white-space:nowrap">${esc(o.date)}</td>
                    <td>${(o.items || []).map((i) => `${esc(i.fabric_name)}${i.color ? ` <span class="tag ${i.grey_purchase_id || i.color === "白坯" ? "tag-warn" : "tag-gray"}">${esc(i.color)}</span>` : ""}${i.lot_no ? ` <span class="tag tag-navy">${esc(i.lot_no)}</span>` : ""}`).join("<br>")}</td>
                    <td class="num" style="white-space:nowrap">${fmtNum(o.total_qty)}${esc(o.unit)}${o.total_rolls > 0 ? `<div class="muted">${fmtNum(o.total_rolls)}支</div>` : ""}</td>
                    <td class="num"><strong>¥${fmtMoney(o.total_amount)}</strong></td>
                    <td><span class="tag ${o.status === "已出库" ? "tag-ok" : "tag-warn"}">${esc(o.status)}</span></td>
                    <td style="white-space:nowrap">
                      <button class="btn btn-xs btn-navy" onclick="openEditSaleModal(${o.id})">修改销售单</button>
                      <button class="btn btn-xs btn-outline" onclick="openSalePrintPreviewById(${o.id}, true)">打印预览</button>
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        ` : `
          <div style="text-align:center;padding:32px 16px">
            <div class="muted" style="margin-bottom:14px">客户「${esc(customerName)}」暂无可修改的销售单</div>
            <button type="button" class="btn btn-sm btn-navy" onclick="closeModal();openSaleModal()">＋ 新建销售单</button>
          </div>
        `}
        <div class="modal-foot" style="margin-top:14px">
          <span class="muted">修改已出库销售单时，系统会自动回滚旧库存、重新扣减新库存并重算应收和利润</span>
          <div><button type="button" class="btn btn-outline" onclick="closeModal()">关闭</button></div>
        </div>
      </div>
    `, "wide");
  } catch (err) { toast(err.message); }
};

window.openEditSaleModal = async function (orderId) {
  try {
    const [salesRes, lotsRes, greyRes] = await Promise.all([
      api("/api/sales"),
      api("/api/dye-lots"),
      api("/api/purchases?category=" + encodeURIComponent("白坯")),
    ]);
    const order = (salesRes.orders || []).find((o) => o.id === orderId);
    if (!order) return toast("未找到该销售单");
    if (order.status === "已红冲") return toast("已红冲销售单不支持修改");

    const allLots = lotsRes.lots || [];
    const allGreys = greyRes.purchases || [];
    const oldLotMeters = {};
    const oldGreyMeters = {};
    if (order.status === "已出库") {
      (order.items || []).forEach((it) => {
        if (it.grey_purchase_id) {
          oldGreyMeters[it.grey_purchase_id] = (oldGreyMeters[it.grey_purchase_id] || 0) + Number(it.meters || 0);
        } else if (it.dye_lot_id) {
          oldLotMeters[it.dye_lot_id] = (oldLotMeters[it.dye_lot_id] || 0) + Number(it.meters || 0);
        }
      });
    }
    // Include any lot or grey batch with stock > 0 OR already referenced by this order
    const usableLots = allLots
      .filter((l) => Number(l.stock_meters || 0) > 0.01 || oldLotMeters[l.id] > 0 || (order.items || []).some((it) => it.dye_lot_id === l.id))
      .map((l) => ({
        ..._normalizeLotStockItem(l),
        effective_avail_meters: Math.round((Number(l.stock_meters || 0) + Number(oldLotMeters[l.id] || 0)) * 100) / 100,
      }));
    const usableGreys = allGreys
      .filter((g) => Number(g.remaining_meters || 0) > 0.01 || oldGreyMeters[g.id] > 0 || (order.items || []).some((it) => it.grey_purchase_id === g.id))
      .map((g) => ({
        ..._normalizeGreyStockItem(g),
        effective_avail_meters: Math.round((Number(g.remaining_meters || 0) + Number(oldGreyMeters[g.id] || 0)) * 100) / 100,
      }));

    app._editSaleOrder = order;
    app._editSaleLots = [...usableLots, ...usableGreys];
    const custNames = getPartnerNames("customer");
    const spNames = (app.meta.salespersons || []).map((s) => s.name);

    openModal(`
      <div class="modal-head">
        <h3>修改销售单 · <code>${esc(order.bill_no)}</code> <span class="tag ${order.status === "已出库" ? "tag-ok" : "tag-warn"}" style="margin-left:6px">${esc(order.status)}</span></h3>
        <button class="link-btn" onclick="closeModal()">✕</button>
      </div>
      <form class="modal-body" id="editSaleForm" onsubmit="submitEditSale(event, ${order.id})">
        <div class="form-grid-4">
          <div class="form-row"><label>客户 *</label>${renderComboInput({ name: "customer_name", value: order.customer_name || "", placeholder: "选择或输入客户", required: true, options: custNames })}</div>
          <div class="form-row"><label>业务员</label>${renderComboInput({ name: "salesperson_name", value: order.salesperson_name || "", placeholder: "选择或输入业务员", options: spNames })}</div>
          <div class="form-row"><label>销售日期 *</label><input type="date" name="date" value="${esc(order.date || todayStr())}" required /></div>
          <div class="form-row"><label>计价单位</label><select name="unit" onchange="recalcEditSalePreview()"><option value="米" ${order.unit === "米" ? "selected" : ""}>米</option><option value="码" ${order.unit === "码" ? "selected" : ""}>码</option></select></div>
        </div>
        <div class="form-grid-2">
          <div class="form-row"><label>运费（元）</label><input type="number" step="0.01" name="freight_fee" value="${Number(order.freight_fee || 0)}" oninput="recalcEditSalePreview()" /></div>
          <div class="form-row"><label>整单备注（将打印在销售单底部）</label><input name="notes" value="${esc(order.notes || "")}" placeholder="如：工艺要求、交期、物流单号等" /></div>
        </div>

        <div class="card" style="margin-top:8px;margin-bottom:10px">
          <div class="card-head" style="padding:10px 14px">
            <strong>商品明细与每支细码</strong>
            <button type="button" class="btn btn-xs btn-outline" onclick="addEditSaleRow()">＋ 加一行</button>
          </div>
          <div class="table-wrap">
            <table class="data-table">
              <thead>
                <tr>
                  <th style="min-width:190px">关联现货缸号（选填）</th>
                  <th style="min-width:140px">品名 *</th>
                  <th style="width:74px">颜色</th>
                  <th style="min-width:210px">每支明细码数（细码）</th>
                  <th style="width:58px">匹数</th>
                  <th style="width:86px">数量 *</th>
                  <th style="width:76px">单价 *</th>
                  <th class="num" style="width:86px">金额</th>
                  <th style="width:92px">行备注</th>
                  <th style="width:28px"></th>
                </tr>
              </thead>
              <tbody id="editSaleRowsBody"></tbody>
            </table>
          </div>
        </div>

        <div class="modal-foot">
          <div id="editSaleLiveSummary" class="muted" style="font-size:12.5px"></div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button type="button" class="btn btn-outline" onclick="closeModal()">取消</button>
            <button type="button" class="btn btn-outline" onclick="previewDraftEditSale()">打印预览</button>
            <button type="submit" class="btn btn-outline" onclick="this.form.dataset.printAfter='0'">保存修改</button>
            <button type="submit" class="btn btn-navy" onclick="this.form.dataset.printAfter='1'">保存并打印</button>
          </div>
        </div>
      </form>
    `, "wide");

    const items = order.items || [];
    if (items.length) {
      items.forEach((it) => addEditSaleRow(it));
    } else {
      addEditSaleRow(null);
    }
    recalcEditSalePreview();
  } catch (err) { toast(err.message); }
};

window.addEditSaleRow = function (item = null) {
  const tbody = document.getElementById("editSaleRowsBody");
  if (!tbody) return;
  const lots = app._editSaleLots || [];
  const fabricOpts = getFabricOptions(lots);
  const preKey = item && item.grey_purchase_id
    ? `gp:${item.grey_purchase_id}`
    : (item && item.dye_lot_id ? `lot:${item.dye_lot_id}` : null);
  const finLots = lots.filter((l) => !l.is_grey);
  const greyLots = lots.filter((l) => l.is_grey);
  const fmtEditOpt = (l) => {
    const sel = preKey && l.key === preKey ? "selected" : "";
    return `<option value="${esc(l.key)}" ${sel}>${l.is_grey ? "[白坯] " : ""}${esc(l.lot_no)} | ${esc(l.fabric_name)}${!l.is_grey && l.color ? `(${esc(l.color)})` : ""} · ${esc(l.warehouse_name)} · 可调${fmtNum(l.effective_avail_meters)}米</option>`;
  };
  let lotOpts = `<option value="">-- 不关联库存（手工录入） --</option>`;
  if (finLots.length) lotOpts += `<optgroup label="成品缸号 (${finLots.length})">${finLots.map(fmtEditOpt).join("")}</optgroup>`;
  if (greyLots.length) lotOpts += `<optgroup label="白坯库存 (${greyLots.length})">${greyLots.map(fmtEditOpt).join("")}</optgroup>`;

  const detText = item ? (item.roll_details || "") : "";
  const detNums = parseRollNumbers(detText);
  const detSum = detNums.length ? Math.round(detNums.reduce((a, b) => a + Number(b), 0) * 100) / 100 : 0;
  const pickedLot = preKey ? lots.find((l) => l.key === preKey) : null;

  const tr = document.createElement("tr");
  tr.dataset.unitCost = pickedLot ? String(pickedLot.unit_cost || 0) : String((item && item.unit_cost) || 0);
  tr.dataset.maxMeters = pickedLot ? String(pickedLot.effective_avail_meters || 0) : "";
  tr.innerHTML = `
    <td>
      <select class="es-lot" style="width:100%" onchange="onEditSaleLotPick(this)">${lotOpts}</select>
      <div class="es-lot-avail muted" style="font-size:11px;margin-top:2px">${pickedLot ? `${pickedLot.is_grey ? "白坯" : "缸货"}可调上限 ${fmtNum(pickedLot.effective_avail_meters)}米 · ${esc(pickedLot.warehouse_name)}` : "不扣库存"}</div>
    </td>
    <td>${renderComboInput({ className: "es-fabric", value: item ? (item.fabric_name || "") : "", placeholder: "品名", required: true, options: fabricOpts, width: "136px", oninput: "recalcEditSalePreview()", onchange: "recalcEditSalePreview()" })}</td>
    <td><input class="es-color" value="${esc(item ? (item.color || "") : "")}" style="width:68px" placeholder="颜色/白坯" /></td>
    <td>
      <textarea class="roll-details-area es-details" rows="2" placeholder="如：131 133 128 122..." oninput="onEditSaleDetailsInput(this)">${esc(detText)}</textarea>
      <div class="es-details-hint muted" style="font-size:11px;margin-top:2px">${detNums.length ? `<span class="text-navy">已录 <strong>${detNums.length} 支</strong> · 合计 <strong>${fmtNum(detSum)}</strong></span>` : "每支码数(空格/顿号隔开)"}</div>
    </td>
    <td><input class="es-rolls" type="number" step="0.1" value="${item ? Number(item.rolls || 0) : 0}" style="width:52px" /></td>
    <td>
      <input class="es-qty" type="number" step="0.01" value="${item ? Number(item.quantity || 0) : ""}" required style="width:82px" oninput="recalcEditSalePreview()" />
      <div class="es-qty-warn text-rose" style="font-size:11px;margin-top:2px"></div>
    </td>
    <td><input class="es-price" type="number" step="0.01" value="${item ? Number(item.unit_price || 0) : ""}" required style="width:72px" oninput="recalcEditSalePreview()" /></td>
    <td class="num es-amt"><strong>0.00</strong></td>
    <td><input class="es-remark" value="${esc(item ? (item.process_desc || "") : "")}" style="width:86px" placeholder="行备注" /></td>
    <td><button type="button" class="link-btn" onclick="this.closest('tr').remove();recalcEditSalePreview()">✕</button></td>
  `;
  tbody.appendChild(tr);
  recalcEditSalePreview();
};

window.onEditSaleLotPick = function (sel) {
  const tr = sel.closest("tr");
  const lot = (app._editSaleLots || []).find((l) => l.key === sel.value);
  const availEl = tr.querySelector(".es-lot-avail");
  const detEl = tr.querySelector(".es-details");
  const hintEl = tr.querySelector(".es-details-hint");
  const rollsEl = tr.querySelector(".es-rolls");
  const qtyEl = tr.querySelector(".es-qty");
  if (lot) {
    if (!tr.querySelector(".es-fabric").value.trim()) tr.querySelector(".es-fabric").value = lot.fabric_name;
    if (!tr.querySelector(".es-color").value.trim() || lot.is_grey) tr.querySelector(".es-color").value = lot.color || "";
    tr.dataset.unitCost = String(lot.unit_cost || 0);
    tr.dataset.maxMeters = String(lot.effective_avail_meters || 0);
    if (availEl) availEl.textContent = `${lot.is_grey ? "白坯" : "缸货"}可调上限 ${fmtNum(lot.effective_avail_meters)}米 · ${lot.warehouse_name}`;
    const lotDet = (lot.roll_details || "").trim();
    if (detEl && (!detEl.value.trim() || detEl.dataset.autoFromLot) && lotDet) {
      detEl.value = lotDet;
      detEl.dataset.autoFromLot = lot.key;
      const nums = parseRollNumbers(lotDet);
      if (nums.length) {
        const sum = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
        if (rollsEl) rollsEl.value = nums.length;
        if (qtyEl && (!Number(qtyEl.value) || detEl.dataset.autoFromLot)) qtyEl.value = sum;
        if (hintEl) hintEl.innerHTML = `<span class="text-navy">已带入后整细码 <strong>${nums.length} 支</strong> · 合计 <strong>${fmtNum(sum)}</strong></span>`;
      }
    }
  } else {
    tr.dataset.unitCost = "0";
    tr.dataset.maxMeters = "";
    if (availEl) availEl.textContent = "不扣库存";
  }
  recalcEditSalePreview();
};

window.onEditSaleDetailsInput = function (textarea) {
  delete textarea.dataset.autoFromLot;
  const tr = textarea.closest("tr");
  const nums = parseRollNumbers(textarea.value);
  const hint = tr.querySelector(".es-details-hint");
  if (nums.length) {
    const sum = Math.round(nums.reduce((a, b) => a + Number(b), 0) * 100) / 100;
    tr.querySelector(".es-rolls").value = nums.length;
    tr.querySelector(".es-qty").value = sum;
    if (hint) hint.innerHTML = `<span class="text-navy">已录 <strong>${nums.length} 支</strong> · 自动合计 <strong>${fmtNum(sum)}</strong></span>`;
    recalcEditSalePreview();
  } else if (hint) {
    hint.textContent = "每支码数(空格/顿号隔开)";
  }
};

window.recalcEditSalePreview = function () {
  const f = document.getElementById("editSaleForm");
  const order = app._editSaleOrder;
  if (!f || !order) return;
  const unit = f.unit.value || "米";
  const isShipped = order.status === "已出库";
  let totalQty = 0, totalAmt = 0, totalCost = 0;
  f.querySelectorAll("#editSaleRowsBody tr").forEach((tr) => {
    const qty = Number(tr.querySelector(".es-qty").value || 0);
    const price = Number(tr.querySelector(".es-price").value || 0);
    const uc = Number(tr.dataset.unitCost || 0);
    const amt = qty * price;
    const m = unit === "码" ? qty * YARD_TO_METER : qty;
    tr.querySelector(".es-amt").innerHTML = `<strong>${fmtMoney(amt)}</strong>`;
    const warnEl = tr.querySelector(".es-qty-warn");
    const maxM = tr.dataset.maxMeters ? Number(tr.dataset.maxMeters) : null;
    if (warnEl) {
      if (isShipped && maxM !== null && m > maxM + 0.01) {
        warnEl.textContent = `超可调(${fmtNum(maxM)}米)`;
      } else {
        warnEl.textContent = "";
      }
    }
    totalQty += qty;
    totalAmt += amt;
    totalCost += m * uc;
  });
  const freight = Number(f.freight_fee.value || 0);
  const sumEl = document.getElementById("editSaleLiveSummary");
  if (sumEl) {
    if (isShipped) {
      const profit = totalAmt - totalCost - freight;
      sumEl.innerHTML = `合计 <strong>${fmtNum(totalQty)} ${esc(unit)}</strong> · 金额 <strong>¥${fmtMoney(totalAmt)}</strong> · 成本 ¥${fmtMoney(totalCost)} · 毛利 <strong class="${profit >= 0 ? "text-emerald" : "text-rose"}">¥${fmtMoney(profit)}</strong>`;
    } else {
      sumEl.innerHTML = `待发订单合计 <strong>${fmtNum(totalQty)} ${esc(unit)}</strong> · 预计金额 <strong>¥${fmtMoney(totalAmt)}</strong>`;
    }
  }
};

window.previewDraftEditSale = function () {
  const f = document.getElementById("editSaleForm");
  const order = app._editSaleOrder;
  if (!f || !order) return;
  const unit = f.unit.value || "米";
  const items = [];
  let totalAmt = 0;
  f.querySelectorAll("#editSaleRowsBody tr").forEach((tr) => {
    const qty = Number(tr.querySelector(".es-qty").value || 0);
    if (qty <= 0) return;
    const price = Number(tr.querySelector(".es-price").value || 0);
    const amt = Math.round(qty * price * 100) / 100;
    totalAmt += amt;
    const lotObj = (app._editSaleLots || []).find((l) => l.key === tr.querySelector(".es-lot").value);
    const det = tr.querySelector(".es-details").value.trim();
    items.push({
      grey_purchase_id: lotObj && lotObj.is_grey ? lotObj.id : null,
      fabric_name: tr.querySelector(".es-fabric").value.trim(),
      color: tr.querySelector(".es-color").value.trim(),
      roll_details: det,
      rolls: Number(tr.querySelector(".es-rolls").value || 0) || parseRollNumbers(det).length,
      unit,
      quantity: qty,
      unit_price: price,
      amount: amt,
      lot_no: lotObj ? lotObj.lot_no : "",
      process_desc: tr.querySelector(".es-remark").value.trim(),
    });
  });
  openSalePrintPreview({
    bill_no: order.bill_no,
    date: f.date.value || todayStr(),
    customer_name: f.customer_name.value.trim() || order.customer_name,
    salesperson_name: f.salesperson_name.value.trim(),
    unit,
    total_amount: Math.round(totalAmt * 100) / 100,
    notes: f.notes.value.trim(),
    items,
  }, 0, Math.round(totalAmt * 100) / 100, true);
};

window.submitEditSale = async function (e, orderId) {
  e.preventDefault();
  const f = e.target;
  const unit = f.unit.value || "米";
  const items = [];
  f.querySelectorAll("#editSaleRowsBody tr").forEach((tr) => {
    const qty = Number(tr.querySelector(".es-qty").value || 0);
    if (qty <= 0) return;
    const lotVal = tr.querySelector(".es-lot").value || "";
    const lotObj = (app._editSaleLots || []).find((l) => l.key === lotVal);
    const det = tr.querySelector(".es-details").value.trim();
    items.push({
      dye_lot_id: lotVal.startsWith("lot:") ? Number(lotVal.slice(4)) : null,
      grey_purchase_id: lotVal.startsWith("gp:") ? Number(lotVal.slice(3)) : null,
      lot_no: lotObj ? lotObj.lot_no : "",
      fabric_name: tr.querySelector(".es-fabric").value.trim(),
      color: tr.querySelector(".es-color").value.trim(),
      process_desc: tr.querySelector(".es-remark").value.trim(),
      roll_details: det,
      rolls: Number(tr.querySelector(".es-rolls").value || 0) || parseRollNumbers(det).length,
      quantity: qty,
      unit_price: Number(tr.querySelector(".es-price").value || 0),
    });
  });
  if (!items.length) return toast("请至少保留一行大于 0 的商品明细");
  const wantPrint = f.dataset.printAfter === "1";
  try {
    const res = await api(`/api/sales/${orderId}`, {
      method: "PUT",
      body: JSON.stringify({
        date: f.date.value,
        customer_name: f.customer_name.value.trim(),
        salesperson_name: f.salesperson_name.value.trim(),
        unit,
        freight_fee: Number(f.freight_fee.value || 0),
        notes: f.notes.value.trim(),
        items,
      }),
    });
    closeModal();
    await loadMeta();
    toast(`销售单 ${res.bill_no} 修改已保存，库存与客户应收已同步更新`);
    await renderCurrentRoute();
    if (wantPrint) {
      openSalePrintPreviewById(orderId);
    }
  } catch (err) { toast(err.message); }
};

// ==================== 10. REPORTS (PROFIT & COMMISSION / MONTHLY) ====================
async function renderReportProfit(el) {
  const spName = app.subState.profitSalesperson;
  const yr = app.subState.profitYear;
  const params = new URLSearchParams();
  if (yr) params.set("year", yr);
  if (app.month) params.set("month", app.month);
  if (spName) params.set("salesperson", spName);

  const res = await api("/api/reports/profit" + (params.toString() ? "?" + params.toString() : ""));
  const sp = res.by_salesperson;
  const sales = sp.reduce((s, x) => s + x.sales, 0);
  const cost = sp.reduce((s, x) => s + x.cost + x.freight, 0);
  const gp = sp.reduce((s, x) => s + x.gross_profit, 0);
  const comm = sp.reduce((s, x) => s + x.commission, 0);
  const net = gp - comm;

  const yearLabel = yr ? `${yr}全年` : "全部年份";
  const spTitle = spName ? `业务员【${spName}】${yearLabel}业绩与利润` : `全部业务员 · ${yearLabel}业绩与提成`;

  el.innerHTML = `
    <div class="card" style="padding:12px 16px;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px">
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
        <strong style="color:var(--navy)">${esc(spTitle)}</strong>
        <select class="input-xs" onchange="app.subState.profitSalesperson=this.value;renderCurrentRoute()">
          <option value="">全部业务员</option>
          ${app.meta.salespersons.map((s) => `<option value="${esc(s.name)}" ${spName === s.name ? "selected" : ""}>${esc(s.name)}</option>`).join("")}
        </select>
        <div class="seg-tabs">
          ${[...getAvailableYears().map((y) => [y, `${y}全年`]), ["", "全部年份"]].map(([k, lbl]) => `
            <button class="seg-tab ${yr === k ? "active" : ""}" onclick="app.subState.profitYear='${k}';renderCurrentRoute()">${lbl}</button>
          `).join("")}
        </div>
      </div>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        <button class="btn btn-sm btn-outline" onclick="openAddSalespersonModal()">＋ 新增业务员</button>
        ${app.user.role === "老板" ? `<button class="btn btn-sm btn-outline" onclick="openManageSalespersonsModal()">管理 / 删除业务员</button>` : ""}
        ${spName ? `<button class="btn btn-sm btn-outline" onclick="app.subState.profitSalesperson='';renderCurrentRoute()">返回查看全部</button>` : ""}
      </div>
    </div>

    <div class="kpi-strip cols-5">
      <div class="kpi-cell accent-navy"><div class="kpi-label">${yearLabel}销售额</div><div class="kpi-val text-navy"><span class="yen">¥</span>${fmtMoney(sales)}</div></div>
      <div class="kpi-cell accent-indigo"><div class="kpi-label">销售总成本(含运费)</div><div class="kpi-val"><span class="yen">¥</span>${fmtMoney(cost)}</div></div>
      <div class="kpi-cell accent-emerald"><div class="kpi-label">${yearLabel}毛利</div><div class="kpi-val text-emerald"><span class="yen">¥</span>${fmtMoney(gp)}</div><div class="kpi-sub">毛利率 ${sales > 0 ? (gp / sales * 100).toFixed(1) : "0.0"}%</div></div>
      <div class="kpi-cell accent-orange"><div class="kpi-label">业务员提成</div><div class="kpi-val text-orange"><span class="yen">¥</span>${fmtMoney(comm)}</div></div>
      <div class="kpi-cell accent-navy"><div class="kpi-label">公司净利（扣提成后）</div><div class="kpi-val text-navy"><span class="yen">¥</span>${fmtMoney(net)}</div></div>
    </div>

    <div class="card">
      <div class="card-head"><h3>按业务员汇总（点击姓名穿透看该业务员全年利润）</h3></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>业务员</th><th class="num">单数</th><th class="num">出货(米)</th><th class="num">销售额</th><th class="num">成本(含运)</th><th class="num">毛利</th><th class="num">毛利率</th><th class="num">提成</th><th class="num">净利</th></tr></thead>
          <tbody>
            ${sp.length ? sp.map((x) => `
              <tr style="cursor:pointer" onclick="app.subState.profitSalesperson='${esc(x.salesperson)}';renderCurrentRoute()">
                <td><strong style="color:var(--navy);text-decoration:underline">${esc(x.salesperson)}</strong></td>
                <td class="num">${x.order_count}</td>
                <td class="num">${fmtNum(x.meters)}</td>
                <td class="num"><strong>${fmtMoney(x.sales)}</strong></td>
                <td class="num">${fmtMoney(x.cost + x.freight)}</td>
                <td class="num text-emerald"><strong>${fmtMoney(x.gross_profit)}</strong></td>
                <td class="num">${x.margin}%</td>
                <td class="num text-orange"><strong>${fmtMoney(x.commission)}</strong></td>
                <td class="num text-navy"><strong>${fmtMoney(x.net_profit)}</strong></td>
              </tr>`).join("") : `<tr><td colspan="9" class="muted" style="text-align:center;padding:24px">暂无数据</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>

    ${spName ? `
      <div class="card">
        <div class="card-head"><h3>【${esc(spName)}】${yearLabel}按月利润拆解</h3></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>月份</th><th class="num">单数</th><th class="num">出货(米)</th><th class="num">销售额</th><th class="num">成本(含运)</th><th class="num">毛利</th><th class="num">毛利率</th><th class="num">提成</th><th class="num">净利</th></tr></thead>
            <tbody>
              ${(res.filtered_monthly || []).map((m) => `
                <tr>
                  <td><strong>${esc(m.month)}</strong></td>
                  <td class="num">${m.order_count}</td>
                  <td class="num">${fmtNum(m.meters)}</td>
                  <td class="num"><strong>${fmtMoney(m.sales)}</strong></td>
                  <td class="num">${fmtMoney(m.cost)}</td>
                  <td class="num text-emerald"><strong>${fmtMoney(m.gross_profit)}</strong></td>
                  <td class="num">${m.sales > 0 ? (m.gross_profit / m.sales * 100).toFixed(1) : "0.0"}%</td>
                  <td class="num text-orange">${fmtMoney(m.commission)}</td>
                  <td class="num text-navy"><strong>${fmtMoney(m.gross_profit - m.commission)}</strong></td>
                </tr>`).join("") || `<tr><td colspan="9" class="muted" style="text-align:center;padding:20px">暂无月度记录</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-head"><h3>【${esc(spName)}】${yearLabel}逐笔销售利润明细 (${(res.orders || []).length} 单)</h3></div>
        <div class="table-wrap">
          <table class="data-table">
            <thead><tr><th>日期</th><th>单号</th><th>客户</th><th class="num">出货(米)</th><th class="num">销售额</th><th class="num">成本</th><th class="num">运费</th><th class="num">毛利</th><th class="num">提成</th></tr></thead>
            <tbody>
              ${(res.orders || []).map((o) => `
                <tr>
                  <td>${esc(o.date)}</td>
                  <td><code>${esc(o.bill_no)}</code></td>
                  <td><strong>${esc(o.customer_name)}</strong></td>
                  <td class="num">${fmtNum(o.total_meters)}</td>
                  <td class="num"><strong>${fmtMoney(o.total_amount)}</strong></td>
                  <td class="num">${fmtMoney(o.total_cost)}</td>
                  <td class="num muted">${fmtMoney(o.freight_fee)}</td>
                  <td class="num ${o.gross_profit >= 0 ? "text-emerald" : "text-rose"}"><strong>${fmtMoney(o.gross_profit)}</strong></td>
                  <td class="num text-orange">${fmtMoney(o.commission_amount)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
      </div>
    ` : ""}
  `;
}

async function renderReportMonthly(el) {
  const res = await api("/api/reports/profit");
  const list = res.monthly;
  el.innerHTML = `
    <div class="card">
      <div class="card-head"><h3>月度销售、毛利与提成趋势（近 24 个月）</h3></div>
      <div class="table-wrap">
        <table class="data-table">
          <thead><tr><th>月份</th><th class="num">单数</th><th class="num">客户数</th><th class="num">出货(米)</th><th class="num">销售额</th><th class="num">总成本</th><th class="num">毛利</th><th class="num">毛利率</th><th class="num">业务员提成</th></tr></thead>
          <tbody>
            ${list.length ? list.map((m) => `
              <tr>
                <td><strong>${esc(m.month)}</strong></td>
                <td class="num">${m.order_count}</td>
                <td class="num">${m.customer_count}</td>
                <td class="num">${fmtNum(m.meters)}</td>
                <td class="num"><strong>${fmtMoney(m.sales)}</strong></td>
                <td class="num">${fmtMoney(m.cost)}</td>
                <td class="num text-emerald"><strong>${fmtMoney(m.gross_profit)}</strong></td>
                <td class="num">${m.sales > 0 ? (m.gross_profit / m.sales * 100).toFixed(1) : "0.0"}%</td>
                <td class="num text-orange">${fmtMoney(m.commission)}</td>
              </tr>`).join("") : `<tr><td colspan="9" class="muted" style="text-align:center;padding:24px">暂无月度数据</td></tr>`}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

// ==================== 11. SETTINGS & RBAC ====================
async function renderSettings(el) {
  const tab = app.subState.settingsTab;
  const isBoss = app.user.role === "老板";
  let users = [];
  if (isBoss && tab === "users") {
    users = (await api("/api/users")).users;
  }

  let bodyHtml = "";
  if (tab === "salespersons") {
    bodyHtml = `
      <form class="inline-form-bar" onsubmit="saveSetting(event,'/api/settings/salespersons')">
        <div class="f-col"><label>业务员姓名 *</label><input name="name" required /></div>
        <div class="f-col"><label>提成方式</label><select name="commission_type"><option value="按毛利">按毛利</option><option value="按销售额">按销售额</option></select></div>
        <div class="f-col"><label>提成费率(%)</label><input type="number" step="0.1" name="commission_rate" value="10" required style="width:90px" /></div>
        <div class="f-col"><label>电话</label><input name="phone" /></div>
        <button class="btn btn-sm btn-navy">＋ 保存业务员</button>
      </form>
      <table class="data-table"><thead><tr><th>姓名</th><th>提成方式</th><th class="num">费率</th><th>电话</th><th>操作</th></tr></thead><tbody>
        ${app.meta.salespersons.map((s) => `<tr><td><strong>${esc(s.name)}</strong></td><td>${esc(s.commission_type)}</td><td class="num">${s.commission_rate}%</td><td class="muted">${esc(s.phone)}</td><td>${isBoss ? `<button class="btn btn-xs btn-danger" onclick="delSetting('/api/settings/salespersons/${s.id}')">删</button>` : ""}</td></tr>`).join("")}
      </tbody></table>`;
  } else if (tab === "fabrics") {
    bodyHtml = `
      <form class="inline-form-bar" onsubmit="saveSetting(event,'/api/settings/fabrics')">
        <div class="f-col"><label>品名 *</label><input name="name" required placeholder="如 75双经双纬" /></div>
        <div class="f-col"><label>规格/克重</label><input name="spec" placeholder="选填" /></div>
        <div class="f-col"><label>默认单位</label><select name="default_unit"><option value="米">米</option><option value="码">码</option></select></div>
        <button class="btn btn-sm btn-navy">＋ 新增品名</button>
      </form>
      <table class="data-table"><thead><tr><th>品名</th><th>规格</th><th>默认单位</th><th>操作</th></tr></thead><tbody>
        ${app.meta.fabrics.map((f) => `<tr><td><strong>${esc(f.name)}</strong></td><td class="muted">${esc(f.spec || "-")}</td><td>${esc(f.default_unit)}</td><td>${isBoss ? `<button class="btn btn-xs btn-danger" onclick="delSetting('/api/settings/fabrics/${f.id}')">删</button>` : ""}</td></tr>`).join("")}
      </tbody></table>`;
  } else if (tab === "prices") {
    bodyHtml = `
      <form class="inline-form-bar" onsubmit="saveSetting(event,'/api/settings/process-prices')">
        <div class="f-col"><label>加工厂</label><input name="partner_name" placeholder="如 信昌贴膜 / 婼得" /></div>
        <div class="f-col"><label>工艺 *</label><input name="process_name" required placeholder="如 贴膜 / 复合 / 染色" /></div>
        <div class="f-col"><label>规格</label><input name="spec" placeholder="如 1.5透明" /></div>
        <div class="f-col"><label>参考单价</label><input type="number" step="0.01" name="unit_price" required style="width:90px" /></div>
        <div class="f-col"><label>单位</label><select name="unit"><option value="码">码</option><option value="米">米</option></select></div>
        <button class="btn btn-sm btn-navy">＋ 新增单价</button>
      </form>
      <table class="data-table"><thead><tr><th>加工厂</th><th>工艺</th><th>规格</th><th class="num">参考单价</th><th>操作</th></tr></thead><tbody>
        ${app.meta.process_prices.map((p) => `<tr><td>${esc(p.partner_name || "通用")}</td><td><strong>${esc(p.process_name)}</strong></td><td class="muted">${esc(p.spec)}</td><td class="num">${p.unit_price} 元/${esc(p.unit)}</td><td>${isBoss ? `<button class="btn btn-xs btn-danger" onclick="delSetting('/api/settings/process-prices/${p.id}')">删</button>` : ""}</td></tr>`).join("")}
      </tbody></table>`;
  } else if (tab === "users" && isBoss) {
    bodyHtml = `
      <form class="inline-form-bar" onsubmit="saveSetting(event,'/api/settings/users')">
        <div class="f-col"><label>登录账号 *</label><input name="username" required /></div>
        <div class="f-col"><label>显示姓名 *</label><input name="display_name" required /></div>
        <div class="f-col"><label>密码 *</label><input type="password" name="password" placeholder="至少6位强密码" minlength="6" required /></div>
        <div class="f-col"><label>角色权限</label><select name="role"><option value="业务员">业务员(开单/看客户)</option><option value="仓管">仓管(采购/投坯/库存)</option><option value="老板">老板(全权限)</option></select></div>
        <button class="btn btn-sm btn-navy">＋ 新增账号</button>
      </form>
      <table class="data-table"><thead><tr><th>账号</th><th>姓名</th><th>角色</th><th>状态</th><th>操作</th></tr></thead><tbody>
        ${users.map((u) => `<tr><td><code>${esc(u.username)}</code></td><td><strong>${esc(u.display_name)}</strong></td><td><span class="tag tag-navy">${esc(u.role)}</span></td><td><span class="tag tag-ok">启用</span></td><td>${u.id === app.user.id ? `<span class="muted">当前账号</span>` : `<button class="btn btn-xs btn-danger" onclick="delSetting('/api/users/${u.id}')">删</button>`}</td></tr>`).join("")}
      </tbody></table>`;
  } else {
    const cat = tab === "partners_supplier" ? "supplier" : tab === "partners_processor" ? "processor" : "customer";
    const list = app.meta.partners.filter((p) => p.category === cat);
    const subOpts = cat === "customer" ? `<option value="公司">公司</option>` : cat === "supplier" ? `<option value="白坯">白坯</option><option value="色布">色布</option>` : `<option value="染厂">染厂</option><option value="后整">后整</option>`;
    bodyHtml = `
      <form class="inline-form-bar" onsubmit="saveSetting(event,'/api/settings/partners')">
        <input type="hidden" name="category" value="${cat}" />
        <div class="f-col"><label>单位名称 *</label><input name="name" required /></div>
        <div class="f-col"><label>类型</label><select name="sub_type">${subOpts}</select></div>
        ${cat === "customer" ? `<div class="f-col"><label>默认业务员</label><input name="default_salesperson" list="dlSalespersons" /></div>` : ""}
        <div class="f-col"><label>电话</label><input name="phone" /></div>
        <button class="btn btn-sm btn-navy">＋ 保存单位</button>
      </form>
      <table class="data-table"><thead><tr><th>名称</th><th>类型</th>${cat === "customer" ? "<th>默认业务员</th>" : ""}<th>电话</th><th>操作</th></tr></thead><tbody>
        ${list.map((p) => `<tr><td><strong>${esc(p.name)}</strong></td><td><span class="tag tag-navy">${esc(p.sub_type)}</span></td>${cat === "customer" ? `<td>${esc(p.default_salesperson || "-")}</td>` : ""}<td class="muted">${esc(p.phone || "-")}</td><td>${isBoss ? `<button class="btn btn-xs btn-danger" onclick="delSetting('/api/settings/partners/${p.id}')">删</button>` : ""}</td></tr>`).join("")}
      </tbody></table>`;
  }

  el.innerHTML = `
    <div class="card">
      <div class="card-head">
        <div class="seg-tabs">
          ${[
            ["partners_customer", "客户"],
            ["salespersons", "业务员(提成)"],
            ["partners_supplier", "供应商"],
            ["partners_processor", "加工厂(染/后整)"],
            ["fabrics", "品名"],
            ["prices", "工艺单价"],
            ...(isBoss ? [["users", "账号与权限"]] : []),
          ].map(([k, lbl]) => `<button class="seg-tab ${tab === k ? "active" : ""}" onclick="app.subState.settingsTab='${k}';renderCurrentRoute()">${lbl}</button>`).join("")}
        </div>
        ${isBoss ? `<a class="btn btn-sm btn-outline" href="/api/backup">下载账本备份 (.db)</a>` : ""}
      </div>
      <div class="table-wrap">${bodyHtml}</div>
    </div>
  `;
}
window.saveSetting = async function (e, url) {
  e.preventDefault();
  const payload = Object.fromEntries(new FormData(e.target).entries());
  try {
    await api(url, { method: "POST", body: JSON.stringify(payload) });
    await loadMeta();
    toast("保存成功");
    renderCurrentRoute();
  } catch (err) { toast(err.message); }
};
window.delSetting = async function (url) {
  if (!(await appleConfirm("确定删除这条基础档案吗？", "删除档案", "删除"))) return;
  await api(url, { method: "DELETE" });
  await loadMeta();
  toast("已删除");
  renderCurrentRoute();
};

// ==================== Global Events & Startup ====================
document.getElementById("loginForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const errEl = document.getElementById("loginError");
  errEl.classList.add("hidden");
  try {
    const res = await api("/api/login", {
      method: "POST",
      body: JSON.stringify({ username: f.username.value.trim(), password: f.password.value }),
    });
    if (res.token) localStorage.setItem("zy_token", res.token);
    app.user = res.user;
    showApp();
    await loadMeta();
    await goRoute("home");
  } catch (err) {
    errEl.textContent = err.message;
    errEl.classList.remove("hidden");
  }
});

document.getElementById("btnChangePwd").addEventListener("click", () => {
  openModal(`
    <div class="modal-head"><h3>修改登录密码</h3><button class="link-btn" onclick="closeModal()">✕</button></div>
    <form class="modal-body" onsubmit="submitChangePwd(event)">
      <div class="form-row"><label>原密码 *</label><input type="password" name="old_password" required /></div>
      <div class="form-row"><label>新密码（至少 4 位）*</label><input type="password" name="new_password" required minlength="4" /></div>
      <div class="form-row"><label>再次确认新密码 *</label><input type="password" name="confirm_password" required minlength="4" /></div>
      <div class="modal-foot">
        <span></span>
        <div><button type="button" class="btn btn-outline" onclick="closeModal()">取消</button> <button type="submit" class="btn btn-navy">保存新密码</button></div>
      </div>
    </form>
  `);
});

window.submitChangePwd = async function (e) {
  e.preventDefault();
  const f = e.target;
  if (f.new_password.value !== f.confirm_password.value) {
    return toast("两次输入的新密码不一致");
  }
  try {
    await api("/api/change-password", {
      method: "POST",
      body: JSON.stringify({
        old_password: f.old_password.value,
        new_password: f.new_password.value,
      }),
    });
    closeModal();
    toast("密码修改成功，下次登录请使用新密码");
  } catch (err) { toast(err.message); }
};

document.getElementById("btnLogout").addEventListener("click", async () => {
  await api("/api/logout", { method: "POST" });
  localStorage.removeItem("zy_token");
  app.user = null;
  showLogin();
});

document.getElementById("sidebarNav").addEventListener("click", (e) => {
  const btn = e.target.closest(".sb-item");
  if (btn) goRoute(btn.dataset.route);
});

document.getElementById("globalYear").addEventListener("change", (e) => {
  app.year = e.target.value;
  renderCurrentRoute();
});
document.getElementById("globalMonth").addEventListener("change", (e) => {
  app.month = e.target.value;
  renderCurrentRoute();
});
document.getElementById("btnTopMore").addEventListener("click", (e) => openActionPopover(e.currentTarget, e));
document.addEventListener("click", (e) => {
  if (!e.target.closest(".popover-wrap")) closePopovers();
  if (!e.target.closest(".combo-wrap") && !e.target.closest("#comboMenu")) closeComboMenu();
  if (!e.target.closest("#lotSearchWrap")) closeLotSearchDropdown();
});
window.addEventListener("scroll", (e) => {
  if (document.querySelector(".popover-menu:not(.hidden)")) closePopovers();
  if (_activeComboInput && !e.target.closest?.("#comboMenu")) closeComboMenu();
}, true);

// ==================== GLOBAL LOT NUMBER SEARCH & TRACE ====================
let _lotSearchTimer = null;

function closeLotSearchDropdown() {
  const dd = document.getElementById("lotSearchDropdown");
  if (dd) dd.classList.add("hidden");
}

async function fetchLotSearchDropdown(kw) {
  const dd = document.getElementById("lotSearchDropdown");
  if (!dd) return;
  try {
    const res = await api("/api/dye-lots/trace?q=" + encodeURIComponent(kw || ""));
    const list = res.matches || [];
    if (!list.length) {
      dd.innerHTML = `<div class="lot-search-empty">${kw ? `未找到包含「${esc(kw)}」的缸号` : "暂无缸号记录"}</div>`;
    } else {
      dd.innerHTML = `
        <div class="muted" style="font-size:11px;padding:4px 10px 6px">${kw ? `匹配到 ${list.length} 个缸号（点击查看全流程）` : "最近缸号（输入缸号关键词快速检索）"}</div>
        ${list.slice(0, 10).map((m) => `
          <button type="button" class="lot-search-item" onclick="closeLotSearchDropdown();openLotTraceModal(${m.id}, true)">
            <div style="min-width:0">
              <div><code><strong>${esc(m.lot_no)}</strong></code> <strong style="margin-left:4px">${esc(m.fabric_name)}</strong> ${m.color ? `<span class="tag tag-gray">${esc(m.color)}</span>` : ""}</div>
              <div class="muted" style="font-size:11.5px;margin-top:2px">${esc(m.warehouse_name)}${m.dye_house_name ? ` · ${esc(m.dye_house_name)}` : ""} · ${esc(m.throw_date)}</div>
            </div>
            <div style="text-align:right;white-space:nowrap">
              <span class="tag ${m.status === "在售" ? "tag-ok" : m.status === "已清空" ? "tag-gray" : "tag-warn"}">${esc(m.status)}</span>
              <div class="muted" style="font-size:11px;margin-top:2px">余 ${fmtNum(m.stock_meters)}米</div>
            </div>
          </button>
        `).join("")}
      `;
    }
    dd.classList.remove("hidden");
  } catch (_) {
    dd.classList.add("hidden");
  }
}

window.openLotTraceModal = async function (queryOrId = "", isLotId = false) {
  closeLotSearchDropdown();
  const qs = isLotId
    ? `?lot_id=${encodeURIComponent(String(queryOrId))}`
    : `?q=${encodeURIComponent(String(queryOrId || "").trim())}`;
  try {
    const res = await api("/api/dye-lots/trace" + qs);
    const sel = res.selected;
    const matches = res.matches || [];
    const curQuery = isLotId && sel ? sel.lot.lot_no : (res.query || "");
    const searchInput = document.getElementById("globalLotSearch");
    if (searchInput && curQuery) searchInput.value = curQuery;

    // Combine matches & split-lot siblings for quick switching
    const pillMap = new Map();
    if (sel && Array.isArray(sel.related_lots)) {
      sel.related_lots.forEach((r) => pillMap.set(r.id, r));
    }
    matches.forEach((m) => {
      if (!pillMap.has(m.id)) pillMap.set(m.id, m);
    });
    const pills = Array.from(pillMap.values());

    const stageTagClass = (stage) => {
      if (stage === "purchase") return "tag-navy";
      if (stage === "throw") return "tag-navy";
      if (stage === "dye_done") return "tag-ok";
      if (stage === "finish") return "tag-warn";
      if (stage === "claim") return "tag-danger";
      if (stage === "sale") return "tag-ok";
      if (stage === "current") return "tag-navy";
      return "tag-gray";
    };

    let contentHtml = "";
    if (!sel) {
      contentHtml = `
        <div style="text-align:center;padding:36px 16px">
          <div style="font-size:15px;font-weight:600;margin-bottom:6px">${curQuery ? `未找到包含「${esc(curQuery)}」的缸号` : "请输入缸号查询完整流程"}</div>
          <div class="muted" style="font-size:12.5px">支持输入完整缸号、部分数字或品名/颜色关键词（例如：4032、G2612）</div>
        </div>
      `;
    } else {
      const lot = sel.lot;
      const timeline = sel.timeline || [];
      const rdPreview = formatRollDetailsPreview(lot.roll_details, 6);
      contentHtml = `
        ${pills.length > 1 ? `
          <div class="trace-match-pills">
            ${pills.map((p) => `
              <button type="button" class="trace-pill ${p.id === lot.id ? "active" : ""}" onclick="openLotTraceModal(${p.id}, true)">
                <strong>${esc(p.lot_no)}</strong>
                <span>${esc(p.status)}</span>
                <span class="muted">余${fmtNum(p.stock_meters)}米</span>
              </button>
            `).join("")}
          </div>
        ` : ""}

        <div class="trace-summary-grid">
          <div class="trace-summary-card">
            <div class="trace-summary-label">缸号 / 品名色泽</div>
            <div class="trace-summary-val"><code>${esc(lot.lot_no)}</code></div>
            <div class="trace-summary-sub">${esc(lot.fabric_name)}${lot.color ? ` · ${esc(lot.color)}` : ""}</div>
          </div>
          <div class="trace-summary-card">
            <div class="trace-summary-label">当前状态 / 所在仓</div>
            <div class="trace-summary-val"><span class="tag ${lot.status === "在售" ? "tag-ok" : lot.status === "已清空" ? "tag-gray" : "tag-warn"}">${esc(lot.status)}</span></div>
            <div class="trace-summary-sub">${esc(lot.warehouse_name)}（${esc(lot.warehouse_type)}）</div>
          </div>
          <div class="trace-summary-card">
            <div class="trace-summary-label">投坯 → 结存 / 已售</div>
            <div class="trace-summary-val text-navy">余 ${fmtNum(lot.stock_meters)} 米</div>
            <div class="trace-summary-sub">投坯 ${fmtNum(lot.grey_meters)}米 · 已售 ${fmtNum(lot.sold_meters)}米</div>
          </div>
          <div class="trace-summary-card">
            <div class="trace-summary-label">核算单价 / 总成本</div>
            <div class="trace-summary-val">¥${Number(lot.unit_cost || 0).toFixed(2)}/米</div>
            <div class="trace-summary-sub">${rdPreview ? esc(rdPreview) : `总成本 ¥${fmtMoney(lot.total_cost)}`}</div>
          </div>
        </div>

        <div style="font-size:12.5px;font-weight:600;color:var(--text-secondary);margin-bottom:10px">
          全流程词条（共 ${timeline.length} 个节点 · 采购 → 投坯 → 染厂 → 后整 → 调拨 → 销售出库）
        </div>

        <div class="trace-timeline">
          ${timeline.map((ev) => {
            const rdNums = parseRollNumbers(ev.roll_details || "");
            return `
              <div class="trace-item">
                <div class="trace-dot stage-${esc(ev.stage)}"></div>
                <div class="trace-card stage-${esc(ev.stage)}">
                  <div class="trace-card-head">
                    <div class="trace-card-head-left">
                      <span class="tag ${stageTagClass(ev.stage)}">${esc(ev.badge)}</span>
                      <span class="trace-card-title">${esc(ev.title)}</span>
                      ${ev.ref_no ? `<code class="muted" style="font-size:11.5px">${esc(ev.ref_no)}</code>` : ""}
                    </div>
                    <span class="trace-card-date">${esc(ev.date || "")}</span>
                  </div>
                  ${(ev.metrics || []).length ? `
                    <div class="trace-metrics">
                      ${ev.metrics.map((m) => `<div class="trace-chip ${m.alert ? "alert" : ""}"><span>${esc(m.label)}</span>${esc(m.value)}</div>`).join("")}
                    </div>
                  ` : ""}
                  ${rdNums.length ? `
                    <div class="trace-rolls-box">
                      <strong>细码（${rdNums.length} 支）：</strong>${esc(rdNums.join("、"))}
                    </div>
                  ` : ""}
                  ${ev.notes ? `<div class="trace-notes">备注：${esc(ev.notes)}</div>` : ""}
                  ${ev.stage === "sale" && ev.order_id && app.user.role !== "仓管" ? `
                    <div class="trace-actions">
                      <button type="button" class="btn btn-xs btn-outline" onclick="openSalePrintPreviewById(${ev.order_id}, true)">打印预览</button>
                      ${ev.order_status !== "已红冲" ? `<button type="button" class="btn btn-xs btn-outline" onclick="openEditSaleModal(${ev.order_id})">修改销售单</button>` : ""}
                    </div>
                  ` : ""}
                </div>
              </div>
            `;
          }).join("")}
        </div>
      `;
    }

    openModal(`
      <div class="modal-head">
        <h3>缸号全流程追踪${sel ? ` · <code>${esc(sel.lot.lot_no)}</code>` : ""}</h3>
        <button class="link-btn" onclick="closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <form class="trace-search-bar" onsubmit="event.preventDefault();openLotTraceModal(this.kw.value.trim(), false)">
          <input type="search" name="kw" value="${esc(curQuery)}" placeholder="输入缸号 / 品名 / 颜色（如 4032、G2612），回车立即查全流程…" autocomplete="off" />
          <button type="submit" class="btn btn-sm btn-navy">搜索缸号</button>
        </form>
        ${contentHtml}
        <div class="modal-foot" style="margin-top:14px">
          <span class="muted">快捷键 Cmd/Ctrl + K 可随时在顶部搜索缸号；点击任意拆分子缸标签可切换查看</span>
          <div><button type="button" class="btn btn-outline" onclick="closeModal()">关闭</button></div>
        </div>
      </div>
    `, "wide");
  } catch (err) {
    toast(err.message);
  }
};

(function bindGlobalLotSearch() {
  const input = document.getElementById("globalLotSearch");
  const btn = document.getElementById("btnGlobalLotSearch");
  if (!input) return;

  input.addEventListener("focus", () => {
    if (app.user) fetchLotSearchDropdown(input.value.trim());
  });
  input.addEventListener("input", () => {
    clearTimeout(_lotSearchTimer);
    _lotSearchTimer = setTimeout(() => {
      if (app.user) fetchLotSearchDropdown(input.value.trim());
    }, 160);
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      openLotTraceModal(input.value.trim(), false);
    } else if (e.key === "Escape") {
      closeLotSearchDropdown();
      input.blur();
    }
  });
  if (btn) {
    btn.addEventListener("click", () => openLotTraceModal(input.value.trim(), false));
  }
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k" && app.user) {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });
})();

// ==================== FACTORY STOCK AUDIT LEDGER PRINT MODAL (染厂 / 后整防留布对账打印表) ====================
window.openFactoryLedgerPrintModal = async function (kind = "dye", factory = "", fabric = "", onlyRemaining = false) {
  try {
    const params = new URLSearchParams();
    params.set("type", kind);
    if (factory) params.set("factory", factory);
    if (fabric) params.set("fabric", fabric);
    if (onlyRemaining) params.set("only_remaining", "1");
    if (app.year) params.set("year", app.year);
    if (app.month) params.set("month", app.month);

    const data = await api("/api/reports/factory-ledger?" + params.toString());
    const rows = data.rows || [];
    const s = data.summary || {};
    const isFinish = data.type === "finish";
    const csvUrl = "/api/export/factory-ledger-csv?" + params.toString();
    const factoryLabel = isFinish ? "后整厂" : "染厂";
    const docTitle = isFinish ? "后整厂存布对账明细表" : "染厂存布对账明细表";
    const periodLabel = app.year ? `${app.year}年${app.month ? app.month + "月" : "全年"}` : "全部账期";

    const kpiHtml = isFinish
      ? `
        <div class="ledger-kpi-row">
          <div class="ledger-kpi-box"><div class="lk-lbl">累计发料投入</div><div class="lk-val">${fmtNum(s.total_input_meters)} 米</div></div>
          <div class="ledger-kpi-box"><div class="lk-lbl">累计完工产出 / 均耗</div><div class="lk-val">${fmtNum(s.total_output_meters)} 米 <span class="lk-sub">(${s.avg_loss_rate || 0}%)</span></div></div>
          <div class="ledger-kpi-box"><div class="lk-lbl">已提走 / 转下道</div><div class="lk-val">${fmtNum(s.total_taken_meters)} 米</div></div>
          <div class="ledger-kpi-box highlight"><div class="lk-lbl">当前余后整厂库存</div><div class="lk-val">${fmtNum(s.total_remaining_meters)} 米 <span class="lk-sub">(≈${fmtNum(s.total_remaining_yards)}码)</span></div></div>
        </div>
      `
      : `
        <div class="ledger-kpi-row">
          <div class="ledger-kpi-box"><div class="lk-lbl">白坯入染厂库合计</div><div class="lk-val">${fmtNum(s.total_in_meters)} 米</div></div>
          <div class="ledger-kpi-box"><div class="lk-lbl">累计投坯数量</div><div class="lk-val">${fmtNum(s.total_throw_meters)} 米</div></div>
          <div class="ledger-kpi-box"><div class="lk-lbl">染厂产出 / 已出仓</div><div class="lk-val">${fmtNum(s.total_output_meters)} / ${fmtNum(s.total_out_meters)} 米</div></div>
          <div class="ledger-kpi-box highlight"><div class="lk-lbl">余染厂库存数量</div><div class="lk-val">${fmtNum(s.total_remaining_meters)} 米 <span class="lk-sub">(≈${fmtNum(s.total_remaining_yards)}码)</span></div></div>
        </div>
      `;

    const tableHtml = isFinish
      ? `
        <table class="slip-table ledger-print-table">
          <thead>
            <tr>
              <th style="width:3.5%">序号</th>
              <th style="width:7.5%">后整厂</th>
              <th style="width:8.5%">缸号/道次</th>
              <th style="width:11.5%">品名/色泽/工艺</th>
              <th style="width:8%">发料日期</th>
              <th style="width:7.5%">发料投入(米)</th>
              <th style="width:7.5%">完工日期</th>
              <th style="width:8.5%">实际产出</th>
              <th style="width:7.5%">本道损耗</th>
              <th style="width:7.5%">已提走/转走(米)</th>
              <th style="width:9.5%">余后整厂库存(米)</th>
              <th style="width:13.5%">当前状态/细码</th>
            </tr>
          </thead>
          <tbody>
            ${rows.length ? rows.map((r, idx) => {
              const rdPrev = formatRollDetailsPreview(r.roll_details, 4);
              return `
                <tr>
                  <td class="c">${idx + 1}</td>
                  <td class="c"><strong>${esc(r.factory_name)}</strong></td>
                  <td class="c">${esc(r.lot_no)}<br><span style="font-size:11px">第${r.step_no}道</span></td>
                  <td class="c">${esc(r.fabric_name)}${r.color ? ` / ${esc(r.color)}` : ""}${r.process_name ? `<br><span style="font-size:11px">${esc(r.process_name)}</span>` : ""}</td>
                  <td class="c">${esc(r.send_date)}</td>
                  <td class="r">${fmtNum(r.input_meters)}</td>
                  <td class="c">${esc(r.complete_date || "加工中")}</td>
                  <td class="r">${r.output_meters > 0 ? `${fmtNum(r.output_meters)}米<br><span style="font-size:10.5px">(${fmtNum(r.output_qty)}${esc(r.output_unit)})</span>` : "-"}</td>
                  <td class="r">${r.output_meters > 0 ? `<span style="${r.loss_rate >= 5 ? "font-weight:700;text-decoration:underline" : ""}">${r.loss_rate}%</span><br><span style="font-size:10.5px">${r.loss_meters >= 0 ? "-" : "+"}${fmtNum(Math.abs(r.loss_meters))}米</span>` : "-"}</td>
                  <td class="r">${fmtNum(r.taken_meters)}</td>
                  <td class="r" style="${r.remaining_meters > 0.01 ? "font-weight:700;background:#fff8e6" : ""}">${fmtNum(r.remaining_meters)}</td>
                  <td class="c" style="font-size:11px">${esc(r.status_label)}${rdPrev ? `<br>${esc(rdPrev)}` : ""}</td>
                </tr>`;
            }).join("") : `<tr><td colspan="12" class="c" style="padding:24px">当前筛选条件下暂无后整存布记录</td></tr>`}
            <tr style="font-weight:700;background:#f7f7f7">
              <td class="c" colspan="5">合 计（共 ${rows.length} 条 · 其中 ${s.remaining_count || 0} 条仍有留存）</td>
              <td class="r">${fmtNum(s.total_input_meters)}</td>
              <td class="c">-</td>
              <td class="r">${fmtNum(s.total_output_meters)}米</td>
              <td class="r">${s.avg_loss_rate || 0}%</td>
              <td class="r">${fmtNum(s.total_taken_meters)}</td>
              <td class="r" style="background:#fff3cd">${fmtNum(s.total_remaining_meters)}</td>
              <td class="c">余 ≈${fmtNum(s.total_remaining_yards)}码</td>
            </tr>
          </tbody>
        </table>
      `
      : `
        <table class="slip-table ledger-print-table">
          <thead>
            <tr>
              <th style="width:4%">序号</th>
              <th style="width:8%">染厂</th>
              <th style="width:14%">品名/缸号/色泽</th>
              <th style="width:9%">白坯入染厂库日期</th>
              <th style="width:9%">白坯入染厂库数量(米)</th>
              <th style="width:9%">白坯投坯日期</th>
              <th style="width:8%">投坯数量(米)</th>
              <th style="width:9%">染厂产出/损耗</th>
              <th style="width:8%">已出仓/转走(米)</th>
              <th style="width:11%">余染厂库存的白坯/布数量(米)</th>
              <th style="width:11%">当前状态</th>
            </tr>
          </thead>
          <tbody>
            ${rows.length ? rows.map((r, idx) => `
              <tr>
                <td class="c">${idx + 1}</td>
                <td class="c"><strong>${esc(r.factory_name)}</strong></td>
                <td class="c"><strong>${esc(r.fabric_name)}</strong>${r.color ? ` · ${esc(r.color)}` : ""}<br><span style="font-size:11px">${esc(r.lot_no)}${r.supplier_name ? ` (${esc(r.supplier_name)})` : ""}</span></td>
                <td class="c">${esc(r.in_date || "-")}</td>
                <td class="r">${fmtNum(r.in_meters)}</td>
                <td class="c">${esc(r.throw_date || "未投坯")}</td>
                <td class="r">${fmtNum(r.throw_meters)}</td>
                <td class="r">${r.output_meters > 0 ? `${fmtNum(r.output_meters)}米<br><span style="font-size:10.5px">耗 ${r.loss_rate}%</span>` : "-"}</td>
                <td class="r">${fmtNum(r.out_meters)}</td>
                <td class="r" style="${r.remaining_meters > 0.01 ? "font-weight:700;background:#fff8e6" : ""}">${fmtNum(r.remaining_meters)}</td>
                <td class="c" style="font-size:11px">${esc(r.status_label)}</td>
              </tr>`).join("") : `<tr><td colspan="11" class="c" style="padding:24px">当前筛选条件下暂无染厂存布记录</td></tr>`}
            <tr style="font-weight:700;background:#f7f7f7">
              <td class="c" colspan="4">合 计（共 ${rows.length} 条 · 其中 ${s.remaining_count || 0} 条仍有留存）</td>
              <td class="r">${fmtNum(s.total_in_meters)}</td>
              <td class="c">-</td>
              <td class="r">${fmtNum(s.total_throw_meters)}</td>
              <td class="r">${fmtNum(s.total_output_meters)}米</td>
              <td class="r">${fmtNum(s.total_out_meters)}</td>
              <td class="r" style="background:#fff3cd">${fmtNum(s.total_remaining_meters)}</td>
              <td class="c">余 ≈${fmtNum(s.total_remaining_yards)}码</td>
            </tr>
          </tbody>
        </table>
      `;

    openModal(`
      <div class="modal-head no-print">
        <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap">
          <h3>${docTitle}（防留布核对打印）</h3>
          <div class="seg-tabs">
            <button type="button" class="seg-tab ${!isFinish ? "active" : ""}" onclick="openFactoryLedgerPrintModal('dye', '', '', ${onlyRemaining})">染厂存布明细</button>
            <button type="button" class="seg-tab ${isFinish ? "active" : ""}" onclick="openFactoryLedgerPrintModal('finish', '', '', ${onlyRemaining})">后整厂存布明细</button>
          </div>
        </div>
        <div style="display:flex;gap:8px;align-items:center">
          <a class="btn btn-sm btn-outline" href="${csvUrl}">导出 Excel (CSV)</a>
          <button type="button" class="btn btn-sm btn-navy" onclick="window.print()">确认打印 / 存 PDF</button>
          <button type="button" class="link-btn" onclick="closeModal()">✕</button>
        </div>
      </div>

      <div class="no-print" style="padding:10px 18px;background:#f8fafc;border-bottom:1px solid var(--border);display:flex;gap:10px;flex-wrap:wrap;align-items:center;font-size:12.5px">
        <label>指定${factoryLabel}：
          <select class="input-xs" id="flFactorySel" onchange="reloadFactoryLedgerModal('${data.type}')">
            <option value="">全部${factoryLabel} (${(data.factories || []).length})</option>
            ${(data.factories || []).map((fn) => `<option value="${esc(fn)}" ${factory === fn ? "selected" : ""}>${esc(fn)}</option>`).join("")}
          </select>
        </label>
        <label>品名筛选：
          <select class="input-xs" id="flFabricSel" onchange="reloadFactoryLedgerModal('${data.type}')">
            <option value="">全部品名 (${(data.fabrics || []).length})</option>
            ${(data.fabrics || []).map((fn) => `<option value="${esc(fn)}" ${fabric === fn ? "selected" : ""}>${esc(fn)}</option>`).join("")}
          </select>
        </label>
        <label style="display:inline-flex;align-items:center;gap:5px;cursor:pointer">
          <input type="checkbox" id="flOnlyRemChk" ${onlyRemaining ? "checked" : ""} onchange="reloadFactoryLedgerModal('${data.type}')" />
          <span>只看当前仍有留存（余库存 &gt; 0）</span>
        </label>
        <span class="muted" style="margin-left:auto">建议横向（Landscape）打印 A4 纸，发给厂家仓管签字核对</span>
      </div>

      <div class="modal-body print-desk">
        <div class="slip-paper ledger-paper">
          <div class="slip-company">石狮市众裕布料商行</div>
          <div class="slip-subtitle">${docTitle}</div>
          <div class="slip-meta">
            <div>
              <div>对账${factoryLabel}：<strong>${esc(factory || `全部${factoryLabel}`)}</strong>${fabric ? `　　品名：<strong>${esc(fabric)}</strong>` : ""}</div>
              <div>统计范围：${esc(periodLabel)}${onlyRemaining ? "（仅列当前仍有留存库存）" : "（全部流转记录）"}</div>
            </div>
            <div style="text-align:right">
              <div>核对打印日期：${todayStr()}</div>
              <div>单据状态：防留布存货核对单</div>
            </div>
          </div>

          ${kpiHtml}
          ${tableHtml}

          <div class="ledger-sign-footer">
            <div style="margin-bottom:10px">核对说明：请贵厂仓管按本明细表逐批核对当前实际留存我司的白坯 / 成品布匹数量；如有损耗异常或出入库差异，请当场书面注明。</div>
            <div class="ledger-sign-row">
              <span>我司核对人：____________________</span>
              <span>${factoryLabel}仓管 / 负责人签字盖章：____________________</span>
              <span>确认日期：____年__月__日</span>
            </div>
          </div>
        </div>
      </div>
    `, "modal-xl");
  } catch (err) {
    toast(err.message);
  }
};

window.reloadFactoryLedgerModal = function (kind) {
  const fac = document.getElementById("flFactorySel")?.value || "";
  const fab = document.getElementById("flFabricSel")?.value || "";
  const onlyRem = Boolean(document.getElementById("flOnlyRemChk")?.checked);
  openFactoryLedgerPrintModal(kind, fac, fab, onlyRem);
};

document.getElementById("btnRefresh").addEventListener("click", async () => {
  closePopovers();
  await loadMeta();
  await renderCurrentRoute();
  toast("数据已刷新");
});
document.getElementById("btnOpenSaleModal").addEventListener("click", () => openSaleModal());

(async function boot() {
  try {
    const me = await api("/api/me");
    app.user = me.user;
    showApp();
    await loadMeta();
    await goRoute("home");
  } catch (_) {
    showLogin();
  }
})();
