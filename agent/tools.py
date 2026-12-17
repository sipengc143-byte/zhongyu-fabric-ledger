"""
账务 Agent 只读工具箱（Phase 1）

核心红线：
1. 所有算账与统计口径 100% 复用 server.py 现有权威函数，绝不让大模型心算或重写口径。
2. 仅执行只读查询（调用方同时对 SQLite 开启 PRAGMA query_only = ON 双保险）。
3. 严格执行角色权限隔离（RBAC）：
   - 仓管角色在「工具列表」和「执行入口」两层都无法调用 get_profit_report；
   - 仓管调用 query_sales_orders 时自动脱敏成本、毛利、提成字段。
"""

import json
import time

# 仅前端导航用的字段无需喂给大模型，去掉可省约 30% Token 并加快推理
_UI_ONLY_KEYS = {"target_route", "target_filter"}


def _compact_for_llm(obj):
    """递归瘦身工具返回结果：移除前端路由冗余字段与空字符串字段，保留全部数字与关键状态。"""
    if isinstance(obj, list):
        return [_compact_for_llm(x) for x in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in _UI_ONLY_KEYS:
                continue
            if v is None or v == "":
                continue
            out[k] = _compact_for_llm(v)
        return out
    return obj


def _safe_int(v, default: int, lo: int = 1, hi: int = 50) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _safe_float(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _clean_year_month(year, month) -> tuple[str, str]:
    y = str(year or "").strip()
    m = str(month or "").strip()
    if m.isdigit():
        m = m.zfill(2)
    return y, m


def _resolve_partner(conn, name: str, partner_type: str = "") -> tuple[str | None, str | None, list[dict]]:
    """支持简称模糊对齐，如把「诚福」自动匹配到「和诚福」。"""
    clean = (name or "").strip()
    if not clean:
        return None, None, []

    all_partners = [
        dict(r)
        for r in conn.execute("SELECT name, category, sub_type FROM partners ORDER BY name").fetchall()
    ]
    # 也兜底收集只在业务表出现过的名称
    known_names = {p["name"] for p in all_partners}
    for tbl, col, cat in (
        ("sales_orders", "customer_name", "customer"),
        ("grey_purchases", "supplier_name", "supplier"),
        ("dye_lots", "dye_house_name", "processor"),
        ("finishing_steps", "finish_house_name", "processor"),
    ):
        for r in conn.execute(f"SELECT DISTINCT {col} FROM {tbl} WHERE {col} != ''").fetchall():
            val = (r[0] or "").strip()
            if val and val not in known_names:
                known_names.add(val)
                all_partners.append({"name": val, "category": cat, "sub_type": ""})

    def cat_matches(p):
        if partner_type == "customer":
            return p["category"] == "customer"
        if partner_type == "payable":
            return p["category"] in ("supplier", "processor")
        return True

    scoped = [p for p in all_partners if cat_matches(p)]
    exact = [p for p in scoped if p["name"].lower() == clean.lower()]
    if exact:
        p = exact[0]
        pt = "customer" if p["category"] == "customer" else "payable"
        return p["name"], pt, exact

    # 若指定分类无精确匹配，尝试跨全部分类精确匹配（防模型把 customer/payable 传反）
    exact_any = [p for p in all_partners if p["name"].lower() == clean.lower()]
    if exact_any:
        p = exact_any[0]
        pt = "customer" if p["category"] == "customer" else "payable"
        return p["name"], pt, exact_any

    fuzzy = [p for p in scoped if clean.lower() in p["name"].lower() or p["name"].lower() in clean.lower()]
    if not fuzzy:
        fuzzy = [p for p in all_partners if clean.lower() in p["name"].lower() or p["name"].lower() in clean.lower()]

    if len(fuzzy) == 1:
        p = fuzzy[0]
        pt = "customer" if p["category"] == "customer" else "payable"
        return p["name"], pt, fuzzy
    return None, None, fuzzy[:8]


# ==================== 工具实现函数 ====================


def _tool_get_alerts_summary(conn, user: dict, args: dict, services: dict):
    data = services["build_alerts_summary"](conn)
    dye = data.get("dye_alerts") or {}
    rec = data.get("reconciliation_alerts") or {}
    inv = data.get("inventory_alerts") or {}
    summary = (
        f"共 {data.get('total_count', 0)} 项预警（染厂/缸号 {dye.get('count', 0)}、"
        f"往来未结 {rec.get('count', 0)} 项[未收 ¥{rec.get('receivable_total', 0):,.2f} / 未付 ¥{rec.get('payable_total', 0):,.2f}]、"
        f"库存 {inv.get('count', 0)}）"
    )
    return data, summary, {"route": "home", "label": "去首页预警卡片查看"}


def _tool_get_customer_reconciliation(conn, user: dict, args: dict, services: dict):
    year, month = _clean_year_month(args.get("year"), args.get("month"))
    mode = "monthly" if (args.get("mode") == "monthly" and year and month) else "ledger"
    salesperson = (args.get("salesperson") or "").strip()
    customer_name = (args.get("customer_name") or "").strip()
    only_unpaid = bool(args.get("only_unpaid", False))
    limit = _safe_int(args.get("limit"), default=20, lo=1, hi=50)

    rows = services["build_customer_reconciliation"](
        conn, year=year, month=month, mode=mode, salesperson=salesperson
    )
    if customer_name:
        kw = customer_name.lower()
        rows = [r for r in rows if kw in (r.get("partner_name") or "").lower()]
    if only_unpaid:
        bal_key = "ending" if mode == "monthly" else "unpaid_amount"
        rows = [r for r in rows if float(r.get(bal_key) or 0) > 0.01]

    bal_key = "ending" if mode == "monthly" else "unpaid_amount"
    total_unpaid = round(sum(float(r.get(bal_key) or 0) for r in rows), 2)
    total_sales = round(
        sum(float(r.get("current_amount" if mode == "monthly" else "total_amount") or 0) for r in rows),
        2,
    )
    result = {
        "mode": mode,
        "year": year,
        "month": month,
        "matched_count": len(rows),
        "total_unpaid": total_unpaid,
        "total_sales": total_sales,
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
    }
    summary = f"命中 {len(rows)} 家客户，未收应收合计 ¥{total_unpaid:,.2f}"
    return result, summary, {"route": "recon-customers", "label": "去客户应收查看"}


def _tool_get_payable_reconciliation(conn, user: dict, args: dict, services: dict):
    year, month = _clean_year_month(args.get("year"), args.get("month"))
    mode = "monthly" if (args.get("mode") == "monthly" and year and month) else "ledger"
    sub_filter = (args.get("sub_filter") or "").strip()
    partner_name = (args.get("partner_name") or "").strip()
    only_unpaid = bool(args.get("only_unpaid", False))
    limit = _safe_int(args.get("limit"), default=20, lo=1, hi=50)

    rows = services["build_payable_reconciliation"](
        conn, year=year, month=month, mode=mode, sub_filter=sub_filter
    )
    if partner_name:
        kw = partner_name.lower()
        rows = [r for r in rows if kw in (r.get("partner_name") or "").lower()]
    if only_unpaid:
        bal_key = "ending" if mode == "monthly" else "unpaid_amount"
        rows = [r for r in rows if float(r.get(bal_key) or 0) > 0.01]

    bal_key = "ending" if mode == "monthly" else "unpaid_amount"
    total_unpaid = round(sum(float(r.get(bal_key) or 0) for r in rows), 2)
    result = {
        "mode": mode,
        "year": year,
        "month": month,
        "sub_filter": sub_filter,
        "matched_count": len(rows),
        "total_unpaid": total_unpaid,
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
    }
    summary = f"命中 {len(rows)} 家供应商/加工厂，未付应付合计 ¥{total_unpaid:,.2f}"
    return result, summary, {"route": "recon-payables", "label": "去供应商/加工厂应付查看"}


def _tool_get_partner_statement(conn, user: dict, args: dict, services: dict):
    raw_name = (args.get("partner_name") or "").strip()
    req_type = (args.get("partner_type") or "").strip()
    year, month = _clean_year_month(args.get("year"), args.get("month"))
    limit = _safe_int(args.get("limit"), default=40, lo=5, hi=80)

    if not raw_name:
        return {"ok": False, "error": "请提供往来单位名称（partner_name）"}, "缺少单位名称", None

    resolved_name, resolved_type, candidates = _resolve_partner(conn, raw_name, req_type)
    if not resolved_name:
        if candidates:
            names = [f"{c['name']}({c['sub_type'] or c['category']})" for c in candidates]
            return (
                {"ok": False, "error": f"找到多个相似单位，请确认具体哪一家：{'、'.join(names)}", "candidates": candidates},
                f"单位名称「{raw_name}」存在多个候选",
                None,
            )
        return {"ok": False, "error": f"未在系统中找到名为「{raw_name}」的往来单位"}, f"未找到单位「{raw_name}」", None

    st = services["build_partner_statement"](
        conn, resolved_name, resolved_type, year=year, month=month
    )
    entries = st.get("entries") or []
    total_entries = len(entries)
    trimmed = entries[-limit:] if total_entries > limit else entries
    result = {
        "partner_name": st["partner_name"],
        "partner_type": st["partner_type"],
        "year": year,
        "month": month,
        "opening_balance": st["opening_balance"],
        "total_debit": st["total_debit"],
        "total_credit": st["total_credit"],
        "ending_balance": st["ending_balance"],
        "total_entries": total_entries,
        "showing_latest": len(trimmed),
        "entries": trimmed,
    }
    route = "recon-customers" if resolved_type == "customer" else "recon-payables"
    summary = (
        f"{resolved_name} 明细共 {total_entries} 条，期末结欠 ¥{st['ending_balance']:,.2f}"
    )
    return result, summary, {"route": route, "label": f"去查看 {resolved_name} 往来"}


def _tool_query_dye_lots(conn, user: dict, args: dict, services: dict):
    lot_no = (args.get("lot_no") or "").strip()
    fabric_name = (args.get("fabric_name") or "").strip()
    color = (args.get("color") or "").strip()
    dye_house = (args.get("dye_house_name") or "").strip()
    status = (args.get("status") or "").strip()
    min_loss_rate = _safe_float(args.get("min_loss_rate"), 0.0)
    only_issue = bool(args.get("only_issue", False))
    only_unclaimed_high_loss = bool(args.get("only_unclaimed_high_loss", False))
    limit = _safe_int(args.get("limit"), default=20, lo=1, hi=50)

    sql = """
        SELECT dl.id, dl.lot_no, dl.fabric_name, dl.color, dl.supplier_name, dl.salesperson_name,
               dl.throw_date, dl.grey_meters, dl.grey_rolls, dl.grey_unit_cost, dl.grey_cost,
               dl.dye_house_name, dl.dye_process, dl.dye_fee, dl.dye_extra_fee, dl.dye_finish_date,
               dl.finished_meters, dl.finished_rolls, dl.loss_meters, dl.loss_rate,
               dl.finish_house_name, dl.finish_process, dl.finish_output_meters,
               dl.finish_loss_meters, dl.finish_loss_rate, dl.finish_fee,
               dl.freight_fee, dl.claim_amount, dl.claim_note,
               dl.total_cost, dl.unit_cost, dl.sold_meters, dl.stock_meters,
               dl.status, dl.is_issue, dl.issue_note, dl.notes,
               w.name AS warehouse_name, w.type AS warehouse_type
        FROM dye_lots dl
        JOIN warehouses w ON w.id = dl.warehouse_id
        WHERE 1=1
    """
    params = []
    if lot_no:
        sql += " AND UPPER(dl.lot_no) LIKE UPPER(?)"
        params.append(f"%{lot_no}%")
    if fabric_name:
        sql += " AND dl.fabric_name LIKE ?"
        params.append(f"%{fabric_name}%")
    if color:
        sql += " AND dl.color LIKE ?"
        params.append(f"%{color}%")
    if dye_house:
        sql += " AND dl.dye_house_name LIKE ?"
        params.append(f"%{dye_house}%")
    if status:
        sql += " AND dl.status = ?"
        params.append(status)
    if min_loss_rate > 0:
        sql += " AND dl.loss_rate >= ?"
        params.append(min_loss_rate)
    if only_issue:
        sql += " AND dl.is_issue = 1"
    if only_unclaimed_high_loss:
        sql += " AND dl.loss_rate >= 15.0 AND COALESCE(dl.claim_amount, 0) <= 0.01"

    sql += " ORDER BY dl.throw_date DESC, dl.id DESC"
    rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

    result = {
        "total_matched": len(rows),
        "total_stock_meters": round(sum(float(r.get("stock_meters") or 0) for r in rows), 2),
        "lots": rows[:limit],
        "truncated": len(rows) > limit,
    }
    summary = f"命中 {len(rows)} 个缸号，当前可用结存合计 {result['total_stock_meters']:,.2f} 米"
    return result, summary, {"route": "dye-lots", "label": "去染厂工序查看"}


def _tool_query_inventory(conn, user: dict, args: dict, services: dict):
    fabric_name = (args.get("fabric_name") or "").strip().lower()
    warehouse_name = (args.get("warehouse_name") or "").strip().lower()
    item_type = (args.get("item_type") or "").strip()  # 白坯 | 缸货 | ""
    limit = _safe_int(args.get("limit"), default=25, lo=1, hi=60)

    warehouses = [
        dict(r)
        for r in conn.execute(
            "SELECT id, name, type, partner_name FROM warehouses WHERE is_active=1 "
            "ORDER BY CASE type WHEN '主库' THEN 0 WHEN '染厂仓' THEN 1 WHEN '后整仓' THEN 2 ELSE 3 END, name"
        ).fetchall()
    ]
    grey_items = [
        dict(r)
        for r in conn.execute(
            """
            SELECT gp.id, gp.bill_no AS ref_no, '白坯' AS item_type, gp.fabric_name, '' AS color,
                   gp.rolls, ROUND(gp.meters - gp.used_meters, 2) AS stock_meters,
                   gp.unit_price AS unit_cost,
                   ROUND((gp.meters - gp.used_meters) * gp.unit_price, 2) AS stock_amount,
                   gp.supplier_name, gp.date AS in_date, '白坯在库' AS stage_label,
                   gp.warehouse_id, w.name AS warehouse_name, w.type AS warehouse_type
            FROM grey_purchases gp
            JOIN warehouses w ON w.id = gp.warehouse_id
            WHERE gp.category = '白坯' AND (gp.meters - gp.used_meters) > 0.01
            ORDER BY gp.date ASC, gp.id ASC
            """
        ).fetchall()
    ]
    lot_items = [
        dict(r)
        for r in conn.execute(
            """
            SELECT dl.id, dl.lot_no AS ref_no, '缸货' AS item_type, dl.fabric_name, dl.color,
                   COALESCE(NULLIF(dl.finished_rolls, 0), dl.grey_rolls) AS rolls,
                   dl.stock_meters, dl.unit_cost,
                   ROUND(dl.stock_meters * dl.unit_cost, 2) AS stock_amount,
                   dl.supplier_name, dl.throw_date AS in_date,
                   CASE dl.status
                     WHEN '在制' THEN '染厂染色中'
                     WHEN '后整中' THEN '后整加工中'
                     ELSE CASE WHEN w.type='染厂仓' THEN '色布在染厂仓' WHEN w.type='后整仓' THEN '成品在后整仓' ELSE '成品在主库' END
                   END AS stage_label,
                   dl.warehouse_id, w.name AS warehouse_name, w.type AS warehouse_type,
                   dl.dye_house_name, dl.finish_house_name
            FROM dye_lots dl
            JOIN warehouses w ON w.id = dl.warehouse_id
            WHERE dl.status != '已清空' AND dl.stock_meters > 0.01
            ORDER BY dl.id DESC
            """
        ).fetchall()
    ]

    all_items = grey_items + lot_items
    stage_totals = {
        "grey_meters": round(sum(i["stock_meters"] for i in grey_items), 2),
        "grey_amount": round(sum(i["stock_amount"] for i in grey_items), 2),
        "dye_wh_meters": round(sum(i["stock_meters"] for i in lot_items if i["warehouse_type"] == "染厂仓"), 2),
        "dye_wh_amount": round(sum(i["stock_amount"] for i in lot_items if i["warehouse_type"] == "染厂仓"), 2),
        "finish_wh_meters": round(sum(i["stock_meters"] for i in lot_items if i["warehouse_type"] == "后整仓"), 2),
        "finish_wh_amount": round(sum(i["stock_amount"] for i in lot_items if i["warehouse_type"] == "后整仓"), 2),
        "main_finished_meters": round(sum(i["stock_meters"] for i in lot_items if i["warehouse_type"] == "主库"), 2),
        "main_finished_amount": round(sum(i["stock_amount"] for i in lot_items if i["warehouse_type"] == "主库"), 2),
    }

    wh_summary = []
    for w in warehouses:
        w_items = [i for i in all_items if i["warehouse_id"] == w["id"]]
        if not w_items:
            continue
        wh_summary.append(
            {
                "name": w["name"],
                "type": w["type"],
                "item_count": len(w_items),
                "stock_meters": round(sum(i["stock_meters"] for i in w_items), 2),
                "stock_amount": round(sum(i["stock_amount"] for i in w_items), 2),
            }
        )

    filtered = all_items
    if item_type:
        filtered = [i for i in filtered if i["item_type"] == item_type]
    if fabric_name:
        filtered = [i for i in filtered if fabric_name in (i.get("fabric_name") or "").lower()]
    if warehouse_name:
        filtered = [i for i in filtered if warehouse_name in (i.get("warehouse_name") or "").lower()]

    result = {
        "stage_totals": stage_totals,
        "warehouses": wh_summary,
        "matched_count": len(filtered),
        "matched_meters": round(sum(i["stock_meters"] for i in filtered), 2),
        "matched_amount": round(sum(i["stock_amount"] for i in filtered), 2),
        "items": filtered[:limit],
        "truncated": len(filtered) > limit,
    }
    summary = (
        f"命中 {len(filtered)} 条库存记录，合计 {result['matched_meters']:,.2f} 米 / ¥{result['matched_amount']:,.2f}"
    )
    route = "grey-stock" if item_type == "白坯" else "inv-overview"
    return result, summary, {"route": route, "label": "去库存总览查看"}


def _tool_query_sales_orders(conn, user: dict, args: dict, services: dict):
    year, month = _clean_year_month(args.get("year"), args.get("month"))
    customer = (args.get("customer_name") or "").strip()
    salesperson = (args.get("salesperson") or "").strip()
    status = (args.get("status") or "").strip()
    limit = _safe_int(args.get("limit"), default=20, lo=1, hi=50)

    pf, pp = services["period_filter"]("date", year, month)
    sql = f"SELECT * FROM sales_orders WHERE 1=1{pf}"
    if customer:
        sql += " AND customer_name LIKE ?"
        pp.append(f"%{customer}%")
    if salesperson:
        sql += " AND salesperson_name LIKE ?"
        pp.append(f"%{salesperson}%")
    if status:
        sql += " AND status = ?"
        pp.append(status)
    sql += " ORDER BY date DESC, id DESC"

    orders = [dict(r) for r in conn.execute(sql, pp).fetchall()]
    trimmed = orders[:limit]
    if trimmed:
        oids = [o["id"] for o in trimmed]
        ph = ",".join("?" for _ in oids)
        items = [
            dict(r)
            for r in conn.execute(f"SELECT * FROM sales_items WHERE order_id IN ({ph})", oids).fetchall()
        ]
        by_o = {}
        for it in items:
            by_o.setdefault(it["order_id"], []).append(it)
        for o in trimmed:
            o["items"] = by_o.get(o["id"], [])
        services["enrich_pending_shortage"](conn, trimmed)

    # 权限脱敏：仓管不可见成本、毛利、提成字段
    is_warehouse = user.get("role") == "仓管"
    clean_orders = []
    for o in trimmed:
        item_briefs = []
        for it in o.get("items") or []:
            row_it = {
                "lot_no": it.get("lot_no") or "",
                "fabric_name": it.get("fabric_name") or "",
                "color": it.get("color") or "",
                "rolls": it.get("rolls") or 0,
                "quantity": it.get("quantity") or 0,
                "unit": it.get("unit") or "米",
                "meters": it.get("meters") or 0,
                "unit_price": it.get("unit_price") or 0,
                "amount": it.get("amount") or 0,
            }
            if not is_warehouse:
                row_it["unit_cost"] = it.get("unit_cost") or 0
                row_it["cost_amount"] = it.get("cost_amount") or 0
            item_briefs.append(row_it)

        entry = {
            "bill_no": o["bill_no"],
            "date": o["date"],
            "customer_name": o["customer_name"],
            "salesperson_name": o["salesperson_name"],
            "status": o["status"],
            "total_rolls": o["total_rolls"],
            "total_meters": o["total_meters"],
            "total_amount": o["total_amount"],
            "freight_fee": o["freight_fee"],
            "has_shortage": bool(o.get("has_shortage")),
            "notes": o["notes"],
            "items": item_briefs,
        }
        if not is_warehouse:
            entry["total_cost"] = o["total_cost"]
            entry["gross_profit"] = o["gross_profit"]
            entry["commission_amount"] = o["commission_amount"]
        clean_orders.append(entry)

    total_amount = round(sum(float(o.get("total_amount") or 0) for o in orders if o.get("status") != "已红冲"), 2)
    result = {
        "year": year,
        "month": month,
        "total_matched": len(orders),
        "total_amount": total_amount,
        "orders": clean_orders,
        "truncated": len(orders) > limit,
    }
    summary = f"命中 {len(orders)} 张销售单，有效金额合计 ¥{total_amount:,.2f}"
    return result, summary, {"route": "sales", "label": "去销售出库查看"}


def _tool_get_profit_report(conn, user: dict, args: dict, services: dict):
    # 双重硬拦截（防越权）
    if user.get("role") == "仓管":
        raise PermissionError("仓管角色无权查看利润与提成报表")

    year, month = _clean_year_month(args.get("year"), args.get("month"))
    sp_filter = (args.get("salesperson") or "").strip()
    pf, pp = services["period_filter"]("date", year, month)
    where_sp = " AND salesperson_name = ?" if sp_filter else ""
    if sp_filter:
        pp.append(sp_filter)

    orders = [
        dict(r)
        for r in conn.execute(
            f"SELECT * FROM sales_orders WHERE status = '已出库'{pf}{where_sp} ORDER BY date DESC, id DESC",
            pp,
        ).fetchall()
    ]
    by_sp = {}
    for o in orders:
        sp = o["salesperson_name"] or "未指定"
        g = by_sp.setdefault(
            sp,
            {
                "salesperson": sp,
                "order_count": 0,
                "meters": 0.0,
                "sales": 0.0,
                "cost": 0.0,
                "freight": 0.0,
                "gross_profit": 0.0,
                "commission": 0.0,
                "net_profit": 0.0,
            },
        )
        g["order_count"] += 1
        g["meters"] = round(g["meters"] + float(o["total_meters"] or 0), 2)
        g["sales"] = round(g["sales"] + float(o["total_amount"] or 0), 2)
        g["cost"] = round(g["cost"] + float(o["total_cost"] or 0), 2)
        g["freight"] = round(g["freight"] + float(o["freight_fee"] or 0), 2)
        g["gross_profit"] = round(g["gross_profit"] + float(o["gross_profit"] or 0), 2)
        g["commission"] = round(g["commission"] + float(o["commission_amount"] or 0), 2)
        g["net_profit"] = round(g["gross_profit"] - g["commission"], 2)

    sp_list = []
    for g in by_sp.values():
        g["margin"] = round(g["gross_profit"] / g["sales"] * 100, 1) if g["sales"] > 0 else 0.0
        sp_list.append(g)
    sp_list.sort(key=lambda x: -x["sales"])

    tot_sales = round(sum(x["sales"] for x in sp_list), 2)
    tot_cost = round(sum(x["cost"] for x in sp_list), 2)
    tot_freight = round(sum(x["freight"] for x in sp_list), 2)
    tot_gp = round(sum(x["gross_profit"] for x in sp_list), 2)
    tot_comm = round(sum(x["commission"] for x in sp_list), 2)
    tot_margin = round(tot_gp / tot_sales * 100, 1) if tot_sales > 0 else 0.0

    monthly = [
        dict(r)
        for r in conn.execute(
            """
            SELECT substr(date,1,7) AS month,
                   COUNT(*) AS order_count,
                   COUNT(DISTINCT customer_name) AS customer_count,
                   ROUND(SUM(total_meters),2) AS meters,
                   ROUND(SUM(total_amount),2) AS sales,
                   ROUND(SUM(total_cost + freight_fee),2) AS cost,
                   ROUND(SUM(gross_profit),2) AS gross_profit,
                   ROUND(SUM(commission_amount),2) AS commission
            FROM sales_orders
            WHERE status = '已出库'
            GROUP BY substr(date,1,7)
            ORDER BY month DESC
            LIMIT 12
            """
        ).fetchall()
    ]
    result = {
        "year": year,
        "month": month,
        "salesperson_filter": sp_filter,
        "summary": {
            "order_count": len(orders),
            "sales": tot_sales,
            "cost": tot_cost,
            "freight": tot_freight,
            "gross_profit": tot_gp,
            "margin": tot_margin,
            "commission": tot_comm,
            "net_profit_after_commission": round(tot_gp - tot_comm, 2),
        },
        "by_salesperson": sp_list,
        "monthly_trend": monthly,
    }
    summary = (
        f"已出库 {len(orders)} 单，销售 ¥{tot_sales:,.2f}，毛利 ¥{tot_gp:,.2f}（{tot_margin}%），提成 ¥{tot_comm:,.2f}"
    )
    return result, summary, {"route": "report-profit", "label": "去业务利润与提成查看"}


# ==================== 工具注册表（Schema + 权限定义） ====================

TOOL_REGISTRY = {
    "get_alerts_summary": {
        "label": "查询经营预警总览",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_get_alerts_summary,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_alerts_summary",
                "description": "获取当前全系统的经营预警摘要：高损耗待理赔缸号、在制/后整超期缸号、异常标记缸号、欠款最多的应收客户Top3与应付加工厂Top3、待发欠料/低库存/积压库存提醒。",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        },
    },
    "get_customer_reconciliation": {
        "label": "查询客户应收汇总",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_get_customer_reconciliation,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_customer_reconciliation",
                "description": "按系统权威对账口径汇总客户应收账款（累计出库、调账、已收款、未收余额）。支持按客户名、业务员、年份月份筛选。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "year": {"type": "string", "description": "年份，如 2026；留空查全部"},
                        "month": {"type": "string", "description": "月份，如 06；留空查全年"},
                        "mode": {"type": "string", "enum": ["ledger", "monthly"], "description": "ledger=累计总账，monthly=月度结存(需同时传year和month)"},
                        "salesperson": {"type": "string", "description": "按业务员筛选，如 小王"},
                        "customer_name": {"type": "string", "description": "按客户名称关键词筛选，如 超越者"},
                        "only_unpaid": {"type": "boolean", "description": "是否仅返回仍有未收欠款的客户"},
                        "limit": {"type": "integer", "description": "最多返回条数，默认20"},
                    },
                    "required": [],
                },
            },
        },
    },
    "get_payable_reconciliation": {
        "label": "查询供应商/加工厂应付汇总",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_get_payable_reconciliation,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_payable_reconciliation",
                "description": "按系统权威口径汇总供应商、染厂、后整厂的应付账款（累计发生额、已付款、调账理赔、未付余额）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "year": {"type": "string", "description": "年份，如 2026；留空查全部"},
                        "month": {"type": "string", "description": "月份，如 06"},
                        "mode": {"type": "string", "enum": ["ledger", "monthly"], "description": "ledger=累计总账，monthly=月度结存"},
                        "sub_filter": {"type": "string", "description": "分类筛选：白坯、色布、染厂、后整；留空查全部"},
                        "partner_name": {"type": "string", "description": "单位名称关键词，如 和诚福"},
                        "only_unpaid": {"type": "boolean", "description": "是否仅返回仍有未付欠款的单位"},
                        "limit": {"type": "integer", "description": "最多返回条数，默认20"},
                    },
                    "required": [],
                },
            },
        },
    },
    "get_partner_statement": {
        "label": "查询往来明细对账单",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_get_partner_statement,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_partner_statement",
                "description": "查询某一家客户、供应商或加工厂的逐笔往来对账明细（期初结欠、每笔业务/收付款/调账流水、期末结欠）。支持单位简称自动模糊匹配。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "partner_name": {"type": "string", "description": "往来单位名称或简称，如 超越者、和诚福、恒耀"},
                        "partner_type": {"type": "string", "enum": ["customer", "payable"], "description": "customer=客户，payable=供应商或加工厂；不确定可留空由系统自动识别"},
                        "year": {"type": "string", "description": "年份，如 2026"},
                        "month": {"type": "string", "description": "月份，如 06"},
                        "limit": {"type": "integer", "description": "最多返回最近明细条数，默认40"},
                    },
                    "required": ["partner_name"],
                },
            },
        },
    },
    "query_dye_lots": {
        "label": "查询缸号与生产工序",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_query_dye_lots,
        "schema": {
            "type": "function",
            "function": {
                "name": "query_dye_lots",
                "description": "查询投坯成缸、染厂损耗、后整加工、单米成本、当前所在仓库与结存米数。适合查某缸进度、高损耗未理赔缸号、某染厂在制缸号。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "lot_no": {"type": "string", "description": "缸号关键词，如 G2606-001"},
                        "fabric_name": {"type": "string", "description": "品名关键词，如 75双经双纬"},
                        "color": {"type": "string", "description": "颜色关键词，如 黑色"},
                        "dye_house_name": {"type": "string", "description": "染厂名称关键词，如 和诚福"},
                        "status": {"type": "string", "enum": ["在制", "后整中", "在售", "已清空"], "description": "缸号状态"},
                        "min_loss_rate": {"type": "number", "description": "最低染色损耗率百分比，例如 15 表示查损耗>=15%的缸"},
                        "only_issue": {"type": "boolean", "description": "是否仅查已标记异常的缸号"},
                        "only_unclaimed_high_loss": {"type": "boolean", "description": "是否仅查损耗>=15%且尚未理赔的缸号"},
                        "limit": {"type": "integer", "description": "最多返回条数，默认20"},
                    },
                    "required": [],
                },
            },
        },
    },
    "query_inventory": {
        "label": "查询仓库与白坯库存",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_query_inventory,
        "schema": {
            "type": "function",
            "function": {
                "name": "query_inventory",
                "description": "查询白坯待投余量、各仓库（主库/染厂仓/后整仓）库存汇总与在库明细、各阶段压货资金。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "fabric_name": {"type": "string", "description": "品名关键词，如 横条牛津"},
                        "warehouse_name": {"type": "string", "description": "仓库名关键词，如 主库、和诚福"},
                        "item_type": {"type": "string", "enum": ["白坯", "缸货"], "description": "按物料类型筛选：白坯 或 缸货"},
                        "limit": {"type": "integer", "description": "最多返回明细条数，默认25"},
                    },
                    "required": [],
                },
            },
        },
    },
    "query_sales_orders": {
        "label": "查询销售出库与待发单",
        "allowed_roles": ("老板", "业务员", "仓管"),
        "handler": _tool_query_sales_orders,
        "schema": {
            "type": "function",
            "function": {
                "name": "query_sales_orders",
                "description": "查询销售出库单、待发货订单（含缺料标记）或已红冲单据，可按客户、业务员、状态和账期筛选。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "year": {"type": "string", "description": "年份，如 2026"},
                        "month": {"type": "string", "description": "月份，如 06"},
                        "customer_name": {"type": "string", "description": "客户名称关键词"},
                        "salesperson": {"type": "string", "description": "业务员名称关键词"},
                        "status": {"type": "string", "enum": ["已出库", "待发货", "已红冲"], "description": "单据状态"},
                        "limit": {"type": "integer", "description": "最多返回单据数，默认20"},
                    },
                    "required": [],
                },
            },
        },
    },
    "get_profit_report": {
        "label": "查询业务利润与提成报表",
        "allowed_roles": ("老板", "业务员"),
        "handler": _tool_get_profit_report,
        "schema": {
            "type": "function",
            "function": {
                "name": "get_profit_report",
                "description": "统计已出库销售单的销售额、成本、运费、毛利、毛利率、业务员提成与近12个月度利润趋势（仓管无权调用）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "year": {"type": "string", "description": "年份，如 2026；留空查全部"},
                        "month": {"type": "string", "description": "月份，如 06"},
                        "salesperson": {"type": "string", "description": "指定业务员姓名，如 小王"},
                    },
                    "required": [],
                },
            },
        },
    },
}


