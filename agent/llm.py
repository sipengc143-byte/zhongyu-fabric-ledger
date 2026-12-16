"""
大模型通信层（零依赖 OpenAI 兼容协议客户端 + 本地体验路由器）

核心原理说明：
无论是 DeepSeek、阿里云百炼（通义千问）、Kimi 还是豆包，都支持标准的
POST {base_url}/chat/completions 接口。本文件直接用 Python 标准库 urllib 发起请求，
避免装一堆第三方依赖包，同时提供：
1. 标准化的 tool_calls 解析
2. 友好的中文报错提示（Key 错误、余额不足、网络超时等）
3. 「本地体验模式（demo）」：没填 API Key 时也能真实驱动 Agent 主循环调工具查账
"""

import json
import re
import time
import urllib.error
import urllib.request


class LLMError(Exception):
    """模型调用失败时抛出，附带对用户友好的中文说明。"""


def _build_completions_url(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        raise LLMError("尚未填写模型接口地址（Base URL），请在「设置 → 账务助手」中配置。")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def _parse_tool_args(raw_args) -> dict:
    if isinstance(raw_args, dict):
        return raw_args
    if not raw_args:
        return {}
    try:
        parsed = json.loads(str(raw_args))
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        return {}


def call_openai_compatible(config: dict, messages: list[dict], tools: list[dict] | None = None) -> dict:
    """向任意 OpenAI 兼容接口发起一轮 Chat Completions 请求。"""
    api_key = (config.get("api_key") or "").strip()
    provider = (config.get("provider") or "custom").strip().lower()
    model = (config.get("model") or "").strip()
    base_url = (config.get("base_url") or "").strip()

    if provider != "custom" and not api_key:
        raise LLMError(
            f"当前平台（{config.get('provider_label') or provider}）尚未填写 API Key。"
            "请前往「设置 → 账务助手」填写密钥，或先切换为「本地体验模式」。"
        )
    if not model:
        raise LLMError("尚未指定模型名称（Model），请在「设置 → 账务助手」中填写。")

    url = _build_completions_url(base_url)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(config.get("temperature", 0.2)),
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    timeout = int(config.get("timeout_sec") or 60)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        finally:
            e.close()
        detail = ""
        try:
            parsed_err = json.loads(err_body)
            detail = (parsed_err.get("error") or {}).get("message") or parsed_err.get("message") or ""
        except Exception:
            detail = err_body.strip()

        if e.code == 401:
            raise LLMError(f"API Key 无效或已过期（HTTP 401）。{detail}")
        if e.code in (402, 429):
            raise LLMError(f"模型账户余额不足或请求过于频繁（HTTP {e.code}）。{detail}")
        if e.code == 404:
            raise LLMError(f"接口地址或模型名不存在（HTTP 404），请检查 Base URL 与 Model。{detail}")
        raise LLMError(f"大模型接口返回异常（HTTP {e.code}）：{detail or e.reason}")
    except urllib.error.URLError as e:
        raise LLMError(f"无法连接到大模型接口（{e.reason}），请检查本机网络或接口地址。")
    except TimeoutError:
        raise LLMError(f"等待大模型响应超时（超过 {timeout} 秒），请稍后重试。")
    except Exception as e:
        raise LLMError(f"解析大模型响应失败：{e}")

    choices = data.get("choices") or []
    if not choices:
        raise LLMError("大模型未返回有效内容（choices 为空）。")

    msg = choices[0].get("message") or {}
    content = msg.get("content") or ""
    if isinstance(content, list):
        # 兼容部分模型以文本块数组形式返回
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )

    tool_calls = []
    for idx, tc in enumerate(msg.get("tool_calls") or []):
        fn = tc.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        tool_calls.append(
            {
                "id": tc.get("id") or f"call_{idx + 1}",
                "name": fn.get("name") or "",
                "arguments": _parse_tool_args(raw_args),
                "raw_arguments": raw_args if isinstance(raw_args, str) else json.dumps(raw_args, ensure_ascii=False),
            }
        )

    usage_raw = data.get("usage") or {}
    usage = {
        "prompt_tokens": int(usage_raw.get("prompt_tokens") or 0),
        "completion_tokens": int(usage_raw.get("completion_tokens") or 0),
        "total_tokens": int(usage_raw.get("total_tokens") or 0),
    }
    return {
        "content": content,
        "tool_calls": tool_calls,
        "usage": usage,
        "model": data.get("model") or model,
        "provider": provider,
    }