def get_openai_tools_for_role(role: str) -> list[dict]:
    """根据当前登录角色生成允许暴露给大模型的工具 Schema 列表。"""
    tools = []
    for meta in TOOL_REGISTRY.values():
        if role in meta["allowed_roles"]:
            tools.append(meta["schema"])
    return tools


def execute_tool(
    conn,
    user: dict,
    tool_name: str,
    arguments: dict,
    services: dict,
) -> dict:
    """
    执行单个只读工具并返回统一结构：
    {
        "ok": bool,
        "blocked": bool,
        "tool_name": str,
        "tool_label": str,
        "arguments": dict,
        "duration_ms": int,
        "summary": str,
        "route_hint": dict | None,
        "payload_json": str,  # 喂回大模型的 JSON 字符串
    }
    """
    t0 = time.perf_counter()
    meta = TOOL_REGISTRY.get(tool_name)
    if not meta:
        err = {"ok": False, "error": f"未知工具：{tool_name}"}
        return {
            "ok": False,
            "blocked": False,
            "tool_name": tool_name,
            "tool_label": tool_name,
            "arguments": arguments or {},
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "summary": f"未知工具 {tool_name}",
            "route_hint": None,
            "payload_json": json.dumps(err, ensure_ascii=False),
        }

    role = user.get("role") or ""
    if role not in meta["allowed_roles"]:
        err = {"ok": False, "error": f"权限拦截：当前角色（{role}）无权调用「{meta['label']}」"}
        return {
            "ok": False,
            "blocked": True,
            "tool_name": tool_name,
            "tool_label": meta["label"],
            "arguments": arguments or {},
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "summary": err["error"],
            "route_hint": None,
            "payload_json": json.dumps(err, ensure_ascii=False),
        }

    try:
        data, summary, route_hint = meta["handler"](conn, user, arguments or {}, services)
        ok = True if not isinstance(data, dict) else (data.get("ok", True) is not False)
        compact_data = _compact_for_llm(data)
        return {
            "ok": ok,
            "blocked": False,
            "tool_name": tool_name,
            "tool_label": meta["label"],
            "arguments": arguments or {},
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "summary": summary,
            "route_hint": route_hint,
            "payload_json": json.dumps(compact_data, ensure_ascii=False, separators=(",", ":")),
        }
    except PermissionError as e:
        err = {"ok": False, "error": f"权限拦截：{e}"}
        return {
            "ok": False,
            "blocked": True,
            "tool_name": tool_name,
            "tool_label": meta["label"],
            "arguments": arguments or {},
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "summary": str(e),
            "route_hint": None,
            "payload_json": json.dumps(err, ensure_ascii=False),
        }
    except Exception as e:
        err = {"ok": False, "error": f"工具执行失败：{e}"}
        return {
            "ok": False,
            "blocked": False,
            "tool_name": tool_name,
            "tool_label": meta["label"],
            "arguments": arguments or {},
            "duration_ms": int((time.perf_counter() - t0) * 1000),
            "summary": f"执行失败：{e}",
            "route_hint": None,
            "payload_json": json.dumps(err, ensure_ascii=False),
        }