def test_llm_connection(config: dict) -> dict:
    """在设置页点击「测试连接」时调用，快速验证接口与密钥是否可用。"""
    t0 = time.perf_counter()
    provider = (config.get("provider") or "demo").strip().lower()
    if provider == "demo":
        return {
            "ok": True,
            "provider": "demo",
            "model": "local-demo-router",
            "latency_ms": 1,
            "reply": "本地体验模式运行正常，可直接打开「账务助手」体验真实查账与思考过程。",
        }

    test_cfg = dict(config)
    test_cfg["timeout_sec"] = min(int(config.get("timeout_sec") or 30), 30)
    resp = call_openai_compatible(
        test_cfg,
        messages=[
            {"role": "system", "content": "你是一个连通性测试助手，请只回复两个字：正常"},
            {"role": "user", "content": "请确认连接状态"},
        ],
        tools=None,
    )
    latency_ms = int((time.perf_counter() - t0) * 1000)
    return {
        "ok": True,
        "provider": provider,
        "model": resp.get("model") or config.get("model") or "",
        "latency_ms": latency_ms,
        "reply": (resp.get("content") or "正常").strip()[:120],
    }


# ==================== 本地免 Key 体验模式（Demo Router） ====================
# 说明：同样完全走 Agent 主循环（发 tool_calls -> 执行真实工具 -> 汇总结果），
# 让用户在还没申请 DeepSeek / 通义千问 Key 前就能直观看到 Agent 查账与 Trace 面板。


def _extract_period_from_text(text: str, default_year: str = "", default_month: str = "") -> tuple[str, str]:
    year = default_year or ""
    month = default_month or ""
    ym = re.search(r"(20\d{2})\s*[-年/.]\s*(\d{1,2})\s*月?", text)
    if ym:
        return ym.group(1), ym.group(2).zfill(2)
    y_only = re.search(r"(20\d{2})\s*年", text)
    if y_only:
        year = y_only.group(1)
    m_only = re.search(r"(?<!\d)(1[0-2]|0?[1-9])\s*月", text)
    if m_only:
        month = m_only.group(1).zfill(2)
    return year, month


def _fmt_money(v) -> str:
    try:
        return f"¥{float(v or 0):,.2f}"
    except Exception:
        return "¥0.00"


def _fmt_num(v) -> str:
    try:
        n = float(v or 0)
        if abs(n - round(n)) < 1e-6:
            return str(int(round(n)))
        return f"{n:,.2f}".rstrip("0").rstrip(".")
    except Exception:
        return "0"


def demo_chat_completion(
    messages: list[dict],
    tools: list[dict] | None = None,
    context_meta: dict | None = None,
) -> dict:
    """本地体验路由器：第 1 轮根据中文意图发真实 tool_calls，第 2 轮把工具结果整理成简报。"""
    context_meta = context_meta or {}
    allowed_tool_names = {
        (t.get("function") or {}).get("name")
        for t in (tools or [])
        if isinstance(t, dict)
    }

    # 找到最后一条 user 消息，以及其后的 tool 返回消息
    last_user_idx = -1
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "user":
            last_user_idx = i
            break
    user_text = str(messages[last_user_idx].get("content") or "") if last_user_idx >= 0 else ""
    tool_msgs = [m for m in messages[last_user_idx + 1 :] if m.get("role") == "tool"]

    # ---------- 第 1 轮：规划要调用的工具 ----------
    if not tool_msgs:
        q = user_text.strip()
        year, month = _extract_period_from_text(
            q,
            default_year=str(context_meta.get("year") or ""),
            default_month=str(context_meta.get("month") or ""),
        )
        asks_profit = any(k in q for k in ("利润", "毛利", "提成", "赚了多少", "净利", "月度趋势", "毛利率"))
        if asks_profit and "get_profit_report" not in allowed_tool_names:
            return {
                "content": (
                    "抱歉，您当前登录的角色为 **仓管**，按照系统权限规定，无权查看**业务利润、毛利率及提成**数据。\n\n"
                    "您仍然可以让我帮您查询：\n"
                    "- 经营预警（高损耗缸号、在制超期、缺料提醒）\n"
                    "- 仓库与白坯待投库存\n"
                    "- 染厂/后整缸号进度与损耗明细"
                ),
                "tool_calls": [],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                "model": "local-demo-router",
                "provider": "demo",
            }

        planned = []
        seq = 1

        def add_call(name: str, args: dict):
            nonlocal seq
            if name in allowed_tool_names:
                planned.append(
                    {
                        "id": f"demo_call_{seq}",
                        "name": name,
                        "arguments": args,
                        "raw_arguments": json.dumps(args, ensure_ascii=False),
                    }
                )
                seq += 1

        # 精确缸号识别（如 G2606-001 / SB2607-001）
        lot_match = re.search(r"\b([A-Za-z]{1,4}\d{4}-\d{3}(?:-\d+)?)\b", q)
        if lot_match:
            add_call("query_dye_lots", {"lot_no": lot_match.group(1).upper()})

        # 1) 预警 / 晨报 / 异常总览
        if any(k in q for k in ("预警", "风险", "异常", "晨报", "概况", "今天", "待办", "超期", "巡检")):
            add_call("get_alerts_summary", {})

        # 2) 客户应收 / 欠款
        if any(k in q for k in ("应收", "欠款", "欠我们", "谁欠", "催款", "回款", "客户往来")):
            args = {"only_unpaid": True, "limit": 10}
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            add_call("get_customer_reconciliation", args)

        # 3) 供应商 / 加工厂应付
        if any(k in q for k in ("应付", "我们欠", "欠染厂", "欠供应商", "欠加工厂", "染费", "加工费")):
            args = {"only_unpaid": True, "limit": 10}
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            add_call("get_payable_reconciliation", args)

        # 4) 往来对账单
        if any(k in q for k in ("对账单", "往来明细", "对账明细")):
            # 尝试从已知单位名称中匹配（从 context_meta.known_partners）
            partners = context_meta.get("known_partners") or []
            matched_p = None
            for p in partners:
                pname = p.get("name") or ""
                if pname and pname in q:
                    matched_p = p
                    break
            if matched_p:
                ptype = "customer" if matched_p.get("category") == "customer" else "payable"
                args = {"partner_name": matched_p["name"], "partner_type": ptype}
                if year:
                    args["year"] = year
                if month:
                    args["month"] = month
                add_call("get_partner_statement", args)

        # 5) 缸号 / 损耗 / 染厂 / 后整
        if not lot_match and any(k in q for k in ("缸", "损耗", "理赔", "染厂", "在制", "后整", "投坯")):
            args = {"limit": 15}
            if any(k in q for k in ("高损耗", "超耗", "超标", "理赔")):
                args["only_unclaimed_high_loss"] = True
            elif "在制" in q:
                args["status"] = "在制"
            elif "后整" in q:
                args["status"] = "后整中"
            add_call("query_dye_lots", args)

        # 6) 库存 / 白坯 / 仓库
        if any(k in q for k in ("库存", "白坯", "主库", "仓库", "余量", "现货", "压货", "缺料", "积压")):
            args = {"limit": 15}
            if "白坯" in q:
                args["item_type"] = "白坯"
            add_call("query_inventory", args)

        # 7) 销售单 / 待发货
        if any(k in q for k in ("销售", "出库", "待发", "发货", "订单")):
            args = {"limit": 15}
            if "待发" in q:
                args["status"] = "待发货"
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            add_call("query_sales_orders", args)

        # 8) 利润与提成
        if asks_profit:
            args = {}
            if year:
                args["year"] = year
            if month:
                args["month"] = month
            for sp in context_meta.get("known_salespersons") or []:
                if sp and sp in q:
                    args["salesperson"] = sp
                    break
            add_call("get_profit_report", args)

        # 若未命中具体关键词，但提到了某个往来单位名称，自动拉往来明细
        if not planned:
            for p in context_meta.get("known_partners") or []:
                pname = p.get("name") or ""
                if pname and pname in q:
                    ptype = "customer" if p.get("category") == "customer" else "payable"
                    add_call("get_partner_statement", {"partner_name": pname, "partner_type": ptype})
                    break

        # 兜底：展示预警 + 库存概览
        if not planned:
            add_call("get_alerts_summary", {})

        return {
            "content": "",
            "tool_calls": planned,
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            "model": "local-demo-router",
            "provider": "demo",
        }

    # ---------- 第 2 轮：把真实工具返回的数据整理成易读中文简报 ----------
    sections = []
    for tm in tool_msgs:
        tname = tm.get("name") or ""
        try:
            res = json.loads(tm.get("content") or "{}")
        except Exception:
            res = {}

        if res.get("ok") is False:
            sections.append(f"- ⚠️ **{tname}**：{res.get('error') or '查询失败'}")
            continue

        if tname == "get_alerts_summary":
            tot = res.get("total_count", 0)
            dye = res.get("dye_alerts") or {}
            rec = res.get("reconciliation_alerts") or {}
            inv = res.get("inventory_alerts") or {}
            lines = [f"### 经营预警总览（共 **{tot}** 项）"]
            if dye.get("count"):
                lines.append(
                    f"- **染厂/缸号异常（{dye['count']} 项）**：高损耗待理赔 {dye.get('high_loss_count', 0)} 缸、在制超期 {dye.get('overdue_count', 0)} 缸、异常标记 {dye.get('marked_issue_count', 0)} 缸。"
                )
                for it in (dye.get("items") or [])[:4]:
                    lines.append(
                        f"  - 缸号 `{it.get('lot_no')}`（{it.get('fabric_name')} {it.get('color')} · {it.get('dye_house_name') or '直采'}）：{it.get('reason')}"
                    )
            else:
                lines.append("- **染厂/缸号异常**：暂无异常。")

            top_ar = rec.get("top_receivables") or []
            if top_ar:
                ar_str = "；".join(f"{r['partner_name']} {_fmt_money(r['unpaid_amount'])}" for r in top_ar[:3])
                lines.append(
                    f"- **应收欠款 Top3（总未收 {_fmt_money(rec.get('receivable_total'))}，共 {rec.get('receivable_count', len(top_ar))} 家）**：{ar_str}"
                )
            else:
                lines.append("- **应收欠款**：暂无未结应收。")
            top_ap = rec.get("top_payables") or []
            if top_ap:
                ap_str = "；".join(f"{r['partner_name']} {_fmt_money(r['unpaid_amount'])}" for r in top_ap[:3])
                lines.append(
                    f"- **应付未结 Top3（总未付 {_fmt_money(rec.get('payable_total'))}，共 {rec.get('payable_count', len(top_ap))} 家）**：{ap_str}"
                )
            else:
                lines.append("- **应付未结**：暂无未结应付。")
            if inv.get("count"):
                lines.append(
                    f"- **库存/欠料提醒（{inv['count']} 项）**：负库存 {inv.get('negative_stock_count', 0)} 项、待发欠料 {inv.get('pending_shortage_count', 0)} 项、低库存 {inv.get('low_stock_count', 0)} 项、积压 {inv.get('stagnant_stock_count', 0)} 项。"
                )
                for it in (inv.get("items") or [])[:3]:
                    lines.append(
                        f"  - `{it.get('ref_no')}` {it.get('fabric_name')} {it.get('color') or ''}：{it.get('reason')}"
                    )
            else:
                lines.append("- **库存/欠料提醒**：暂无异常。")
            sections.append("\n".join(lines))

        elif tname == "get_customer_reconciliation":
            rows = res.get("rows") or []
            total_unpaid = res.get("total_unpaid", 0)
            lines = [f"### 客户应收汇总（未收合计 **{_fmt_money(total_unpaid)}**，共 {res.get('matched_count', len(rows))} 家）"]
            for r in rows[:8]:
                sp = f" · 业务员:{r['salesperson']}" if r.get("salesperson") else ""
                lines.append(
                    f"- **{r['partner_name']}**{sp}：未收 **{_fmt_money(r.get('unpaid_amount'))}**（累计出库 {_fmt_money(r.get('total_amount'))}，已收 {_fmt_money(r.get('paid_amount'))}）"
                )
            if not rows:
                lines.append("- 当前筛选条件下没有未结应收客户。")
            sections.append("\n".join(lines))

        elif tname == "get_payable_reconciliation":
            rows = res.get("rows") or []
            total_unpaid = res.get("total_unpaid", 0)
            lines = [f"### 供应商 / 加工厂应付汇总（未付合计 **{_fmt_money(total_unpaid)}**，共 {res.get('matched_count', len(rows))} 家）"]
            for r in rows[:8]:
                lines.append(
                    f"- **{r['partner_name']}**（{r.get('sub_type') or '-'}）：未付 **{_fmt_money(r.get('unpaid_amount'))}**（累计发生 {_fmt_money(r.get('total_amount'))}，已付 {_fmt_money(r.get('paid_amount'))}）"
                )
            if not rows:
                lines.append("- 当前筛选条件下没有未结应付单位。")
            sections.append("\n".join(lines))

        elif tname == "get_partner_statement":
            pname = res.get("partner_name") or ""
            entries = res.get("entries") or []
            lines = [
                f"### 往来明细对账单 · {pname}",
                f"- 期初结欠：{_fmt_money(res.get('opening_balance'))} ｜ 本期发生：{_fmt_money(res.get('total_debit'))} ｜ 本期已结：{_fmt_money(res.get('total_credit'))} ｜ **期末结欠：{_fmt_money(res.get('ending_balance'))}**",
            ]
            for e in entries[-6:]:
                amt = f"发生 {_fmt_money(e.get('debit'))}" if float(e.get("debit") or 0) else f"收/付 {_fmt_money(e.get('credit'))}"
                lines.append(
                    f"  - {e.get('date')} `{e.get('bill_no')}` {e.get('kind')} {e.get('fabric_name') or ''} {amt}（结欠 {_fmt_money(e.get('balance'))}）"
                )
            sections.append("\n".join(lines))

        elif tname == "query_dye_lots":
            lots = res.get("lots") or []
            lines = [f"### 缸号与工序查询（命中 **{res.get('total_matched', len(lots))}** 缸）"]
            for dl in lots[:8]:
                loss_txt = f"损耗 {dl.get('loss_rate', 0)}%" if float(dl.get("finished_meters") or 0) > 0 else "尚未出缸"
                claim_txt = f" / 已理赔 {_fmt_money(dl.get('claim_amount'))}" if float(dl.get("claim_amount") or 0) > 0 else ""
                lines.append(
                    f"- `{dl['lot_no']}` **{dl['fabric_name']} {dl.get('color') or ''}**（{dl.get('status')} · {dl.get('warehouse_name')}）："
                    f"投坯 {_fmt_num(dl.get('grey_meters'))}米，可用结存 **{_fmt_num(dl.get('stock_meters'))}米**，单米成本 {_fmt_money(dl.get('unit_cost'))}，{loss_txt}{claim_txt}"
                )
            if not lots:
                lines.append("- 未找到符合条件的缸号记录。")
            sections.append("\n".join(lines))

        elif tname == "query_inventory":
            st = res.get("stage_totals") or {}
            items = res.get("items") or []
            lines = [
                "### 全库与白坯库存概览",
                f"- **白坯在库**：{_fmt_num(st.get('grey_meters'))}米（{_fmt_money(st.get('grey_amount'))}）",
                f"- **染厂仓**：{_fmt_num(st.get('dye_wh_meters'))}米（{_fmt_money(st.get('dye_wh_amount'))}） ｜ **后整仓**：{_fmt_num(st.get('finish_wh_meters'))}米（{_fmt_money(st.get('finish_wh_amount'))}） ｜ **主库成品**：{_fmt_num(st.get('main_finished_meters'))}米（{_fmt_money(st.get('main_finished_amount'))}）",
            ]
            for it in items[:6]:
                lines.append(
                    f"  - [{it.get('item_type')}] `{it.get('ref_no')}` {it.get('fabric_name')} {it.get('color') or ''}：{_fmt_num(it.get('stock_meters'))}米（{it.get('warehouse_name')} · {it.get('stage_label')}）"
                )
            sections.append("\n".join(lines))

        elif tname == "query_sales_orders":
            orders = res.get("orders") or []
            lines = [
                f"### 销售单查询（命中 **{res.get('total_matched', len(orders))}** 单，合计金额 **{_fmt_money(res.get('total_amount'))}**）"
            ]
            for o in orders[:8]:
                short_txt = " ⚠️欠料" if o.get("has_shortage") else ""
                lines.append(
                    f"- {o.get('date')} `{o.get('bill_no')}` **{o.get('customer_name')}**（{o.get('status')}{short_txt}）：{_fmt_num(o.get('total_meters'))}米，金额 {_fmt_money(o.get('total_amount'))}"
                )
            if not orders:
                lines.append("- 未找到符合条件的销售单。")
            sections.append("\n".join(lines))

        elif tname == "get_profit_report":
            sps = res.get("by_salesperson") or []
            summary = res.get("summary") or {}
            lines = [
                f"### 业务利润与提成汇总（销售 **{_fmt_money(summary.get('sales'))}**，毛利 **{_fmt_money(summary.get('gross_profit'))}**，毛利率 **{summary.get('margin', 0)}%**，提成 **{_fmt_money(summary.get('commission'))}**）"
            ]
            for s in sps[:8]:
                lines.append(
                    f"- **{s['salesperson']}**：{s['order_count']}单 / 销售 {_fmt_money(s['sales'])} / 毛利 **{_fmt_money(s['gross_profit'])}**（{s['margin']}%） / 提成 {_fmt_money(s['commission'])}"
                )
            if not sps:
                lines.append("- 当前账期内暂无已出库销售利润记录。")
            sections.append("\n".join(lines))

    body = "\n\n".join(sections) if sections else "已为您完成查询，暂无相关记录。"
    body += "\n\n> 当前处于**本地体验模式（免 API Key）**，以上数字均实时取自系统真实账本。前往「设置 → 账务助手」填入 DeepSeek 或通义千问 API Key 后，即可解锁任意复杂追问与跨表深度归因。"
    return {
        "content": body,
        "tool_calls": [],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        "model": "local-demo-router",
        "provider": "demo",
    }
