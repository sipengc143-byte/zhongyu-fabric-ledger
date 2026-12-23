import csv
import gzip
import io
import json
import mimetypes
import os
import re
import sqlite3
import tempfile
import threading
import time
import urllib.parse
from datetime import datetime
from http import cookies
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from db import (
    DB_PATH,
    YARD_TO_METER,
    create_session,
    ensure_fabric,
    ensure_partner,
    ensure_processor_warehouse,
    gen_bill_no,
    get_conn,
    get_main_warehouse_id,
    hash_password,
    init_db,
    now_str,
    recalc_dye_lot,
    to_meters,
    today_str,
)

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8899"))
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")

# Thread-safe in-memory login brute-force rate limiter (per IP + username)
_LOGIN_LOCK = threading.Lock()
_LOGIN_FAILS = {}
_LOGIN_MAX_ATTEMPTS = 8
_LOGIN_WINDOW_SEC = 300


def _check_login_rate_limit(key: str) -> int:
    """Return remaining lock seconds (>0) if locked, else 0."""
    now = time.monotonic()
    with _LOGIN_LOCK:
        stamps = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_SEC]
        if stamps:
            _LOGIN_FAILS[key] = stamps
        else:
            _LOGIN_FAILS.pop(key, None)
        if len(stamps) >= _LOGIN_MAX_ATTEMPTS:
            return max(1, int(_LOGIN_WINDOW_SEC - (now - stamps[0])))
        return 0


def _record_login_failure(key: str):
    now = time.monotonic()
    with _LOGIN_LOCK:
        stamps = [t for t in _LOGIN_FAILS.get(key, []) if now - t < _LOGIN_WINDOW_SEC]
        stamps.append(now)
        _LOGIN_FAILS[key] = stamps


def _clear_login_failures(key: str):
    with _LOGIN_LOCK:
        _LOGIN_FAILS.pop(key, None)


def gen_split_lot_no(conn, base_lot_no: str) -> str:
    root = base_lot_no.split("-")[0] if base_lot_no.count("-") >= 2 else base_lot_no
    idx = 1
    while True:
        cand = f"{root}-{idx}"
        if not conn.execute("SELECT 1 FROM dye_lots WHERE lot_no = ?", (cand,)).fetchone():
            return cand
        idx += 1


def split_dye_lot(conn, lot, move_meters: float, new_wh_id: int, now: str) -> int:
    """Split move_meters out of an existing dye_lot into a child lot, conserving all costs & payables."""
    avail = float(lot["stock_meters"] or 0)
    ratio = move_meters / avail if avail > 0 else 1.0
    fin_m = float(lot["finished_meters"] or 0)
    grey_m = float(lot["grey_meters"] or 0)

    # Proportional split of remaining unsold portion so payables & total cost stay 100% conserved
    c_fin_m = round(fin_m * ratio, 2) if fin_m > 0 else 0.0
    if fin_m > 0 and abs(avail - fin_m) < 0.05:
        c_fin_m = round(move_meters, 2)
    fin_ratio = (c_fin_m / fin_m) if fin_m > 0 else ratio
    c_grey_m = round(grey_m * fin_ratio, 2) if fin_m > 0 else round(move_meters, 2)
    c_grey_rolls = round(float(lot["grey_rolls"] or 0) * ratio, 1)
    c_fin_rolls = round(float(lot["finished_rolls"] or 0) * ratio, 1)
    c_grey_cost = round(float(lot["grey_cost"] or 0) * (c_grey_m / grey_m), 2) if grey_m > 0 else 0.0
    c_dye_fee = round(float(lot["dye_fee"] or 0) * fin_ratio, 2) if fin_m > 0 else 0.0
    c_dye_extra = round(float(lot["dye_extra_fee"] or 0) * fin_ratio, 2) if fin_m > 0 else 0.0
    c_freight = round(float(lot["freight_fee"] or 0) * fin_ratio, 2) if fin_m > 0 else 0.0
    c_prev_fin_fee = round(float(lot["finish_fee"] or 0) * ratio, 2) if fin_m > 0 else 0.0
    c_prev_fin_qty = round(float(lot["finish_qty"] or 0) * ratio, 2) if fin_m > 0 else 0.0

    # Reduce parent lot
    p_grey_m = round(max(0.0, grey_m - c_grey_m), 2)
    p_fin_m = round(max(0.0, fin_m - c_fin_m), 2) if fin_m > 0 else 0.0
    p_grey_rolls = round(max(0.0, float(lot["grey_rolls"] or 0) - c_grey_rolls), 1)
    p_fin_rolls = round(max(0.0, float(lot["finished_rolls"] or 0) - c_fin_rolls), 1)
    p_grey_cost = round(float(lot["grey_cost"] or 0) - c_grey_cost, 2)
    p_dye_fee = round(float(lot["dye_fee"] or 0) - c_dye_fee, 2)
    p_dye_extra = round(float(lot["dye_extra_fee"] or 0) - c_dye_extra, 2)
    p_freight = round(float(lot["freight_fee"] or 0) - c_freight, 2)
    p_fin_fee = round(float(lot["finish_fee"] or 0) - c_prev_fin_fee, 2)
    p_fin_qty = round(float(lot["finish_qty"] or 0) - c_prev_fin_qty, 2)

    conn.execute(
        """
        UPDATE dye_lots SET
            grey_meters = ?, grey_rolls = ?, grey_cost = ?,
            finished_meters = ?, finished_rolls = ?,
            dye_fee = ?, dye_extra_fee = ?, freight_fee = ?,
            finish_fee = ?, finish_qty = ?
        WHERE id = ?
        """,
        (
            p_grey_m, p_grey_rolls, p_grey_cost,
            p_fin_m, p_fin_rolls,
            p_dye_fee, p_dye_extra, p_freight,
            p_fin_fee, p_fin_qty, lot["id"],
        ),
    )
    recalc_dye_lot(conn, lot["id"])

    child_lot_no = gen_split_lot_no(conn, lot["lot_no"])
    cur = conn.execute(
        """
        INSERT INTO dye_lots (
            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
            dye_house_name, dye_process, dye_unit_price, dye_extra_fee, dye_fee, dye_finish_date,
            finished_meters, finished_rolls, finish_house_name, finish_process, finish_unit,
            finish_qty, finish_unit_price, finish_fee, finish_date, freight_fee,
            sold_meters, warehouse_id, status, notes, created_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?,?)
        """,
        (
            child_lot_no, lot["fabric_name"], lot["color"], lot["supplier_name"],
            lot["salesperson_name"], lot["throw_date"], lot["grey_purchase_id"],
            c_grey_m, c_grey_rolls, lot["grey_unit_cost"], c_grey_cost,
            lot["dye_house_name"], lot["dye_process"], lot["dye_unit_price"],
            c_dye_extra, c_dye_fee, lot["dye_finish_date"],
            c_fin_m, c_fin_rolls,
            lot["finish_house_name"], lot["finish_process"], lot["finish_unit"],
            c_prev_fin_qty, lot["finish_unit_price"], c_prev_fin_fee, lot["finish_date"],
            c_freight, new_wh_id, lot["status"],
            f"由 {lot['lot_no']} 拆段转出", now,
        ),
    )
    child_id = cur.lastrowid

    # Proportionally split existing finishing_steps so prior-stage factory payables stay 100% conserved
    parent_steps = conn.execute(
        "SELECT * FROM finishing_steps WHERE dye_lot_id = ? ORDER BY step_no ASC, id ASC",
        (lot["id"],),
    ).fetchall()
    for st in parent_steps:
        c_in = round(float(st["input_meters"] or 0) * ratio, 2)
        c_out_q = round(float(st["output_qty"] or 0) * ratio, 2)
        c_out_m = round(float(st["output_meters"] or 0) * ratio, 2)
        c_loss = round(float(st["loss_meters"] or 0) * ratio, 2)
        c_fee = round(float(st["fee"] or 0) * ratio, 2)
        conn.execute(
            """
            UPDATE finishing_steps SET
                input_meters = ROUND(input_meters - ?, 2),
                output_qty = ROUND(output_qty - ?, 2),
                output_meters = ROUND(output_meters - ?, 2),
                loss_meters = ROUND(loss_meters - ?, 2),
                fee = ROUND(fee - ?, 2)
            WHERE id = ?
            """,
            (c_in, c_out_q, c_out_m, c_loss, c_fee, st["id"]),
        )
        conn.execute(
            """
            INSERT INTO finishing_steps (
                dye_lot_id, step_no, finish_house_name, process_name, send_date, complete_date,
                input_meters, output_unit, output_qty, output_meters, loss_meters, loss_rate,
                unit_price, fee, status, claim_amount, claim_note, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                child_id, st["step_no"], st["finish_house_name"], st["process_name"],
                st["send_date"], st["complete_date"], c_in, st["output_unit"],
                c_out_q, c_out_m, c_loss, st["loss_rate"], st["unit_price"],
                c_fee, st["status"], 0, "", now,
            ),
        )

    recalc_dye_lot(conn, lot["id"])
    recalc_dye_lot(conn, child_id)
    return child_id


def restore_batch_to_parent_order(conn, order_row, order_items):
    """If a voided/deleted shipped order was a partial batch shipment, return its quantities to the parent pending order."""
    m = re.search(r"分批出库\(原单\s+([^)]+)\)", order_row["notes"] or "")
    if not m:
        return None
    parent_bill_no = m.group(1).strip()
    parent = conn.execute("SELECT * FROM sales_orders WHERE bill_no = ?", (parent_bill_no,)).fetchone()
    if not parent or parent["status"] != "待发货":
        return None

    p_items = [
        dict(r)
        for r in conn.execute("SELECT * FROM sales_items WHERE order_id = ? ORDER BY id", (parent["id"],)).fetchall()
    ]
    unit = parent["unit"] or order_row["unit"] or "米"
    for it in order_items:
        fab = (it["fabric_name"] or "").strip()
        col = (it["color"] or "").strip()
        qty = round(float(it["quantity"] or 0), 2)
        if qty <= 0:
            continue
        meters = to_meters(qty, unit)
        price = float(it["unit_price"] or 0)
        amt = round(qty * price, 2)
        match = next(
            (
                pi
                for pi in p_items
                if (pi["fabric_name"] or "").strip().lower() == fab.lower()
                and (
                    (pi["color"] or "").strip().lower() == col.lower()
                    or not (pi["color"] or "").strip()
                )
            ),
            None,
        )
        if match:
            new_qty = round(float(match["quantity"] or 0) + qty, 2)
            new_m = to_meters(new_qty, unit)
            new_amt = round(new_qty * float(match["unit_price"] or price), 2)
            conn.execute(
                "UPDATE sales_items SET quantity = ?, meters = ?, amount = ? WHERE id = ?",
                (new_qty, new_m, new_amt, match["id"]),
            )
            match["quantity"] = new_qty
            match["meters"] = new_m
            match["amount"] = new_amt
        else:
            cur = conn.execute(
                """
                INSERT INTO sales_items (
                    order_id, dye_lot_id, lot_no, warehouse_id, fabric_name, process_desc,
                    color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount
                ) VALUES (?, NULL, '', NULL, ?, ?, ?, '', 0, ?, ?, ?, ?, ?, 0, 0)
                """,
                (parent["id"], fab, it["process_desc"] or "", col, qty, unit, meters, price, amt),
            )
            p_items.append({
                "id": cur.lastrowid,
                "fabric_name": fab,
                "color": col,
                "quantity": qty,
                "meters": meters,
                "unit_price": price,
                "amount": amt,
            })

    tot_qty = round(sum(float(x["quantity"] or 0) for x in p_items), 2)
    tot_m = round(sum(float(x["meters"] or 0) for x in p_items), 2)
    tot_amt = round(sum(float(x["amount"] or 0) for x in p_items), 2)
    conn.execute(
        "UPDATE sales_orders SET total_qty = ?, total_meters = ?, total_amount = ? WHERE id = ?",
        (tot_qty, tot_m, tot_amt, parent["id"]),
    )
    return parent_bill_no


def enrich_pending_shortage(conn, orders):
    """Attach ready-to-ship stock, shortage meters, and white-grey stock to pending sales orders."""
    pending = [o for o in orders if o.get("status", "待发货") == "待发货"]
    if not pending:
        return
    ready_lots = conn.execute(
        "SELECT fabric_name, color, stock_meters FROM dye_lots WHERE status = '在售' AND stock_meters > 0.01"
    ).fetchall()
    grey_rows = conn.execute(
        "SELECT fabric_name, COALESCE(SUM(meters - used_meters), 0) AS rem FROM grey_purchases WHERE category = '白坯' AND meters - used_meters > 0.01 GROUP BY fabric_name"
    ).fetchall()
    grey_map = {(r["fabric_name"] or "").strip().lower(): round(float(r["rem"] or 0), 2) for r in grey_rows}

    for o in pending:
        o_ready = 0.0
        o_short = 0.0
        o_grey = 0.0
        seen_fabrics = set()
        for it in o.get("items") or []:
            fab = (it.get("fabric_name") or "").strip().lower()
            col = (it.get("color") or "").strip().lower()
            need_m = float(it.get("meters") or 0)
            is_grey_item = col in ("白坯", "白胚") or bool(it.get("grey_purchase_id"))
            if is_grey_item:
                matched_m = round(grey_map.get(fab, 0.0), 2)
            else:
                matched_m = round(
                    sum(
                        float(l["stock_meters"] or 0)
                        for l in ready_lots
                        if (l["fabric_name"] or "").strip().lower() == fab
                        and (not col or (l["color"] or "").strip().lower() == col)
                    ),
                    2,
                )
            usable_m = round(min(need_m, matched_m), 2)
            short_m = round(max(0.0, need_m - matched_m), 2)
            it["avail_ready_m"] = matched_m
            it["usable_ready_m"] = usable_m
            it["shortage_m"] = short_m
            o_ready = round(o_ready + usable_m, 2)
            o_short = round(o_short + short_m, 2)
            if fab and fab not in seen_fabrics:
                seen_fabrics.add(fab)
                o_grey = round(o_grey + grey_map.get(fab, 0.0), 2)
        o["avail_ready_m"] = o_ready
        o["shortage_m"] = o_short
        o["grey_avail_m"] = o_grey


def build_factory_stock_ledger(
    conn,
    kind: str = "dye",
    factory: str = "",
    fabric: str = "",
    only_remaining: bool = False,
    year: str = "",
    month: str = "",
):
    """Build anti-retention stock reconciliation ledger for dye houses (染厂) or finishing houses (后整厂)."""
    factory = (factory or "").strip()
    fabric = (fabric or "").strip()

    def _match_period(date_str: str) -> bool:
        d = (date_str or "").strip()
        if year and d[:4] != year:
            return False
        if month and d[5:7] != month.zfill(2):
            return False
        return True

    if kind == "finish":
        all_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT fs.*,
                       dl.lot_no, dl.fabric_name, dl.color, dl.supplier_name, dl.dye_house_name,
                       dl.stock_meters, dl.status AS lot_status,
                       w.name AS warehouse_name, w.type AS warehouse_type, w.partner_name AS wh_partner,
                       (SELECT MAX(step_no) FROM finishing_steps s2 WHERE s2.dye_lot_id = fs.dye_lot_id) AS max_step_no
                FROM finishing_steps fs
                JOIN dye_lots dl ON dl.id = fs.dye_lot_id
                JOIN warehouses w ON w.id = dl.warehouse_id
                ORDER BY fs.send_date ASC, fs.id ASC
                """
            ).fetchall()
        ]
        factories = sorted({(r.get("finish_house_name") or "").strip() for r in all_rows if (r.get("finish_house_name") or "").strip()})
        fabrics = sorted({(r.get("fabric_name") or "").strip() for r in all_rows if (r.get("fabric_name") or "").strip()})

        rows = []
        for r in all_rows:
            fname = (r.get("finish_house_name") or "").strip()
            fab = (r.get("fabric_name") or "").strip()
            if factory and fname != factory:
                continue
            if fabric and fab != fabric:
                continue
            if not _match_period(r.get("send_date") or r.get("complete_date") or ""):
                continue

            is_latest = int(r["step_no"]) == int(r["max_step_no"] or r["step_no"])
            in_this_wh = (
                is_latest
                and r["warehouse_type"] == "后整仓"
                and ((r.get("wh_partner") or "").strip() == fname or fname in (r.get("warehouse_name") or ""))
            )
            rem_m = round(float(r["stock_meters"] or 0), 2) if in_this_wh else 0.0
            in_m = round(float(r["input_meters"] or 0), 2)
            out_m = round(float(r["output_meters"] or 0), 2)
            loss_m = round(float(r["loss_meters"] or 0), 2) if r["status"] == "已完工" else 0.0
            loss_r = round(float(r["loss_rate"] or 0), 1) if r["status"] == "已完工" else 0.0
            taken_m = round(max(0.0, out_m - rem_m), 2) if (r["status"] == "已完工" and out_m > 0) else 0.0

            if r["status"] == "后整中":
                status_label = "后整加工中（未交货）"
            elif rem_m > 0.01:
                status_label = "已完工 · 仍留后整仓"
            elif not is_latest:
                status_label = "已转下道后整"
            elif r["lot_status"] == "已清空":
                status_label = "已售清空"
            else:
                status_label = f"已提走（{r['warehouse_name']}）"

            if only_remaining and rem_m <= 0.01:
                continue

            rows.append(
                {
                    "factory_name": fname,
                    "lot_no": r["lot_no"],
                    "step_no": r["step_no"],
                    "fabric_name": fab,
                    "color": r.get("color") or "",
                    "process_name": r.get("process_name") or "",
                    "send_date": r.get("send_date") or "",
                    "input_meters": in_m,
                    "complete_date": r.get("complete_date") or "",
                    "output_qty": round(float(r.get("output_qty") or 0), 2),
                    "output_unit": r.get("output_unit") or "码",
                    "output_meters": out_m,
                    "loss_meters": loss_m,
                    "loss_rate": loss_r,
                    "taken_meters": taken_m,
                    "remaining_meters": rem_m,
                    "status_label": status_label,
                    "roll_details": (r.get("roll_details") or "").strip(),
                    "is_in_progress": r["status"] == "后整中",
                }
            )

        tot_in = round(sum(x["input_meters"] for x in rows), 2)
        tot_out = round(sum(x["output_meters"] for x in rows), 2)
        tot_loss = round(sum(x["loss_meters"] for x in rows), 2)
        done_in = round(sum(x["input_meters"] for x in rows if not x["is_in_progress"]), 2)
        avg_loss_rate = round(tot_loss / done_in * 100, 1) if done_in > 0 else 0.0
        tot_taken = round(sum(x["taken_meters"] for x in rows), 2)
        tot_rem = round(sum(x["remaining_meters"] for x in rows), 2)
        return {
            "type": "finish",
            "factory": factory,
            "fabric": fabric,
            "only_remaining": only_remaining,
            "factories": factories,
            "fabrics": fabrics,
            "rows": rows,
            "summary": {
                "row_count": len(rows),
                "remaining_count": sum(1 for x in rows if x["remaining_meters"] > 0.01),
                "in_progress_count": sum(1 for x in rows if x["is_in_progress"]),
                "total_input_meters": tot_in,
                "total_output_meters": tot_out,
                "total_loss_meters": tot_loss,
                "avg_loss_rate": avg_loss_rate,
                "total_taken_meters": tot_taken,
                "total_remaining_meters": tot_rem,
                "total_remaining_yards": round(tot_rem / YARD_TO_METER, 2),
            },
        }

    # Default: kind == "dye" (染厂存布对账明细表 — matches user's Excel template!)
    dye_lots = [
        dict(r)
        for r in conn.execute(
            """
            SELECT dl.*, w.name AS warehouse_name, w.type AS warehouse_type, w.partner_name AS wh_partner,
                   gp.date AS gp_date, gp.bill_no AS gp_bill_no
            FROM dye_lots dl
            JOIN warehouses w ON w.id = dl.warehouse_id
            LEFT JOIN grey_purchases gp ON gp.id = dl.grey_purchase_id
            WHERE dl.dye_house_name != ''
            ORDER BY dl.throw_date ASC, dl.id ASC
            """
        ).fetchall()
    ]
    # Also include any un-thrown grey purchases physically placed in a dye-house warehouse
    dye_wh_greys = [
        dict(r)
        for r in conn.execute(
            """
            SELECT gp.*, w.name AS warehouse_name, w.partner_name AS wh_partner
            FROM grey_purchases gp
            JOIN warehouses w ON w.id = gp.warehouse_id
            WHERE gp.category = '白坯' AND w.type = '染厂仓' AND (gp.meters - gp.used_meters) > 0.01
            ORDER BY gp.date ASC, gp.id ASC
            """
        ).fetchall()
    ]

    all_factories = sorted(
        {
            (r.get("dye_house_name") or "").strip()
            for r in dye_lots
            if (r.get("dye_house_name") or "").strip()
        }
        | {
            (r.get("wh_partner") or r.get("warehouse_name") or "").strip()
            for r in dye_wh_greys
            if (r.get("wh_partner") or r.get("warehouse_name") or "").strip()
        }
    )
    all_fabrics = sorted(
        {(r.get("fabric_name") or "").strip() for r in dye_lots if (r.get("fabric_name") or "").strip()}
        | {(r.get("fabric_name") or "").strip() for r in dye_wh_greys if (r.get("fabric_name") or "").strip()}
    )

    rows = []
    for g in dye_wh_greys:
        fname = (g.get("wh_partner") or g.get("warehouse_name") or "").strip()
        fab = (g.get("fabric_name") or "").strip()
        if factory and fname != factory:
            continue
        if fabric and fab != fabric:
            continue
        if not _match_period(g.get("date") or ""):
            continue
        rem_m = round(float(g["meters"] or 0) - float(g["used_meters"] or 0), 2)
        if only_remaining and rem_m <= 0.01:
            continue
        rows.append(
            {
                "factory_name": fname,
                "lot_no": g["bill_no"],
                "fabric_name": fab,
                "color": "白坯",
                "supplier_name": g.get("supplier_name") or "",
                "in_date": g.get("date") or "",
                "in_meters": round(float(g["meters"] or 0), 2),
                "throw_date": "",
                "throw_meters": round(float(g["used_meters"] or 0), 2),
                "output_meters": 0.0,
                "loss_meters": 0.0,
                "loss_rate": 0.0,
                "out_meters": 0.0,
                "remaining_meters": rem_m,
                "status_label": "白坯留染厂仓（未投坯）",
                "is_unthrown_grey": True,
            }
        )

    for dl in dye_lots:
        fname = (dl.get("dye_house_name") or "").strip()
        fab = (dl.get("fabric_name") or "").strip()
        if factory and fname != factory:
            continue
        if fabric and fab != fabric:
            continue
        if not _match_period(dl.get("throw_date") or dl.get("gp_date") or ""):
            continue

        in_this_wh = dl["warehouse_type"] == "染厂仓" and (
            (dl.get("wh_partner") or "").strip() == fname or fname in (dl.get("warehouse_name") or "")
        )
        rem_m = round(float(dl["stock_meters"] or 0), 2) if in_this_wh else 0.0
        grey_m = round(float(dl["grey_meters"] or 0), 2)
        fin_m = round(float(dl["finished_meters"] or 0), 2)
        loss_m = round(float(dl["loss_meters"] or 0), 2) if fin_m > 0 else 0.0
        loss_r = round(float(dl["loss_rate"] or 0), 1) if fin_m > 0 else 0.0
        out_m = round(max(0.0, fin_m - rem_m), 2) if fin_m > 0 else 0.0

        if rem_m > 0.01 and dl["status"] == "在制":
            status_label = "染色中（未出仓）"
        elif rem_m > 0.01:
            status_label = "已完工 · 仍留染厂仓"
        elif dl["warehouse_type"] == "后整仓":
            status_label = f"已转后整（{dl['warehouse_name']}）"
        elif dl["status"] == "已清空":
            status_label = "已售清空"
        else:
            status_label = f"已出仓（{dl['warehouse_name']}）"

        if only_remaining and rem_m <= 0.01:
            continue

        rows.append(
            {
                "factory_name": fname,
                "lot_no": dl["lot_no"],
                "fabric_name": fab,
                "color": dl.get("color") or "",
                "supplier_name": dl.get("supplier_name") or "",
                "in_date": dl.get("gp_date") or dl.get("throw_date") or "",
                "in_meters": grey_m,
                "throw_date": dl.get("throw_date") or "",
                "throw_meters": grey_m,
                "output_meters": fin_m,
                "loss_meters": loss_m,
                "loss_rate": loss_r,
                "out_meters": out_m,
                "remaining_meters": rem_m,
                "status_label": status_label,
                "is_unthrown_grey": False,
            }
        )

    tot_in = round(sum(x["in_meters"] for x in rows), 2)
    tot_throw = round(sum(x["throw_meters"] for x in rows), 2)
    tot_fin = round(sum(x["output_meters"] for x in rows), 2)
    tot_out = round(sum(x["out_meters"] for x in rows), 2)
    tot_rem = round(sum(x["remaining_meters"] for x in rows), 2)
    return {
        "type": "dye",
        "factory": factory,
        "fabric": fabric,
        "only_remaining": only_remaining,
        "factories": all_factories,
        "fabrics": all_fabrics,
        "rows": rows,
        "summary": {
            "row_count": len(rows),
            "remaining_count": sum(1 for x in rows if x["remaining_meters"] > 0.01),
            "total_in_meters": tot_in,
            "total_throw_meters": tot_throw,
            "total_output_meters": tot_fin,
            "total_out_meters": tot_out,
            "total_remaining_meters": tot_rem,
            "total_remaining_yards": round(tot_rem / YARD_TO_METER, 2),
        },
    }


def period_filter(date_col: str, year: str, month: str):
    clauses = []
    params = []
    if year:
        clauses.append(f"substr({date_col}, 1, 4) = ?")
        params.append(year)
    if month:
        clauses.append(f"substr({date_col}, 6, 2) = ?")
        params.append(month.zfill(2))
    return (" AND " + " AND ".join(clauses)) if clauses else "", params


def calc_commission(conn, salesperson_name: str, amount: float, gross_profit: float) -> float:
    if not salesperson_name:
        return 0.0
    sp = conn.execute(
        "SELECT commission_type, commission_rate FROM salespersons WHERE name = ?",
        (salesperson_name,),
    ).fetchone()
    if not sp:
        return 0.0
    rate = float(sp["commission_rate"] or 0) / 100.0
    if sp["commission_type"] == "按销售额":
        return round(amount * rate, 2)
    return round(max(0.0, gross_profit) * rate, 2)


def build_customer_reconciliation(conn, year="", month="", mode="ledger", salesperson=""):
    # Collect all customers from partners, sales_orders, payments, adjustments
    names = set()
    p_meta = {}
    for r in conn.execute("SELECT * FROM partners WHERE category = 'customer'").fetchall():
        names.add(r["name"])
        p_meta[r["name"]] = dict(r)
    for r in conn.execute("SELECT DISTINCT customer_name FROM sales_orders WHERE status = '已出库'").fetchall():
        names.add(r["customer_name"])
    for r in conn.execute("SELECT DISTINCT partner_name FROM payments WHERE direction = 'in'").fetchall():
        names.add(r["partner_name"])
    for r in conn.execute("SELECT DISTINCT partner_name FROM adjustments WHERE partner_category = 'customer'").fetchall():
        names.add(r["partner_name"])

    rows = []
    if mode == "monthly" and year and month:
        ym = f"{year}-{month.zfill(2)}"
        start_date = f"{ym}-01"
        for name in sorted(names):
            meta = p_meta.get(name, {})
            sp = meta.get("default_salesperson", "")
            if salesperson and sp != salesperson:
                continue

            open_sales = conn.execute(
                "SELECT COALESCE(SUM(total_amount),0) FROM sales_orders WHERE customer_name=? AND status='已出库' AND date < ?",
                (name, start_date),
            ).fetchone()[0]
            open_adj = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM adjustments WHERE partner_name=? AND partner_category='customer' AND date < ?",
                (name, start_date),
            ).fetchone()[0]
            open_pay = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM payments WHERE partner_name=? AND direction='in' AND date < ?",
                (name, start_date),
            ).fetchone()[0]
            opening = round(open_sales + open_adj - open_pay, 2)

            cur_sales = conn.execute(
                "SELECT COALESCE(SUM(total_amount),0), COUNT(*) FROM sales_orders WHERE customer_name=? AND status='已出库' AND substr(date,1,7)=?",
                (name, ym),
            ).fetchone()
            cur_adj = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM adjustments WHERE partner_name=? AND partner_category='customer' AND substr(date,1,7)=?",
                (name, ym),
            ).fetchone()[0]
            cur_pay = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM payments WHERE partner_name=? AND direction='in' AND substr(date,1,7)=?",
                (name, ym),
            ).fetchone()[0]
            pend_row = conn.execute(
                "SELECT COALESCE(SUM(total_amount),0), COUNT(*) FROM sales_orders WHERE customer_name=? AND status='待发货'",
                (name,),
            ).fetchone()
            ending = round(opening + cur_sales[0] + cur_adj - cur_pay, 2)
            rows.append(
                {
                    "partner_name": name,
                    "sub_type": meta.get("sub_type", "公司"),
                    "salesperson": sp,
                    "opening": opening,
                    "current_amount": round(cur_sales[0], 2),
                    "current_paid": round(cur_pay, 2),
                    "current_adj": round(cur_adj, 2),
                    "ending": ending,
                    "order_count": cur_sales[1],
                    "pending_amount": round(pend_row[0], 2),
                    "pending_count": pend_row[1],
                }
            )
        rows.sort(key=lambda x: (-abs(x["ending"]), -abs(x["current_amount"])))
        return rows

    # Ledger (cumulative or period-filtered)
    pf_s, pp_s = period_filter("date", year, month)
    for name in sorted(names):
        meta = p_meta.get(name, {})
        sp = meta.get("default_salesperson", "")
        if salesperson and sp != salesperson:
            continue
        s_row = conn.execute(
            f"SELECT COALESCE(SUM(total_amount),0), COUNT(*), MAX(date) FROM sales_orders WHERE customer_name=? AND status='已出库'{pf_s}",
            [name] + pp_s,
        ).fetchone()
        adj_amt = conn.execute(
            f"SELECT COALESCE(SUM(amount),0) FROM adjustments WHERE partner_name=? AND partner_category='customer'{pf_s}",
            [name] + pp_s,
        ).fetchone()[0]
        pay_amt = conn.execute(
            f"SELECT COALESCE(SUM(amount),0) FROM payments WHERE partner_name=? AND direction='in'{pf_s}",
            [name] + pp_s,
        ).fetchone()[0]
        pend_row = conn.execute(
            "SELECT COALESCE(SUM(total_amount),0), COUNT(*) FROM sales_orders WHERE customer_name=? AND status='待发货'",
            (name,),
        ).fetchone()
        total_recv = round(s_row[0] + adj_amt, 2)
        paid = round(pay_amt, 2)
        unpaid = round(total_recv - paid, 2)
        rows.append(
            {
                "partner_name": name,
                "sub_type": meta.get("sub_type", "公司"),
                "salesperson": sp,
                "total_amount": total_recv,
                "paid_amount": paid,
                "unpaid_amount": unpaid,
                "order_count": s_row[1],
                "latest_date": s_row[2] or "",
                "pending_amount": round(pend_row[0], 2),
                "pending_count": pend_row[1],
            }
        )
    rows.sort(key=lambda x: (-abs(x["unpaid_amount"]), -abs(x["total_amount"])))
    return rows


def build_payable_reconciliation(conn, year="", month="", mode="ledger", sub_filter=""):
    # Collect all suppliers & processors (dye houses / finishing houses)
    p_meta = {}
    for r in conn.execute("SELECT * FROM partners WHERE category IN ('supplier','processor')").fetchall():
        p_meta[r["name"]] = dict(r)

    names = set(p_meta.keys())
    for r in conn.execute("SELECT DISTINCT supplier_name FROM grey_purchases WHERE supplier_name != ''").fetchall():
        names.add(r[0])
    for r in conn.execute("SELECT DISTINCT dye_house_name FROM dye_lots WHERE dye_house_name != ''").fetchall():
        names.add(r[0])
    for r in conn.execute("SELECT DISTINCT finish_house_name FROM finishing_steps WHERE finish_house_name != ''").fetchall():
        names.add(r[0])
    for r in conn.execute("SELECT DISTINCT partner_name FROM payments WHERE direction='out'").fetchall():
        names.add(r[0])
    for r in conn.execute("SELECT DISTINCT partner_name FROM adjustments WHERE partner_category IN ('supplier','processor')").fetchall():
        names.add(r[0])

    def calc_payable_in_range(name: str, where_gp="", p_gp=None, where_dl_dye="", p_dye=None, where_dl_fin="", p_fin=None, where_adj="", p_adj=None, where_pay="", p_pay=None):
        p_gp = p_gp or []
        p_dye = p_dye or []
        p_fin = p_fin or []
        p_adj = p_adj or []
        p_pay = p_pay or []
        gp = conn.execute(
            f"SELECT COALESCE(SUM(amount),0), COUNT(*), MAX(date) FROM grey_purchases WHERE supplier_name=?{where_gp}",
            [name] + p_gp,
        ).fetchone()
        dye = conn.execute(
            f"SELECT COALESCE(SUM(dye_fee + dye_extra_fee),0), COUNT(*), MAX(COALESCE(NULLIF(dye_finish_date,''), throw_date)) FROM dye_lots WHERE dye_house_name=? AND (dye_fee != 0 OR dye_extra_fee != 0){where_dl_dye}",
            [name] + p_dye,
        ).fetchone()
        fin = conn.execute(
            f"SELECT COALESCE(SUM(fee),0), COUNT(*), MAX(COALESCE(NULLIF(complete_date,''), send_date)) FROM finishing_steps WHERE finish_house_name=? AND fee != 0{where_dl_fin}",
            [name] + p_fin,
        ).fetchone()
        adj = conn.execute(
            f"SELECT COALESCE(SUM(amount),0) FROM adjustments WHERE partner_name=? AND partner_category IN ('supplier','processor'){where_adj}",
            [name] + p_adj,
        ).fetchone()[0]
        pay = conn.execute(
            f"SELECT COALESCE(SUM(amount),0) FROM payments WHERE partner_name=? AND direction='out'{where_pay}",
            [name] + p_pay,
        ).fetchone()[0]
        latest = max(gp[2] or "", dye[2] or "", fin[2] or "")
        return (
            round(gp[0] + dye[0] + fin[0], 2),
            round(adj, 2),
            round(pay, 2),
            int(gp[1] + dye[1] + fin[1]),
            latest,
        )

    rows = []
    for name in sorted(names):
        meta = p_meta.get(name, {})
        cat = meta.get("category", "supplier")
        sub = meta.get("sub_type", "白坯")
        if sub_filter:
            if sub_filter == "supplier" and cat != "supplier":
                continue
            if sub_filter == "processor" and cat != "processor":
                continue
            if sub_filter in ("白坯", "色布", "染厂", "后整") and sub != sub_filter:
                continue

        if mode == "monthly" and year and month:
            ym = f"{year}-{month.zfill(2)}"
            start = f"{ym}-01"
            o_amt, o_adj, o_pay, _, _ = calc_payable_in_range(
                name,
                " AND date < ?", [start],
                " AND COALESCE(NULLIF(dye_finish_date,''), throw_date) < ?", [start],
                " AND COALESCE(NULLIF(complete_date,''), send_date) < ?", [start],
                " AND date < ?", [start],
                " AND date < ?", [start],
            )
            opening = round(o_amt + o_adj - o_pay, 2)
            c_amt, c_adj, c_pay, c_cnt, latest = calc_payable_in_range(
                name,
                " AND substr(date,1,7)=?", [ym],
                " AND substr(COALESCE(NULLIF(dye_finish_date,''), throw_date),1,7)=?", [ym],
                " AND substr(COALESCE(NULLIF(complete_date,''), send_date),1,7)=?", [ym],
                " AND substr(date,1,7)=?", [ym],
                " AND substr(date,1,7)=?", [ym],
            )
            ending = round(opening + c_amt + c_adj - c_pay, 2)
            rows.append(
                {
                    "partner_name": name,
                    "category": cat,
                    "sub_type": sub,
                    "opening": opening,
                    "current_amount": c_amt,
                    "current_paid": c_pay,
                    "current_adj": c_adj,
                    "ending": ending,
                    "order_count": c_cnt,
                    "latest_date": latest,
                }
            )
        else:
            w_gp, p_gp = period_filter("date", year, month)
            w_dye, p_dye = period_filter("COALESCE(NULLIF(dye_finish_date,''), throw_date)", year, month)
            w_fin, p_fin = period_filter("COALESCE(NULLIF(complete_date,''), send_date)", year, month)
            w_adj, p_adj = period_filter("date", year, month)
            w_pay, p_pay = period_filter("date", year, month)
            amt, adj, pay, cnt, latest = calc_payable_in_range(
                name, w_gp, p_gp, w_dye, p_dye, w_fin, p_fin, w_adj, p_adj, w_pay, p_pay
            )
            total_payable = round(amt + adj, 2)
            unpaid = round(total_payable - pay, 2)
            rows.append(
                {
                    "partner_name": name,
                    "category": cat,
                    "sub_type": sub,
                    "total_amount": total_payable,
                    "paid_amount": pay,
                    "unpaid_amount": unpaid,
                    "order_count": cnt,
                    "latest_date": latest,
                }
            )

    if mode == "monthly" and year and month:
        rows.sort(key=lambda x: (-abs(x["ending"]), -abs(x["current_amount"])))
    else:
        rows.sort(key=lambda x: (-abs(x["unpaid_amount"]), -abs(x["total_amount"])))
    return rows


def build_partner_statement(conn, partner_name: str, partner_type: str, year="", month=""):
    # partner_type: customer | payable
    entries = []
    opening = 0.0
    start_date = f"{year}-{month.zfill(2)}-01" if (year and month) else (f"{year}-01-01" if year else "")

    if partner_type == "customer":
        if start_date:
            s0 = conn.execute(
                "SELECT COALESCE(SUM(total_amount),0) FROM sales_orders WHERE customer_name=? AND status='已出库' AND date < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            a0 = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM adjustments WHERE partner_name=? AND partner_category='customer' AND date < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            p0 = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM payments WHERE partner_name=? AND direction='in' AND date < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            opening = round(s0 + a0 - p0, 2)

        pf, pp = period_filter("so.date", year, month)
        for r in conn.execute(
            f"""
            SELECT so.date, so.bill_no, si.fabric_name, si.color, si.lot_no,
                   si.rolls, si.quantity, si.unit, si.unit_price, si.amount, so.notes
            FROM sales_items si
            JOIN sales_orders so ON so.id = si.order_id
            WHERE so.customer_name = ? AND so.status = '已出库'{pf}
            ORDER BY so.date ASC, so.id ASC, si.id ASC
            """,
            [partner_name] + pp,
        ).fetchall():
            entries.append(
                {
                    "date": r["date"],
                    "bill_no": r["bill_no"],
                    "fabric_name": r["fabric_name"],
                    "color": r["color"] or "",
                    "lot_no": r["lot_no"] or "",
                    "rolls": r["rolls"],
                    "quantity": r["quantity"],
                    "unit": r["unit"],
                    "unit_price": r["unit_price"],
                    "debit": round(r["amount"], 2),
                    "credit": 0.0,
                    "notes": r["notes"] or "",
                    "kind": "销售",
                }
            )
        pf_a, pp_a = period_filter("date", year, month)
        for r in conn.execute(
            f"SELECT id, date, reason, amount, notes FROM adjustments WHERE partner_name=? AND partner_category='customer'{pf_a} ORDER BY date ASC",
            [partner_name] + pp_a,
        ).fetchall():
            entries.append(
                {
                    "id": r["id"],
                    "date": r["date"],
                    "bill_no": f"调账-{r['reason']}",
                    "fabric_name": r["reason"],
                    "color": "",
                    "lot_no": "",
                    "rolls": 0,
                    "quantity": 0,
                    "unit": "",
                    "unit_price": 0,
                    "debit": round(r["amount"], 2),
                    "credit": 0.0,
                    "notes": r["notes"] or "",
                    "kind": "调账",
                }
            )
        for r in conn.execute(
            f"SELECT id, date, bill_no, account_name, amount, notes FROM payments WHERE partner_name=? AND direction='in'{pf_a} ORDER BY date ASC",
            [partner_name] + pp_a,
        ).fetchall():
            entries.append(
                {
                    "id": r["id"],
                    "date": r["date"],
                    "bill_no": r["bill_no"],
                    "fabric_name": f"收款({r['account_name']})",
                    "color": "",
                    "lot_no": "",
                    "rolls": 0,
                    "quantity": 0,
                    "unit": "",
                    "unit_price": 0,
                    "debit": 0.0,
                    "credit": round(r["amount"], 2),
                    "notes": r["notes"] or "",
                    "kind": "收款",
                }
            )
    else:
        if start_date:
            gp0 = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM grey_purchases WHERE supplier_name=? AND date < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            dye0 = conn.execute(
                "SELECT COALESCE(SUM(dye_fee+dye_extra_fee),0) FROM dye_lots WHERE dye_house_name=? AND COALESCE(NULLIF(dye_finish_date,''),throw_date) < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            fin0 = conn.execute(
                "SELECT COALESCE(SUM(fee),0) FROM finishing_steps WHERE finish_house_name=? AND COALESCE(NULLIF(complete_date,''),send_date) < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            adj0 = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM adjustments WHERE partner_name=? AND partner_category IN ('supplier','processor') AND date < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            pay0 = conn.execute(
                "SELECT COALESCE(SUM(amount),0) FROM payments WHERE partner_name=? AND direction='out' AND date < ?",
                (partner_name, start_date),
            ).fetchone()[0]
            opening = round(gp0 + dye0 + fin0 + adj0 - pay0, 2)

        pf_g, pp_g = period_filter("date", year, month)
        for r in conn.execute(
            f"SELECT * FROM grey_purchases WHERE supplier_name=?{pf_g} ORDER BY date ASC",
            [partner_name] + pp_g,
        ).fetchall():
            entries.append(
                {
                    "date": r["date"],
                    "bill_no": r["bill_no"],
                    "fabric_name": f"{r['fabric_name']}({r['category']})",
                    "color": "",
                    "lot_no": "",
                    "rolls": r["rolls"],
                    "quantity": r["quantity"],
                    "unit": r["unit"],
                    "unit_price": r["unit_price"],
                    "debit": round(r["amount"], 2),
                    "credit": 0.0,
                    "notes": r["notes"] or "",
                    "kind": "采购",
                }
            )

        pf_d, pp_d = period_filter("COALESCE(NULLIF(dye_finish_date,''),throw_date)", year, month)
        for r in conn.execute(
            f"SELECT * FROM dye_lots WHERE dye_house_name=? AND (dye_fee != 0 OR dye_extra_fee != 0){pf_d} ORDER BY throw_date ASC",
            [partner_name] + pp_d,
        ).fetchall():
            d_date = r["dye_finish_date"] or r["throw_date"]
            entries.append(
                {
                    "date": d_date,
                    "bill_no": r["lot_no"],
                    "fabric_name": r["fabric_name"],
                    "color": r["color"] or "",
                    "lot_no": r["lot_no"],
                    "rolls": r["finished_rolls"] or r["grey_rolls"],
                    "quantity": r["finished_meters"] or r["grey_meters"],
                    "unit": "米",
                    "unit_price": r["dye_unit_price"],
                    "debit": round(r["dye_fee"] + r["dye_extra_fee"], 2),
                    "credit": 0.0,
                    "notes": f"染费 {r['dye_process']}" + (f" (含包缸/杂费{r['dye_extra_fee']})" if r["dye_extra_fee"] else ""),
                    "kind": "染费",
                }
            )

        pf_f, pp_f = period_filter("COALESCE(NULLIF(fs.complete_date,''),fs.send_date)", year, month)
        for r in conn.execute(
            f"""
            SELECT fs.*, dl.lot_no, dl.fabric_name, dl.color, dl.finished_rolls, dl.grey_rolls
            FROM finishing_steps fs
            JOIN dye_lots dl ON dl.id = fs.dye_lot_id
            WHERE fs.finish_house_name=? AND fs.fee != 0{pf_f}
            ORDER BY COALESCE(NULLIF(fs.complete_date,''),fs.send_date) ASC, fs.id ASC
            """,
            [partner_name] + pp_f,
        ).fetchall():
            f_date = r["complete_date"] or r["send_date"]
            entries.append(
                {
                    "date": f_date,
                    "bill_no": r["lot_no"],
                    "fabric_name": r["fabric_name"],
                    "color": r["color"] or "",
                    "lot_no": r["lot_no"],
                    "rolls": r["finished_rolls"] or r["grey_rolls"],
                    "quantity": r["output_qty"],
                    "unit": r["output_unit"],
                    "unit_price": r["unit_price"],
                    "debit": round(r["fee"], 2),
                    "credit": 0.0,
                    "notes": f"第{r['step_no']}道后整 {r['process_name']}",
                    "kind": "后整费",
                }
            )

        for r in conn.execute(
            f"SELECT id, date, reason, amount, notes FROM adjustments WHERE partner_name=? AND partner_category IN ('supplier','processor'){pf_g} ORDER BY date ASC",
            [partner_name] + pp_g,
        ).fetchall():
            entries.append(
                {
                    "id": r["id"],
                    "date": r["date"],
                    "bill_no": f"调账-{r['reason']}",
                    "fabric_name": r["reason"],
                    "color": "",
                    "lot_no": "",
                    "rolls": 0,
                    "quantity": 0,
                    "unit": "",
                    "unit_price": 0,
                    "debit": round(r["amount"], 2),
                    "credit": 0.0,
                    "notes": r["notes"] or "",
                    "kind": "调账",
                }
            )

        for r in conn.execute(
            f"SELECT id, date, bill_no, account_name, amount, notes FROM payments WHERE partner_name=? AND direction='out'{pf_g} ORDER BY date ASC",
            [partner_name] + pp_g,
        ).fetchall():
            entries.append(
                {
                    "id": r["id"],
                    "date": r["date"],
                    "bill_no": r["bill_no"],
                    "fabric_name": f"付款({r['account_name']})",
                    "color": "",
                    "lot_no": "",
                    "rolls": 0,
                    "quantity": 0,
                    "unit": "",
                    "unit_price": 0,
                    "debit": 0.0,
                    "credit": round(r["amount"], 2),
                    "notes": r["notes"] or "",
                    "kind": "付款",
                }
            )

    entries.sort(key=lambda x: x["date"])
    running = opening
    total_debit = 0.0
    total_credit = 0.0
    for e in entries:
        total_debit += e["debit"]
        total_credit += e["credit"]
        running = round(running + e["debit"] - e["credit"], 2)
        e["balance"] = running

    return {
        "partner_name": partner_name,
        "partner_type": partner_type,
        "opening_balance": opening,
        "total_debit": round(total_debit, 2),
        "total_credit": round(total_credit, 2),
        "ending_balance": round(running, 2),
        "entries": entries,
    }


ALERTS_THRESHOLDS = {
    "dye_loss_rate_pct": 20.0,
    "dye_overdue_days": 14,
    "grey_low_stock_meters": 500.0,
    "finished_low_stock_meters": 300.0,
    "stagnant_stock_days": 90,
    "reconciliation_top_n": 3,
}


def _days_since(date_str: str, ref_date) -> int:
    raw = str(date_str or "").strip()[:10]
    if len(raw) < 10:
        return 0
    try:
        d = datetime.strptime(raw, "%Y-%m-%d").date()
        return max(0, (ref_date - d).days)
    except ValueError:
        return 0


def build_alerts_summary(conn):
    """Read-only aggregation of dye-lot, reconciliation, and inventory/shortage alerts."""
    today_date = datetime.now().date()
    t = ALERTS_THRESHOLDS
    sev_rank = {"high": 3, "medium": 2, "low": 1}

    # 1. Dye lot alerts (high loss / marked issue / overdue in-production)
    all_lots = [
        dict(r)
        for r in conn.execute(
            """
            SELECT dl.id, dl.lot_no, dl.fabric_name, dl.color, dl.dye_house_name,
                   dl.throw_date, dl.dye_finish_date, dl.finish_date,
                   dl.grey_meters, dl.finished_meters, dl.finish_output_meters,
                   dl.sold_meters, dl.stock_meters, dl.loss_rate, dl.finish_loss_rate,
                   dl.claim_amount, dl.status, dl.is_issue, dl.issue_note,
                   COALESCE(w.name, '') AS warehouse_name, COALESCE(w.type, '') AS warehouse_type
            FROM dye_lots dl
            LEFT JOIN warehouses w ON w.id = dl.warehouse_id
            ORDER BY dl.id DESC
            """
        ).fetchall()
    ]
    unfinished_fs_map = {
        r["dye_lot_id"]: (r["latest_send_date"] or "")
        for r in conn.execute(
            """
            SELECT dye_lot_id, MAX(send_date) AS latest_send_date
            FROM finishing_steps
            WHERE status = '后整中'
            GROUP BY dye_lot_id
            """
        ).fetchall()
    }

    dye_items = []
    high_loss_count = 0
    overdue_count = 0
    marked_issue_count = 0

    for dl in all_lots:
        fin_m = round(float(dl.get("finished_meters") or 0), 2)
        grey_m = round(float(dl.get("grey_meters") or 0), 2)
        loss_rate = round(float(dl.get("loss_rate") or 0), 1)
        claim_amount = round(float(dl.get("claim_amount") or 0), 2)
        is_issue = int(dl.get("is_issue") or 0)
        status = (dl.get("status") or "").strip()

        is_high_loss = loss_rate >= t["dye_loss_rate_pct"] and claim_amount <= 0.01
        is_marked_issue = is_issue == 1
        overdue_days = 0
        is_overdue = False
        if status in ("在制", "后整中"):
            ref_str = (unfinished_fs_map.get(dl["id"]) or dl.get("throw_date")) if status == "后整中" else dl.get("throw_date")
            days = _days_since(ref_str, today_date)
            if days >= t["dye_overdue_days"]:
                is_overdue = True
                overdue_days = days

        if not (is_high_loss or is_marked_issue or is_overdue):
            continue

        reasons = []
        if is_high_loss:
            high_loss_count += 1
            reasons.append(f"染色损耗率 {loss_rate:.1f}%（≥{t['dye_loss_rate_pct']:.0f}%）待理赔")
        if is_marked_issue:
            marked_issue_count += 1
            note = (dl.get("issue_note") or "").strip()
            reasons.append(f"异常标记：{note}" if note else "已标记异常缸号")
        if is_overdue:
            overdue_count += 1
            reasons.append(f"{status}已超 {overdue_days} 天未完工")

        if is_high_loss:
            alert_type = "high_loss"
            target_route = "dye-lots"
            target_filter = {"lotStatus": "__overloss__"}
        elif is_marked_issue:
            alert_type = "marked_issue"
            target_route = "dye-lots"
            target_filter = {"lotStatus": ""}
        else:
            alert_type = "overdue"
            if status == "后整中":
                target_route = "finish-lots"
                target_filter = {}
            else:
                target_route = "dye-lots"
                target_filter = {"lotStatus": "在制"}

        severity = "high" if (is_high_loss or is_marked_issue or overdue_days >= 30) else "medium"
        dye_items.append(
            {
                "id": int(dl["id"]),
                "lot_no": dl.get("lot_no") or "",
                "fabric_name": dl.get("fabric_name") or "",
                "color": dl.get("color") or "",
                "dye_house_name": dl.get("dye_house_name") or "",
                "warehouse_name": dl.get("warehouse_name") or "",
                "status": status,
                "alert_type": alert_type,
                "severity": severity,
                "loss_rate": loss_rate,
                "overdue_days": int(overdue_days),
                "throw_date": dl.get("throw_date") or "",
                "grey_meters": grey_m,
                "finished_meters": fin_m,
                "reason": "；".join(reasons),
                "reasons": reasons,
                "target_route": target_route,
                "target_filter": target_filter,
            }
        )

    dye_items.sort(key=lambda x: (-sev_rank[x["severity"]], -x["loss_rate"], -x["overdue_days"], -x["id"]))

    # 2. Reconciliation alerts (reuse existing reconciliation builders, top 3 receivable & payable)
    top_n = t["reconciliation_top_n"]
    cust_recon = build_customer_reconciliation(conn)
    pay_recon = build_payable_reconciliation(conn)

    unpaid_cust = [c for c in cust_recon if float(c.get("unpaid_amount") or 0) > 0.01]
    unpaid_cust.sort(key=lambda x: (-float(x["unpaid_amount"]), x.get("partner_name") or ""))
    unpaid_pay = [p for p in pay_recon if float(p.get("unpaid_amount") or 0) > 0.01]
    unpaid_pay.sort(key=lambda x: (-float(x["unpaid_amount"]), x.get("partner_name") or ""))

    top_receivables = [
        {
            "partner_name": c.get("partner_name") or "",
            "partner_type": "customer",
            "category": "customer",
            "sub_type": c.get("sub_type") or "公司",
            "salesperson": c.get("salesperson") or "",
            "unpaid_amount": round(float(c.get("unpaid_amount") or 0), 2),
            "total_amount": round(float(c.get("total_amount") or 0), 2),
            "paid_amount": round(float(c.get("paid_amount") or 0), 2),
            "order_count": int(c.get("order_count") or 0),
            "latest_date": c.get("latest_date") or "",
            "target_route": "recon-customers",
            "target_filter": {"partner_name": c.get("partner_name") or "", "partner_type": "customer"},
        }
        for c in unpaid_cust[:top_n]
    ]
    top_payables = [
        {
            "partner_name": p.get("partner_name") or "",
            "partner_type": "payable",
            "category": p.get("category") or "supplier",
            "sub_type": p.get("sub_type") or "白坯",
            "unpaid_amount": round(float(p.get("unpaid_amount") or 0), 2),
            "total_amount": round(float(p.get("total_amount") or 0), 2),
            "paid_amount": round(float(p.get("paid_amount") or 0), 2),
            "order_count": int(p.get("order_count") or 0),
            "latest_date": p.get("latest_date") or "",
            "target_route": "recon-payables",
            "target_filter": {"partner_name": p.get("partner_name") or "", "partner_type": "payable"},
        }
        for p in unpaid_pay[:top_n]
    ]

    receivable_count = len(unpaid_cust)
    receivable_total = round(sum(float(c["unpaid_amount"]) for c in unpaid_cust), 2)
    payable_count = len(unpaid_pay)
    payable_total = round(sum(float(p["unpaid_amount"]) for p in unpaid_pay), 2)
    recon_count = receivable_count + payable_count

    # 3. Inventory & shortage alerts (negative stock / pending shortage / low stock / stagnant stock)
    grey_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT gp.id, gp.bill_no, gp.date, gp.fabric_name, gp.supplier_name,
                   gp.meters, gp.used_meters, gp.unit_price, gp.warehouse_id,
                   COALESCE(w.name, '') AS warehouse_name, COALESCE(w.type, '') AS warehouse_type
            FROM grey_purchases gp
            LEFT JOIN warehouses w ON w.id = gp.warehouse_id
            WHERE gp.category = '白坯'
            ORDER BY gp.date ASC, gp.id ASC
            """
        ).fetchall()
    ]

    inv_items = []
    neg_grey_ids = set()
    neg_lot_ids = set()
    handled_lot_ids = set()
    low_grey_fabrics = set()

    # 3a. Negative stock / over-allocation
    grey_by_fabric = {}
    for gp in grey_rows:
        rem = round(float(gp.get("meters") or 0) - float(gp.get("used_meters") or 0), 2)
        gp["_rem"] = rem
        fn = (gp.get("fabric_name") or "").strip()
        if rem < -0.01:
            neg_grey_ids.add(gp["id"])
            age_days = _days_since(gp.get("date"), today_date)
            reason = f"白坯超领负库存 {rem} 米"
            inv_items.append(
                {
                    "id": int(gp["id"]),
                    "ref_no": gp.get("bill_no") or "",
                    "item_type": "白坯",
                    "fabric_name": fn,
                    "color": "",
                    "warehouse_name": gp.get("warehouse_name") or "",
                    "alert_type": "negative_stock",
                    "severity": "high",
                    "stock_meters": rem,
                    "shortage_meters": round(abs(rem), 2),
                    "age_days": int(age_days),
                    "reason": reason,
                    "reasons": [reason],
                    "target_route": "grey-stock",
                    "target_filter": {},
                }
            )
        if fn:
            grp = grey_by_fabric.setdefault(fn, {"total_rem": 0.0, "active_batches": [], "has_neg": False})
            grp["total_rem"] = round(grp["total_rem"] + rem, 2)
            if rem > 0.01:
                grp["active_batches"].append(gp)
            elif rem < -0.01:
                grp["has_neg"] = True

    for dl in all_lots:
        stock_m = round(float(dl.get("stock_meters") or 0), 2)
        sold_m = round(float(dl.get("sold_meters") or 0), 2)
        fin_out = float(dl.get("finish_output_meters") or 0)
        fin_m = float(dl.get("finished_meters") or 0)
        grey_m = float(dl.get("grey_meters") or 0)
        eff_m = fin_out if fin_out > 0.01 else (fin_m if fin_m > 0.01 else grey_m)
        oversold_diff = round(eff_m - sold_m, 2)
        if stock_m < -0.01 or oversold_diff < -0.01:
            neg_lot_ids.add(dl["id"])
            neg_val = stock_m if stock_m < -0.01 else oversold_diff
            ref_date = dl.get("finish_date") or dl.get("dye_finish_date") or dl.get("throw_date")
            age_days = _days_since(ref_date, today_date)
            reason = f"成品负库存/超卖 {neg_val} 米"
            inv_items.append(
                {
                    "id": int(dl["id"]),
                    "ref_no": dl.get("lot_no") or "",
                    "item_type": "缸货",
                    "fabric_name": dl.get("fabric_name") or "",
                    "color": dl.get("color") or "",
                    "warehouse_name": dl.get("warehouse_name") or "",
                    "alert_type": "negative_stock",
                    "severity": "high",
                    "stock_meters": neg_val,
                    "shortage_meters": round(abs(neg_val), 2),
                    "age_days": int(age_days),
                    "reason": reason,
                    "reasons": [reason],
                    "target_route": "inv-overview",
                    "target_filter": {},
                }
            )

    # 3b. Pending sales order shortage (reuse enrich_pending_shortage)
    pending_orders = [
        dict(r)
        for r in conn.execute(
            "SELECT id, bill_no, date, customer_name, salesperson_name, unit, total_qty, total_meters, total_amount FROM sales_orders WHERE status = '待发货' ORDER BY date ASC, id ASC"
        ).fetchall()
    ]
    if pending_orders:
        p_ids = [po["id"] for po in pending_orders]
        ph = ",".join("?" for _ in p_ids)
        p_items = [
            dict(x)
            for x in conn.execute(
                f"SELECT id, order_id, fabric_name, color, quantity, unit, meters FROM sales_items WHERE order_id IN ({ph}) ORDER BY id",
                p_ids,
            ).fetchall()
        ]
        by_po = {}
        for it in p_items:
            by_po.setdefault(it["order_id"], []).append(it)
        for po in pending_orders:
            po["items"] = by_po.get(po["id"], [])
            po["status"] = "待发货"
        enrich_pending_shortage(conn, pending_orders)

        for po in pending_orders:
            short_m = round(float(po.get("shortage_m") or 0), 2)
            if short_m <= 0.01:
                continue
            ready_m = round(float(po.get("avail_ready_m") or 0), 2)
            fab_names = []
            colors = []
            for it in po.get("items") or []:
                fn = (it.get("fabric_name") or "").strip()
                cl = (it.get("color") or "").strip()
                if fn and fn not in fab_names:
                    fab_names.append(fn)
                if cl and cl not in colors:
                    colors.append(cl)
            age_days = _days_since(po.get("date"), today_date)
            cust = po.get("customer_name") or ""
            reason = f"客户 {cust} 待发货缺口 {short_m} 米（现货 {ready_m} 米）"
            inv_items.append(
                {
                    "id": int(po["id"]),
                    "ref_no": po.get("bill_no") or "",
                    "item_type": "待发货订单",
                    "fabric_name": " / ".join(fab_names),
                    "color": " / ".join(colors),
                    "warehouse_name": "",
                    "alert_type": "pending_shortage",
                    "severity": "high",
                    "stock_meters": ready_m,
                    "shortage_meters": short_m,
                    "age_days": int(age_days),
                    "reason": reason,
                    "reasons": [reason],
                    "target_route": "sales",
                    "target_filter": {"salesStatus": "待发货"},
                }
            )

    # 3c. Low stock (white-grey by fabric & on-sale finished lots)
    for fn, grp in sorted(grey_by_fabric.items()):
        total_rem = grp["total_rem"]
        if grp["has_neg"] or not grp["active_batches"]:
            continue
        if 0.01 < total_rem < t["grey_low_stock_meters"]:
            low_grey_fabrics.add(fn)
            first_gp = grp["active_batches"][0]
            age_days = _days_since(first_gp.get("date"), today_date)
            reasons = [f"白坯总余量偏低，仅剩 {total_rem} 米（低于 {int(t['grey_low_stock_meters'])} 米）"]
            if age_days >= t["stagnant_stock_days"]:
                reasons.append(f"最早批次已在库 {age_days} 天")
            inv_items.append(
                {
                    "id": int(first_gp["id"]),
                    "ref_no": first_gp.get("bill_no") or "",
                    "item_type": "白坯",
                    "fabric_name": fn,
                    "color": "",
                    "warehouse_name": first_gp.get("warehouse_name") or "",
                    "alert_type": "low_stock",
                    "severity": "medium",
                    "stock_meters": total_rem,
                    "shortage_meters": 0.0,
                    "age_days": int(age_days),
                    "reason": "；".join(reasons),
                    "reasons": reasons,
                    "target_route": "grey-stock",
                    "target_filter": {},
                }
            )

    for dl in all_lots:
        if dl["id"] in neg_lot_ids:
            continue
        status = (dl.get("status") or "").strip()
        stock_m = round(float(dl.get("stock_meters") or 0), 2)
        if status != "在售" or stock_m <= 0.01:
            continue
        ref_date = dl.get("finish_date") or dl.get("dye_finish_date") or dl.get("throw_date")
        age_days = _days_since(ref_date, today_date)
        wh_type = (dl.get("warehouse_type") or "").strip()
        route = "inv-warehouses" if wh_type and wh_type != "主库" else "inv-overview"
        if stock_m < t["finished_low_stock_meters"]:
            handled_lot_ids.add(dl["id"])
            reasons = [f"成品余布偏低，仅剩 {stock_m} 米（低于 {int(t['finished_low_stock_meters'])} 米）"]
            if age_days >= t["stagnant_stock_days"]:
                reasons.append(f"在库已积压 {age_days} 天")
            inv_items.append(
                {
                    "id": int(dl["id"]),
                    "ref_no": dl.get("lot_no") or "",
                    "item_type": "缸货",
                    "fabric_name": dl.get("fabric_name") or "",
                    "color": dl.get("color") or "",
                    "warehouse_name": dl.get("warehouse_name") or "",
                    "alert_type": "low_stock",
                    "severity": "medium",
                    "stock_meters": stock_m,
                    "shortage_meters": 0.0,
                    "age_days": int(age_days),
                    "reason": "；".join(reasons),
                    "reasons": reasons,
                    "target_route": route,
                    "target_filter": {},
                }
            )

    # 3d. Stagnant stock (aged >= stagnant_stock_days with remaining stock)
    for gp in grey_rows:
        if gp["id"] in neg_grey_ids:
            continue
        fn = (gp.get("fabric_name") or "").strip()
        if fn in low_grey_fabrics:
            continue
        rem = gp["_rem"]
        if rem <= 0.01:
            continue
        age_days = _days_since(gp.get("date"), today_date)
        if age_days >= t["stagnant_stock_days"]:
            reason = f"白坯在库已积压 {age_days} 天（剩余 {rem} 米）"
            inv_items.append(
                {
                    "id": int(gp["id"]),
                    "ref_no": gp.get("bill_no") or "",
                    "item_type": "白坯",
                    "fabric_name": fn,
                    "color": "",
                    "warehouse_name": gp.get("warehouse_name") or "",
                    "alert_type": "stagnant_stock",
                    "severity": "low",
                    "stock_meters": rem,
                    "shortage_meters": 0.0,
                    "age_days": int(age_days),
                    "reason": reason,
                    "reasons": [reason],
                    "target_route": "grey-stock",
                    "target_filter": {},
                }
            )

    for dl in all_lots:
        if dl["id"] in neg_lot_ids or dl["id"] in handled_lot_ids:
            continue
        status = (dl.get("status") or "").strip()
        stock_m = round(float(dl.get("stock_meters") or 0), 2)
        if status != "在售" or stock_m <= 0.01:
            continue
        ref_date = dl.get("finish_date") or dl.get("dye_finish_date") or dl.get("throw_date")
        age_days = _days_since(ref_date, today_date)
        if age_days >= t["stagnant_stock_days"]:
            wh_type = (dl.get("warehouse_type") or "").strip()
            wh_name = dl.get("warehouse_name") or ""
            wh_note = f"（滞留{wh_name}）" if wh_type in ("染厂仓", "后整仓", "加工厂临时库") and wh_name else ""
            route = "inv-warehouses" if wh_type and wh_type != "主库" else "inv-overview"
            reason = f"成品在库已积压 {age_days} 天，余 {stock_m} 米{wh_note}"
            inv_items.append(
                {
                    "id": int(dl["id"]),
                    "ref_no": dl.get("lot_no") or "",
                    "item_type": "缸货",
                    "fabric_name": dl.get("fabric_name") or "",
                    "color": dl.get("color") or "",
                    "warehouse_name": wh_name,
                    "alert_type": "stagnant_stock",
                    "severity": "low",
                    "stock_meters": stock_m,
                    "shortage_meters": 0.0,
                    "age_days": int(age_days),
                    "reason": reason,
                    "reasons": [reason],
                    "target_route": route,
                    "target_filter": {},
                }
            )

    inv_type_rank = {"negative_stock": 4, "pending_shortage": 3, "low_stock": 2, "stagnant_stock": 1}
    inv_items.sort(
        key=lambda x: (
            -sev_rank[x["severity"]],
            -inv_type_rank[x["alert_type"]],
            -x["shortage_meters"],
            -x["age_days"],
            x["stock_meters"],
            x["id"],
        )
    )

    negative_stock_count = sum(1 for x in inv_items if x["alert_type"] == "negative_stock")
    pending_shortage_count = sum(1 for x in inv_items if x["alert_type"] == "pending_shortage")
    low_stock_count = sum(1 for x in inv_items if x["alert_type"] == "low_stock")
    stagnant_stock_count = sum(1 for x in inv_items if x["alert_type"] == "stagnant_stock")

    dye_count = len(dye_items)
    inventory_count = len(inv_items)
    total_count = dye_count + recon_count + inventory_count

    return {
        "generated_at": now_str(),
        "has_alerts": total_count > 0,
        "total_count": total_count,
        "summary": {
            "dye_count": dye_count,
            "reconciliation_count": recon_count,
            "inventory_count": inventory_count,
        },
        "thresholds": dict(t),
        "dye_alerts": {
            "count": dye_count,
            "high_loss_count": high_loss_count,
            "overdue_count": overdue_count,
            "marked_issue_count": marked_issue_count,
            "target_route": "dye-lots",
            "items": dye_items,
        },
        "reconciliation_alerts": {
            "count": recon_count,
            "receivable_count": receivable_count,
            "receivable_total": receivable_total,
            "payable_count": payable_count,
            "payable_total": payable_total,
            "target_route": "recon-customers",
            "top_receivables": top_receivables,
            "top_payables": top_payables,
        },
        "inventory_alerts": {
            "count": inventory_count,
            "negative_stock_count": negative_stock_count,
            "pending_shortage_count": pending_shortage_count,
            "low_stock_count": low_stock_count,
            "stagnant_stock_count": stagnant_stock_count,
            "target_route": "inv-overview",
            "items": inv_items,
        },
    }


class LedgerHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def log_message(self, format, *args):
        pass

    def _send_json(self, data, status=200, extra_headers=None):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _client_ip(self) -> str:
        addr = self.client_address[0] if self.client_address else ""
        if addr in ("127.0.0.1", "::1"):
            xff = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            if xff:
                return xff
        return addr

    def _is_https(self) -> bool:
        if COOKIE_SECURE:
            return True
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        return proto == "https"

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
        if not self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        super().end_headers()

    def _get_current_user(self, conn):
        token = (self.headers.get("X-Session-Token") or "").strip()
        if not token:
            cookie_hdr = self.headers.get("Cookie", "")
            if cookie_hdr:
                c = cookies.SimpleCookie()
                try:
                    c.load(cookie_hdr)
                    morsel = c.get("ledger_session")
                    if morsel:
                        token = morsel.value
                except Exception:
                    pass
        if not token:
            return None
        row = conn.execute(
            """
            SELECT u.id, u.username, u.display_name, u.role, u.is_active
            FROM sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token = ? AND u.is_active = 1
            """,
            (token,),
        ).fetchone()
        return dict(row) if row else None

    def _require_auth(self, conn, allowed_roles=None):
        user = self._get_current_user(conn)
        if not user:
            self._send_json({"error": "请先登录"}, 401)
            return None
        if allowed_roles and user["role"] not in allowed_roles:
            self._send_json({"error": f"当前角色({user['role']})无此操作权限"}, 403)
            return None
        return user

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        def q(name, default=""):
            return qs.get(name, [default])[0]

        if not path.startswith("/api/"):
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            full_path = os.path.realpath(os.path.join(STATIC_DIR, rel))
            if not full_path.startswith(os.path.realpath(STATIC_DIR)) or not os.path.isfile(full_path):
                return self._send_json({"error": "Not found"}, 404)
            with open(full_path, "rb") as f:
                raw = f.read()
            ctype, _ = mimetypes.guess_type(full_path)
            ctype = ctype or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "text/javascript"):
                ctype += "; charset=utf-8"
            accept_enc = self.headers.get("Accept-Encoding", "")
            use_gzip = "gzip" in accept_enc and len(raw) > 512
            payload = gzip.compress(raw, compresslevel=6) if use_gzip else raw
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(payload)
            return

        if path == "/api/health":
            return self._send_json({"ok": True})

        conn = get_conn()
        try:
            if path == "/api/me":
                user = self._get_current_user(conn)
                if not user:
                    return self._send_json({"error": "未登录"}, 401)
                return self._send_json({"user": user})

            user = self._require_auth(conn)
            if not user:
                return

            year = q("year")
            month = q("month")

            if path == "/api/meta":
                cur_y = int(today_str()[:4])
                year_set = {str(cur_y - 1), str(cur_y), str(cur_y + 1)}
                for tbl, col in [
                    ("sales_orders", "date"),
                    ("grey_purchases", "date"),
                    ("dye_lots", "throw_date"),
                    ("payments", "date"),
                    ("adjustments", "date"),
                ]:
                    for r in conn.execute(f"SELECT DISTINCT substr({col}, 1, 4) AS y FROM {tbl} WHERE length({col}) >= 4").fetchall():
                        if r["y"] and r["y"].isdigit():
                            year_set.add(r["y"])
                return self._send_json(
                    {
                        "user": user,
                        "years": sorted(year_set, reverse=True),
                        "fabrics": [dict(r) for r in conn.execute("SELECT * FROM fabrics ORDER BY name").fetchall()],
                        "partners": [dict(r) for r in conn.execute("SELECT * FROM partners ORDER BY name").fetchall()],
                        "salespersons": [dict(r) for r in conn.execute("SELECT * FROM salespersons ORDER BY name").fetchall()],
                        "warehouses": [dict(r) for r in conn.execute("SELECT * FROM warehouses WHERE is_active=1 ORDER BY CASE type WHEN '主库' THEN 0 WHEN '染厂仓' THEN 1 WHEN '后整仓' THEN 2 ELSE 3 END, name").fetchall()],
                        "process_prices": [dict(r) for r in conn.execute("SELECT * FROM process_prices ORDER BY partner_name, process_name").fetchall()],
                        "accounts": [dict(r) for r in conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()],
                    }
                )

            if path == "/api/dashboard":
                pf_s, pp_s = period_filter("date", year, month)
                so_stats = conn.execute(
                    f"""
                    SELECT COALESCE(SUM(CASE WHEN status='已出库' THEN total_amount ELSE 0 END),0) AS sales,
                           COALESCE(SUM(CASE WHEN status='已出库' THEN gross_profit ELSE 0 END),0) AS profit,
                           COALESCE(SUM(CASE WHEN status='已出库' THEN commission_amount ELSE 0 END),0) AS comm,
                           SUM(CASE WHEN status='待发货' THEN 1 ELSE 0 END) AS pending_ship,
                           COALESCE(SUM(CASE WHEN status='待发货' THEN total_amount ELSE 0 END),0) AS pending_amount
                    FROM sales_orders WHERE status != '已红冲'{pf_s}
                    """,
                    pp_s,
                ).fetchone()

                cust_recon = build_customer_reconciliation(conn)
                pay_recon = build_payable_reconciliation(conn)
                unpaid_recv = round(sum(c["unpaid_amount"] for c in cust_recon if c["unpaid_amount"] > 0), 2)
                unpaid_recv_cnt = sum(1 for c in cust_recon if c["unpaid_amount"] > 0.01)
                unpaid_pay = round(sum(p["unpaid_amount"] for p in pay_recon if p["unpaid_amount"] > 0), 2)
                unpaid_pay_cnt = sum(1 for p in pay_recon if p["unpaid_amount"] > 0.01)

                # Inventory valuation
                grey_stock = conn.execute(
                    "SELECT COALESCE(SUM(meters - used_meters),0) AS m, COALESCE(SUM((meters - used_meters)*unit_price),0) AS amt FROM grey_purchases WHERE category='白坯' AND meters - used_meters > 0.01"
                ).fetchone()
                lot_stock = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt,
                           COALESCE(SUM(stock_meters),0) AS m,
                           COALESCE(SUM(stock_meters * unit_cost),0) AS amt,
                           COALESCE(SUM(CASE WHEN w.type IN ('染厂仓','后整仓','加工厂临时库') THEN stock_meters ELSE 0 END),0) AS at_factory_m
                    FROM dye_lots dl JOIN warehouses w ON w.id = dl.warehouse_id
                    WHERE dl.status != '已清空' AND dl.stock_meters > 0.01
                    """
                ).fetchone()

                pending_customers = [c for c in cust_recon if c["unpaid_amount"] > 0.01][:8]
                pending_payables = [p for p in pay_recon if p["unpaid_amount"] > 0.01][:8]
                pending_orders = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, bill_no, date, customer_name, salesperson_name, unit, total_qty, total_meters, total_amount, notes FROM sales_orders WHERE status='待发货' ORDER BY date ASC, id ASC"
                    ).fetchall()
                ]
                for po in pending_orders:
                    po["items"] = [
                        dict(x)
                        for x in conn.execute(
                            "SELECT id, fabric_name, color, quantity, unit, meters, unit_price, amount FROM sales_items WHERE order_id=? ORDER BY id",
                            (po["id"],),
                        ).fetchall()
                    ]
                    po["status"] = "待发货"
                enrich_pending_shortage(conn, pending_orders)
                recent_orders = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, bill_no, date, customer_name, salesperson_name, total_amount, status FROM sales_orders ORDER BY date DESC, id DESC LIMIT 8"
                    ).fetchall()
                ]

                # End-to-end production pipeline summary & per-lot chains
                gp_tot = conn.execute(
                    "SELECT COALESCE(SUM(meters),0) AS tot_in, COALESCE(SUM(meters - used_meters),0) AS rem FROM grey_purchases WHERE category='白坯'"
                ).fetchone()
                dl_tot = conn.execute(
                    """
                    SELECT COALESCE(SUM(grey_meters),0) AS thrown,
                           COALESCE(SUM(finished_meters),0) AS dyed_out,
                           COALESCE(SUM(CASE WHEN finished_meters > 0 THEN grey_meters ELSE 0 END),0) AS dyed_in,
                           COALESCE(SUM(sold_meters),0) AS sold_m,
                           COALESCE(SUM(CASE WHEN status != '已清空' THEN stock_meters ELSE 0 END),0) AS stock_m
                    FROM dye_lots
                    """
                ).fetchone()
                fs_tot = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt,
                           COALESCE(SUM(input_meters),0) AS fin_in,
                           COALESCE(SUM(output_meters),0) AS fin_out,
                           COALESCE(SUM(CASE WHEN output_meters > 0 THEN input_meters ELSE 0 END),0) AS fin_done_in
                    FROM finishing_steps
                    """
                ).fetchone()
                dye_avg_loss = round((dl_tot["dyed_in"] - dl_tot["dyed_out"]) / dl_tot["dyed_in"] * 100, 1) if dl_tot["dyed_in"] > 0 else 0.0
                fin_avg_loss = round((fs_tot["fin_done_in"] - fs_tot["fin_out"]) / fs_tot["fin_done_in"] * 100, 1) if fs_tot["fin_done_in"] > 0 else 0.0

                pipeline_summary = {
                    "grey_in": round(gp_tot["tot_in"], 2),
                    "grey_rem": round(gp_tot["rem"], 2),
                    "thrown": round(dl_tot["thrown"], 2),
                    "dyed_out": round(dl_tot["dyed_out"], 2),
                    "dye_avg_loss": dye_avg_loss,
                    "finish_steps_cnt": int(fs_tot["cnt"] or 0),
                    "finish_in": round(fs_tot["fin_in"], 2),
                    "finish_out": round(fs_tot["fin_out"], 2),
                    "finish_avg_loss": fin_avg_loss,
                    "sold_m": round(dl_tot["sold_m"], 2),
                    "stock_m": round(dl_tot["stock_m"], 2),
                }

                pipeline_lots = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT dl.id, dl.lot_no, dl.fabric_name, dl.color, dl.supplier_name,
                               dl.grey_meters, dl.dye_house_name, dl.finished_meters, dl.loss_rate,
                               dl.sold_meters, dl.stock_meters, dl.status, dl.claim_amount,
                               w.name AS warehouse_name
                        FROM dye_lots dl
                        JOIN warehouses w ON w.id = dl.warehouse_id
                        ORDER BY dl.id DESC LIMIT 12
                        """
                    ).fetchall()
                ]
                if pipeline_lots:
                    lids = [l["id"] for l in pipeline_lots]
                    ph = ",".join("?" for _ in lids)
                    all_fs = [
                        dict(r)
                        for r in conn.execute(
                            f"SELECT * FROM finishing_steps WHERE dye_lot_id IN ({ph}) ORDER BY step_no ASC, id ASC",
                            lids,
                        ).fetchall()
                    ]
                    by_l = {}
                    for s in all_fs:
                        by_l.setdefault(s["dye_lot_id"], []).append(s)
                    for l in pipeline_lots:
                        l["steps"] = by_l.get(l["id"], [])

                return self._send_json(
                    {
                        "kpis": {
                            "sales": round(so_stats["sales"], 2),
                            "profit": round(so_stats["profit"], 2),
                            "margin": round(so_stats["profit"] / so_stats["sales"] * 100, 1) if so_stats["sales"] > 0 else 0.0,
                            "commission": round(so_stats["comm"], 2),
                            "pending_ship": int(so_stats["pending_ship"] or 0),
                            "pending_amount": round(so_stats["pending_amount"] or 0, 2),
                            "unpaid_recv": unpaid_recv,
                            "unpaid_recv_cnt": unpaid_recv_cnt,
                            "unpaid_pay": unpaid_pay,
                            "unpaid_pay_cnt": unpaid_pay_cnt,
                            "grey_stock_m": round(grey_stock["m"], 2),
                            "grey_stock_amt": round(grey_stock["amt"], 2),
                            "lot_stock_cnt": int(lot_stock["cnt"] or 0),
                            "lot_stock_m": round(lot_stock["m"], 2),
                            "lot_stock_amt": round(lot_stock["amt"], 2),
                            "at_factory_m": round(lot_stock["at_factory_m"], 2),
                            "total_inv_amt": round(grey_stock["amt"] + lot_stock["amt"], 2),
                        },
                        "pending_customers": pending_customers,
                        "pending_payables": pending_payables,
                        "pending_orders": pending_orders,
                        "recent_orders": recent_orders,
                        "pipeline_summary": pipeline_summary,
                        "pipeline_lots": pipeline_lots,
                    }
                )

            if path == "/api/alerts/summary":
                return self._send_json(build_alerts_summary(conn))

            if path == "/api/process-overview":
                gp_tot = conn.execute(
                    "SELECT COALESCE(SUM(meters),0) AS tot_in, COALESCE(SUM(meters - used_meters),0) AS rem FROM grey_purchases WHERE category='白坯'"
                ).fetchone()
                dl_tot = conn.execute(
                    """
                    SELECT COALESCE(SUM(grey_meters),0) AS thrown,
                           COALESCE(SUM(finished_meters),0) AS dyed_out,
                           COALESCE(SUM(CASE WHEN finished_meters > 0 THEN grey_meters ELSE 0 END),0) AS dyed_in,
                           COALESCE(SUM(sold_meters),0) AS sold_m,
                           COALESCE(SUM(CASE WHEN status != '已清空' THEN stock_meters ELSE 0 END),0) AS stock_m
                    FROM dye_lots
                    """
                ).fetchone()
                fs_tot = conn.execute(
                    """
                    SELECT COUNT(*) AS cnt,
                           COALESCE(SUM(input_meters),0) AS fin_in,
                           COALESCE(SUM(output_meters),0) AS fin_out,
                           COALESCE(SUM(CASE WHEN output_meters > 0 THEN input_meters ELSE 0 END),0) AS fin_done_in
                    FROM finishing_steps
                    """
                ).fetchone()
                dye_avg_loss = round((dl_tot["dyed_in"] - dl_tot["dyed_out"]) / dl_tot["dyed_in"] * 100, 1) if dl_tot["dyed_in"] > 0 else 0.0
                fin_avg_loss = round((fs_tot["fin_done_in"] - fs_tot["fin_out"]) / fs_tot["fin_done_in"] * 100, 1) if fs_tot["fin_done_in"] > 0 else 0.0

                wh_rem = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE WHEN w.type='染厂仓' THEN dl.stock_meters ELSE 0 END),0) AS dye_wh_rem,
                        COALESCE(SUM(CASE WHEN w.type='后整仓' THEN dl.stock_meters ELSE 0 END),0) AS fin_wh_rem,
                        COALESCE(SUM(CASE WHEN w.type='主库' THEN dl.stock_meters ELSE 0 END),0) AS main_wh_rem
                    FROM dye_lots dl
                    JOIN warehouses w ON w.id = dl.warehouse_id
                    WHERE dl.status != '已清空' AND dl.stock_meters > 0.01
                    """
                ).fetchone()

                summary = {
                    "grey_in": round(gp_tot["tot_in"], 2),
                    "grey_rem": round(gp_tot["rem"], 2),
                    "thrown": round(dl_tot["thrown"], 2),
                    "dyed_out": round(dl_tot["dyed_out"], 2),
                    "dye_avg_loss": dye_avg_loss,
                    "dye_wh_rem": round(wh_rem["dye_wh_rem"], 2),
                    "finish_steps_cnt": int(fs_tot["cnt"] or 0),
                    "finish_in": round(fs_tot["fin_in"], 2),
                    "finish_out": round(fs_tot["fin_out"], 2),
                    "finish_avg_loss": fin_avg_loss,
                    "fin_wh_rem": round(wh_rem["fin_wh_rem"], 2),
                    "sold_m": round(dl_tot["sold_m"], 2),
                    "stock_m": round(dl_tot["stock_m"], 2),
                    "main_wh_rem": round(wh_rem["main_wh_rem"], 2),
                }

                all_lots = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT dl.*, w.name AS warehouse_name, w.type AS warehouse_type
                        FROM dye_lots dl
                        JOIN warehouses w ON w.id = dl.warehouse_id
                        ORDER BY dl.id ASC
                        """
                    ).fetchall()
                ]
                steps_by_lot = {}
                for s in conn.execute("SELECT * FROM finishing_steps ORDER BY step_no ASC, id ASC").fetchall():
                    steps_by_lot.setdefault(s["dye_lot_id"], []).append(dict(s))

                sales_by_lot = {}
                for sr in conn.execute(
                    """
                    SELECT si.dye_lot_id, so.bill_no, so.date, so.customer_name, si.quantity, si.unit, si.meters, si.amount
                    FROM sales_items si
                    JOIN sales_orders so ON so.id = si.order_id
                    WHERE si.dye_lot_id IS NOT NULL AND so.status = '已出库'
                    ORDER BY so.date ASC, so.id ASC
                    """
                ).fetchall():
                    sales_by_lot.setdefault(sr["dye_lot_id"], []).append(dict(sr))

                lots_by_gp = {}
                standalone_lots = []
                for l in all_lots:
                    l["steps"] = steps_by_lot.get(l["id"], [])
                    l["sales"] = sales_by_lot.get(l["id"], [])
                    if l["grey_purchase_id"]:
                        lots_by_gp.setdefault(l["grey_purchase_id"], []).append(l)
                    else:
                        standalone_lots.append(l)

                grey_groups = []
                for gp in conn.execute(
                    """
                    SELECT gp.*, w.name AS warehouse_name,
                           ROUND(gp.meters - gp.used_meters, 2) AS remaining_meters
                    FROM grey_purchases gp
                    JOIN warehouses w ON w.id = gp.warehouse_id
                    WHERE gp.category = '白坯'
                    ORDER BY gp.date DESC, gp.id DESC
                    """
                ).fetchall():
                    g = dict(gp)
                    g["lots"] = lots_by_gp.pop(g["id"], [])
                    grey_groups.append(g)

                for rem_list in lots_by_gp.values():
                    standalone_lots.extend(rem_list)

                return self._send_json(
                    {
                        "summary": summary,
                        "grey_groups": grey_groups,
                        "standalone_lots": standalone_lots,
                    }
                )

            if path == "/api/purchases":
                pf, pp = period_filter("gp.date", year, month)
                cat = q("category")
                where_cat = " AND gp.category = ?" if cat else ""
                if cat:
                    pp.append(cat)
                rows = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT gp.*, w.name AS warehouse_name,
                               ROUND(gp.meters - gp.used_meters, 2) AS remaining_meters
                        FROM grey_purchases gp
                        JOIN warehouses w ON w.id = gp.warehouse_id
                        WHERE 1=1{pf}{where_cat}
                        ORDER BY gp.date DESC, gp.id DESC
                        """,
                        pp,
                    ).fetchall()
                ]
                return self._send_json({"purchases": rows})

            if path == "/api/grey-inventory":
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT gp.*, w.name AS warehouse_name,
                               ROUND(gp.meters - gp.used_meters, 2) AS remaining_meters,
                               ROUND((gp.meters - gp.used_meters) * (CASE WHEN gp.meters > 0 THEN gp.amount / gp.meters ELSE gp.unit_price END), 2) AS remaining_amount
                        FROM grey_purchases gp
                        JOIN warehouses w ON w.id = gp.warehouse_id
                        WHERE gp.category = '白坯' AND (gp.meters - gp.used_meters) > 0.01
                        ORDER BY gp.date ASC, gp.id ASC
                        """
                    ).fetchall()
                ]
                by_fabric = {}
                total_amt = sum(r["remaining_amount"] for r in rows)
                for r in rows:
                    fn = r["fabric_name"]
                    g = by_fabric.setdefault(
                        fn,
                        {
                            "fabric_name": fn,
                            "batch_count": 0,
                            "remaining_meters": 0.0,
                            "remaining_amount": 0.0,
                            "_sup_map": {},
                        },
                    )
                    g["batch_count"] += 1
                    g["remaining_meters"] = round(g["remaining_meters"] + r["remaining_meters"], 2)
                    g["remaining_amount"] = round(g["remaining_amount"] + r["remaining_amount"], 2)
                    sn = (r.get("supplier_name") or "未填供应商").strip()
                    sm = g["_sup_map"].setdefault(
                        sn, {"supplier_name": sn, "batch_count": 0, "remaining_meters": 0.0, "remaining_amount": 0.0}
                    )
                    sm["batch_count"] += 1
                    sm["remaining_meters"] = round(sm["remaining_meters"] + r["remaining_meters"], 2)
                    sm["remaining_amount"] = round(sm["remaining_amount"] + r["remaining_amount"], 2)
                fabric_summary = []
                for g in by_fabric.values():
                    g["capital_share"] = round(g["remaining_amount"] / total_amt * 100, 1) if total_amt > 0 else 0.0
                    sups = []
                    for sm in g.pop("_sup_map").values():
                        sm["avg_unit_price"] = round(sm["remaining_amount"] / sm["remaining_meters"], 2) if sm["remaining_meters"] > 0 else 0.0
                        sups.append(sm)
                    sups.sort(key=lambda x: -x["remaining_meters"])
                    g["suppliers"] = sups
                    fabric_summary.append(g)
                fabric_summary.sort(key=lambda x: -x["remaining_amount"])
                return self._send_json({"items": rows, "by_fabric": fabric_summary})

            if path == "/api/dye-lots":
                status_f = q("status")
                sql = """
                    SELECT dl.*, w.name AS warehouse_name, w.type AS warehouse_type
                    FROM dye_lots dl
                    JOIN warehouses w ON w.id = dl.warehouse_id
                    WHERE 1=1
                """
                params = []
                if status_f:
                    sql += " AND dl.status = ?"
                    params.append(status_f)
                sql += " ORDER BY dl.throw_date DESC, dl.id DESC"
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
                return self._send_json({"lots": rows})

            if path == "/api/dye-lots/trace":
                kw = q("q").strip()
                lot_id_str = q("lot_id").strip()
                is_warehouse_role = user["role"] == "仓管"

                if kw:
                    like_pat = f"%{kw}%"
                    prefix_pat = f"{kw}%"
                    matches = [
                        dict(r)
                        for r in conn.execute(
                            """
                            SELECT dl.*, w.name AS warehouse_name, w.type AS warehouse_type
                            FROM dye_lots dl
                            JOIN warehouses w ON w.id = dl.warehouse_id
                            WHERE LOWER(dl.lot_no) LIKE LOWER(?)
                               OR LOWER(dl.fabric_name) LIKE LOWER(?)
                               OR LOWER(dl.color) LIKE LOWER(?)
                            ORDER BY
                                CASE
                                    WHEN LOWER(dl.lot_no) = LOWER(?) THEN 0
                                    WHEN LOWER(dl.lot_no) LIKE LOWER(?) THEN 1
                                    WHEN LOWER(dl.lot_no) LIKE LOWER(?) THEN 2
                                    ELSE 3
                                END,
                                dl.throw_date DESC, dl.id DESC
                            LIMIT 30
                            """,
                            (like_pat, like_pat, like_pat, kw, prefix_pat, like_pat),
                        ).fetchall()
                    ]
                else:
                    matches = [
                        dict(r)
                        for r in conn.execute(
                            """
                            SELECT dl.*, w.name AS warehouse_name, w.type AS warehouse_type
                            FROM dye_lots dl
                            JOIN warehouses w ON w.id = dl.warehouse_id
                            ORDER BY dl.throw_date DESC, dl.id DESC
                            LIMIT 12
                            """
                        ).fetchall()
                    ]

                selected_lot = None
                if lot_id_str.isdigit():
                    r = conn.execute(
                        """
                        SELECT dl.*, w.name AS warehouse_name, w.type AS warehouse_type
                        FROM dye_lots dl
                        JOIN warehouses w ON w.id = dl.warehouse_id
                        WHERE dl.id = ?
                        """,
                        (int(lot_id_str),),
                    ).fetchone()
                    if r:
                        selected_lot = dict(r)
                        if not any(m["id"] == selected_lot["id"] for m in matches):
                            matches.insert(0, selected_lot)
                elif matches:
                    selected_lot = matches[0]

                if not selected_lot:
                    return self._send_json({"query": kw, "matches": [], "selected": None})

                lot = selected_lot
                lid = lot["id"]
                lno = lot["lot_no"]

                # Find sibling / split lots sharing the same root lot number
                root_no = lno.split("-")[0] if lno.count("-") >= 2 else lno
                related_lots = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT dl.id, dl.lot_no, dl.fabric_name, dl.color, dl.status,
                               dl.stock_meters, w.name AS warehouse_name
                        FROM dye_lots dl
                        JOIN warehouses w ON w.id = dl.warehouse_id
                        WHERE dl.lot_no = ? OR dl.lot_no LIKE ?
                        ORDER BY dl.id ASC
                        """,
                        (root_no, f"{root_no}-%"),
                    ).fetchall()
                ]

                timeline = []

                # 1. Source grey fabric purchases (supports multi-batch / cross-supplier merge throw!)
                grey_srcs = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT s.*, gp.date AS gp_date, gp.fabric_name AS gp_fabric,
                               gp.notes AS gp_notes, w.name AS warehouse_name
                        FROM dye_lot_grey_sources s
                        LEFT JOIN grey_purchases gp ON gp.id = s.grey_purchase_id
                        LEFT JOIN warehouses w ON w.id = gp.warehouse_id
                        WHERE s.dye_lot_id = ?
                        ORDER BY s.id ASC
                        """,
                        (lid,),
                    ).fetchall()
                ]
                if grey_srcs:
                    multi_lbl = f"（拼缸共{len(grey_srcs)}批）" if len(grey_srcs) > 1 else ""
                    for idx_s, gs in enumerate(grey_srcs, 1):
                        timeline.append(
                            {
                                "stage": "purchase",
                                "badge": f"1. 白坯来源{f' #{idx_s}' if len(grey_srcs) > 1 else ''}{multi_lbl}",
                                "title": f"{gs['supplier_name']} · {gs.get('gp_fabric') or lot['fabric_name']}",
                                "date": gs.get("gp_date") or lot["throw_date"],
                                "ref_no": gs.get("bill_no") or "",
                                "metrics": [
                                    {"label": "本缸领用", "value": f"{gs['meters']} 米"},
                                    {"label": "白坯单价", "value": f"¥{float(gs['unit_cost'] or 0):.2f}/米"},
                                    {"label": "折合成本", "value": f"¥{float(gs['cost_amount'] or 0):.2f}"},
                                    {"label": "来源仓", "value": gs.get("warehouse_name") or "主库"},
                                ],
                                "notes": gs.get("gp_notes") or "",
                            }
                        )
                elif lot.get("grey_purchase_id"):
                    gp = conn.execute(
                        """
                        SELECT gp.*, w.name AS warehouse_name
                        FROM grey_purchases gp
                        LEFT JOIN warehouses w ON w.id = gp.warehouse_id
                        WHERE gp.id = ?
                        """,
                        (lot["grey_purchase_id"],),
                    ).fetchone()
                    if gp:
                        gp = dict(gp)
                        timeline.append(
                            {
                                "stage": "purchase",
                                "badge": "1. 白坯采购",
                                "title": f"{gp['supplier_name']} · {gp['fabric_name']}",
                                "date": gp["date"],
                                "ref_no": gp["bill_no"],
                                "metrics": [
                                    {"label": "采购数量", "value": f"{gp['quantity']} {gp['unit']} ({gp['meters']}米)"},
                                    {"label": "白坯单价", "value": f"¥{gp['unit_price']:.2f}/{gp['unit']}"},
                                    {"label": "入库仓", "value": gp.get("warehouse_name") or "主库"},
                                ],
                                "notes": gp.get("notes") or "",
                            }
                        )

                # 2. Dye house throw
                throw_metrics = [
                    {"label": "投坯米数", "value": f"{lot['grey_meters']} 米"},
                    {"label": "投坯支数", "value": f"{lot['grey_rolls']} 支"},
                    {"label": "白坯单价", "value": f"¥{lot['grey_unit_cost']:.2f}/米"},
                    {"label": "白坯成本", "value": f"¥{lot['grey_cost']:.2f}"},
                ]
                timeline.append(
                    {
                        "stage": "throw",
                        "badge": "2. 染厂投坯",
                        "title": f"{lot['dye_house_name'] or '未填染厂'}{(' · ' + lot['dye_process']) if lot.get('dye_process') else ''}",
                        "date": lot["throw_date"],
                        "ref_no": lno,
                        "metrics": throw_metrics,
                        "notes": lot.get("notes") or "",
                    }
                )

                # 3. Dye house finish
                if float(lot.get("finished_meters") or 0) > 0 or lot.get("dye_finish_date"):
                    fin_m = float(lot.get("finished_meters") or 0)
                    loss_r = float(lot.get("loss_rate") or 0)
                    loss_m = float(lot.get("loss_meters") or 0)
                    dye_metrics = [
                        {"label": "染厂产出", "value": f"{fin_m} 米 (≈{round(fin_m / YARD_TO_METER, 1)}码)"},
                        {"label": "出仓支数", "value": f"{lot.get('finished_rolls') or 0} 支"},
                        {"label": "染厂损耗", "value": f"{loss_r}% ({'-' if loss_m >= 0 else '+'}{abs(loss_m)}米)", "alert": loss_r >= 10},
                        {"label": "染费合计", "value": f"¥{round(float(lot.get('dye_fee') or 0) + float(lot.get('dye_extra_fee') or 0), 2):.2f}"},
                    ]
                    if float(lot.get("freight_fee") or 0) > 0:
                        dye_metrics.append({"label": "运费", "value": f"¥{float(lot['freight_fee']):.2f}"})
                    timeline.append(
                        {
                            "stage": "dye_done",
                            "badge": "3. 染厂完工",
                            "title": f"{lot['dye_house_name'] or '染厂'}出仓 · {lot['color'] or '本色'}",
                            "date": lot.get("dye_finish_date") or lot["throw_date"],
                            "ref_no": lno,
                            "metrics": dye_metrics,
                            "notes": "",
                        }
                    )

                # 4. Multi-step finishing
                fin_steps = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM finishing_steps WHERE dye_lot_id = ? ORDER BY step_no ASC, id ASC",
                        (lid,),
                    ).fetchall()
                ]
                for st in fin_steps:
                    is_done = st["status"] == "已完工"
                    st_metrics = [
                        {"label": "投入", "value": f"{st['input_meters']} 米"},
                        {
                            "label": "产出",
                            "value": f"{st['output_meters']} 米 ({st['output_qty']}{st['output_unit']})" if is_done else "加工中待完工",
                        },
                    ]
                    if is_done:
                        st_loss_r = float(st.get("loss_rate") or 0)
                        st_loss_m = float(st.get("loss_meters") or 0)
                        st_metrics.append(
                            {
                                "label": "本道损耗",
                                "value": f"{st_loss_r}% ({'-' if st_loss_m >= 0 else '+'}{abs(st_loss_m)}米)",
                                "alert": st_loss_r >= 5,
                            }
                        )
                        st_metrics.append({"label": "后整费", "value": f"¥{float(st.get('fee') or 0):.2f} (¥{st['unit_price']}/{st['output_unit']})"})
                    if float(st.get("claim_amount") or 0) > 0:
                        st_metrics.append({"label": "理赔扣款", "value": f"-¥{float(st['claim_amount']):.2f}", "alert": True})
                    timeline.append(
                        {
                            "stage": "finish",
                            "badge": f"后整 · 第{st['step_no']}道（{st['status']}）",
                            "title": f"{st['finish_house_name']}{(' · ' + st['process_name']) if st.get('process_name') else ''}",
                            "date": st.get("complete_date") or st.get("send_date") or "",
                            "ref_no": f"第{st['step_no']}道",
                            "metrics": st_metrics,
                            "roll_details": (st.get("roll_details") or "").strip(),
                            "notes": st.get("claim_note") or "",
                        }
                    )

                # 5. Lot-level claim if recorded
                if float(lot.get("claim_amount") or 0) > 0:
                    timeline.append(
                        {
                            "stage": "claim",
                            "badge": "超耗 / 质量理赔",
                            "title": f"向 {lot.get('claim_partner') or '加工厂'} 扣款理赔",
                            "date": lot.get("finish_date") or lot.get("dye_finish_date") or lot["throw_date"],
                            "ref_no": lno,
                            "metrics": [{"label": "理赔金额", "value": f"-¥{float(lot['claim_amount']):.2f}", "alert": True}],
                            "notes": lot.get("claim_note") or "",
                        }
                    )

                # 6. Warehouse transfers
                tr_rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT t.*, wf.name AS from_wh, wt.name AS to_wh
                        FROM transfers t
                        JOIN warehouses wf ON wf.id = t.from_warehouse_id
                        JOIN warehouses wt ON wt.id = t.to_warehouse_id
                        WHERE (t.item_type = '缸货' AND t.ref_id = ?) OR t.ref_no = ?
                        ORDER BY t.date ASC, t.id ASC
                        """,
                        (lid, lno),
                    ).fetchall()
                ]
                for tr in tr_rows:
                    timeline.append(
                        {
                            "stage": "transfer",
                            "badge": f"调拨 · {tr['transfer_type']}",
                            "title": f"{tr['from_wh']} → {tr['to_wh']}",
                            "date": tr["date"],
                            "ref_no": tr["bill_no"],
                            "metrics": [
                                {"label": "调拨数量", "value": f"{tr['meters']} 米"},
                                {"label": "经办人", "value": tr.get("operator") or "-"},
                            ],
                            "notes": tr.get("notes") or "",
                        }
                    )

                # 7. Sales shipments consuming this lot
                sale_rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT si.*, so.bill_no, so.date AS order_date, so.customer_name,
                               so.salesperson_name, so.status AS order_status, so.notes AS order_notes
                        FROM sales_items si
                        JOIN sales_orders so ON so.id = si.order_id
                        WHERE si.dye_lot_id = ? OR (si.lot_no != '' AND LOWER(si.lot_no) = LOWER(?))
                        ORDER BY so.date ASC, so.id ASC
                        """,
                        (lid, lno),
                    ).fetchall()
                ]
                for sr in sale_rows:
                    s_metrics = [
                        {"label": "发货数量", "value": f"{sr['quantity']} {sr['unit']} ({sr['meters']}米)"},
                    ]
                    if float(sr.get("rolls") or 0) > 0:
                        s_metrics.append({"label": "匹数", "value": f"{sr['rolls']} 支"})
                    if not is_warehouse_role:
                        s_metrics.append({"label": "单价", "value": f"¥{float(sr['unit_price']):.2f}/{sr['unit']}"})
                        s_metrics.append({"label": "金额", "value": f"¥{float(sr['amount']):.2f}"})
                    if sr.get("salesperson_name"):
                        s_metrics.append({"label": "业务员", "value": sr["salesperson_name"]})
                    timeline.append(
                        {
                            "stage": "sale",
                            "badge": f"销售出库（{sr['order_status']}）",
                            "title": f"客户：{sr['customer_name']}",
                            "date": sr["order_date"],
                            "ref_no": sr["bill_no"],
                            "order_id": sr["order_id"],
                            "order_status": sr["order_status"],
                            "metrics": s_metrics,
                            "roll_details": (sr.get("roll_details") or "").strip(),
                            "notes": sr.get("process_desc") or sr.get("order_notes") or "",
                        }
                    )

                # 8. Current inventory status summary node
                stock_m = float(lot.get("stock_meters") or 0)
                sold_m = float(lot.get("sold_meters") or 0)
                cur_metrics = [
                    {"label": "当前仓库", "value": f"{lot['warehouse_name']} ({lot['warehouse_type']})"},
                    {"label": "当前结存", "value": f"{stock_m} 米 (≈{round(stock_m / YARD_TO_METER, 1)}码)"},
                    {"label": "累计已售", "value": f"{sold_m} 米"},
                    {"label": "综合成本", "value": f"¥{float(lot.get('unit_cost') or 0):.2f}/米 (共¥{float(lot.get('total_cost') or 0):.2f})"},
                ]
                timeline.append(
                    {
                        "stage": "current",
                        "badge": f"当前结存 · {lot['status']}",
                        "title": f"所在仓：{lot['warehouse_name']}",
                        "date": today_str(),
                        "ref_no": lno,
                        "metrics": cur_metrics,
                        "roll_details": (lot.get("roll_details") or "").strip(),
                        "notes": "",
                    }
                )

                return self._send_json(
                    {
                        "query": kw,
                        "matches": [
                            {
                                "id": m["id"],
                                "lot_no": m["lot_no"],
                                "fabric_name": m["fabric_name"],
                                "color": m.get("color") or "",
                                "status": m["status"],
                                "warehouse_name": m["warehouse_name"],
                                "stock_meters": m["stock_meters"],
                                "throw_date": m["throw_date"],
                                "dye_house_name": m.get("dye_house_name") or "",
                            }
                            for m in matches
                        ],
                        "selected": {
                            "lot": lot,
                            "related_lots": related_lots,
                            "timeline": timeline,
                        },
                    }
                )

            if path == "/api/finish-steps":
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT fs.*,
                               dl.lot_no, dl.fabric_name, dl.color, dl.supplier_name, dl.dye_house_name,
                               dl.stock_meters, dl.unit_cost, dl.grey_unit_cost, dl.status AS lot_status,
                               dl.warehouse_id, w.name AS warehouse_name, w.type AS warehouse_type,
                               (SELECT MAX(step_no) FROM finishing_steps s2 WHERE s2.dye_lot_id = fs.dye_lot_id) AS max_step_no
                        FROM finishing_steps fs
                        JOIN dye_lots dl ON dl.id = fs.dye_lot_id
                        JOIN warehouses w ON w.id = dl.warehouse_id
                        ORDER BY fs.id DESC
                        """
                    ).fetchall()
                ]
                return self._send_json({"steps": rows})

            if path == "/api/transfers":
                manual_only = q("manual_only") == "1"
                sql = """
                    SELECT t.*, wf.name AS from_warehouse_name, wt.name AS to_warehouse_name
                    FROM transfers t
                    JOIN warehouses wf ON wf.id = t.from_warehouse_id
                    JOIN warehouses wt ON wt.id = t.to_warehouse_id
                    WHERE 1=1
                """
                if manual_only:
                    sql += " AND t.transfer_type = '手工调拨'"
                sql += " ORDER BY t.date DESC, t.id DESC"
                return self._send_json({"transfers": [dict(r) for r in conn.execute(sql).fetchall()]})

            if path == "/api/inventory":
                warehouses = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM warehouses WHERE is_active=1 ORDER BY CASE type WHEN '主库' THEN 0 WHEN '染厂仓' THEN 1 WHEN '后整仓' THEN 2 ELSE 3 END, name"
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
                               gp.supplier_name, '' AS salesperson_name, gp.date AS in_date,
                               '白坯在库' AS stage_label, gp.warehouse_id, w.name AS warehouse_name, w.type AS warehouse_type
                        FROM grey_purchases gp
                        JOIN warehouses w ON w.id = gp.warehouse_id
                        WHERE gp.category = '白坯' AND (gp.meters - gp.used_meters) > 0.01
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
                               dl.supplier_name, dl.salesperson_name, dl.throw_date AS in_date,
                               CASE dl.status
                                 WHEN '在制' THEN '染厂染色中'
                                 WHEN '后整中' THEN '后整加工中'
                                 ELSE CASE WHEN w.type='染厂仓' THEN '色布在染厂仓' WHEN w.type='后整仓' THEN '成品在后整仓' ELSE '成品在主库' END
                               END AS stage_label,
                               dl.warehouse_id, w.name AS warehouse_name, w.type AS warehouse_type,
                               dl.dye_house_name, dl.finish_house_name, dl.loss_rate, dl.finish_loss_rate,
                               COALESCE(dl.roll_details, '') AS roll_details
                        FROM dye_lots dl
                        JOIN warehouses w ON w.id = dl.warehouse_id
                        WHERE dl.status != '已清空' AND dl.stock_meters > 0.01
                        """
                    ).fetchall()
                ]
                all_items = grey_items + lot_items
                for w in warehouses:
                    w_items = [i for i in all_items if i["warehouse_id"] == w["id"]]
                    w["stock_meters"] = round(sum(i["stock_meters"] for i in w_items), 2)
                    w["stock_amount"] = round(sum(i["stock_amount"] for i in w_items), 2)
                    w["item_count"] = len(w_items)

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
                return self._send_json({"warehouses": warehouses, "items": all_items, "stage_totals": stage_totals})

            if path == "/api/sales":
                pf, pp = period_filter("date", year, month)
                st = q("status")
                where_st = " AND status = ?" if st else ""
                if st:
                    pp.append(st)
                orders = [
                    dict(r)
                    for r in conn.execute(
                        f"SELECT * FROM sales_orders WHERE 1=1{pf}{where_st} ORDER BY date DESC, id DESC",
                        pp,
                    ).fetchall()
                ]
                if orders:
                    oids = [o["id"] for o in orders]
                    ph = ",".join("?" for _ in oids)
                    items = [
                        dict(r)
                        for r in conn.execute(f"SELECT * FROM sales_items WHERE order_id IN ({ph})", oids).fetchall()
                    ]
                    by_o = {}
                    for it in items:
                        by_o.setdefault(it["order_id"], []).append(it)
                    for o in orders:
                        o["items"] = by_o.get(o["id"], [])
                    enrich_pending_shortage(conn, orders)
                return self._send_json({"orders": orders})

            if path == "/api/reconciliation/customers":
                rows = build_customer_reconciliation(
                    conn, year=year, month=month, mode=q("mode", "ledger"), salesperson=q("salesperson")
                )
                return self._send_json({"rows": rows})

            if path == "/api/reconciliation/payables":
                rows = build_payable_reconciliation(
                    conn, year=year, month=month, mode=q("mode", "ledger"), sub_filter=q("sub_filter")
                )
                return self._send_json({"rows": rows})

            if path == "/api/reconciliation/statement":
                data = build_partner_statement(
                    conn, q("partner_name"), q("partner_type", "customer"), year=year, month=month
                )
                return self._send_json(data)

            if path == "/api/reports/profit":
                if user["role"] == "仓管":
                    return self._send_json({"error": "仓管角色无权查看利润与提成报表"}, 403)
                pf, pp = period_filter("date", year, month)
                sp_filter = q("salesperson")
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
                sp_monthly = {}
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
                    g["meters"] = round(g["meters"] + o["total_meters"], 2)
                    g["sales"] = round(g["sales"] + o["total_amount"], 2)
                    g["cost"] = round(g["cost"] + o["total_cost"], 2)
                    g["freight"] = round(g["freight"] + o["freight_fee"], 2)
                    g["gross_profit"] = round(g["gross_profit"] + o["gross_profit"], 2)
                    g["commission"] = round(g["commission"] + o["commission_amount"], 2)
                    g["net_profit"] = round(g["gross_profit"] - g["commission"], 2)

                    ym = (o["date"] or "")[:7]
                    if ym:
                        mg = sp_monthly.setdefault(
                            ym,
                            {"month": ym, "order_count": 0, "meters": 0.0, "sales": 0.0, "cost": 0.0, "gross_profit": 0.0, "commission": 0.0},
                        )
                        mg["order_count"] += 1
                        mg["meters"] = round(mg["meters"] + o["total_meters"], 2)
                        mg["sales"] = round(mg["sales"] + o["total_amount"], 2)
                        mg["cost"] = round(mg["cost"] + o["total_cost"] + o["freight_fee"], 2)
                        mg["gross_profit"] = round(mg["gross_profit"] + o["gross_profit"], 2)
                        mg["commission"] = round(mg["commission"] + o["commission_amount"], 2)

                sp_list = []
                for g in by_sp.values():
                    g["margin"] = round(g["gross_profit"] / g["sales"] * 100, 1) if g["sales"] > 0 else 0.0
                    sp_list.append(g)
                sp_list.sort(key=lambda x: -x["sales"])

                sp_monthly_list = sorted(sp_monthly.values(), key=lambda x: x["month"])

                # Global Monthly trend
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
                        LIMIT 24
                        """
                    ).fetchall()
                ]
                return self._send_json(
                    {"by_salesperson": sp_list, "orders": orders, "monthly": monthly, "filtered_monthly": sp_monthly_list}
                )

            if path == "/api/users":
                if user["role"] != "老板":
                    return self._send_json({"error": "仅老板可管理账号权限"}, 403)
                users = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT id, username, display_name, role, is_active, created_at FROM users ORDER BY id"
                    ).fetchall()
                ]
                return self._send_json({"users": users})

            if path == "/api/backup":
                if user["role"] != "老板":
                    return self._send_json({"error": "仅老板账号可下载数据库备份"}, 403)
                # Use SQLite online backup API so WAL-mode writes are atomically flushed into the snapshot
                tmp_fd, tmp_path = tempfile.mkstemp(prefix="zy_backup_", suffix=".db")
                os.close(tmp_fd)
                try:
                    dst = sqlite3.connect(tmp_path)
                    try:
                        conn.backup(dst)
                    finally:
                        dst.close()
                    with open(tmp_path, "rb") as f:
                        raw = f.read()
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                fname = f"fabric_ledger_backup_{datetime.now().strftime('%Y%m%d_%H%M')}.db"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/export/statement-csv":
                st = build_partner_statement(
                    conn, q("partner_name"), q("partner_type", "customer"), year=year, month=month
                )
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["日期", "单号/缸号", "类型", "品名", "色泽", "支数", "数量", "单位", "单价", "发生金额", "已收/付", "累计结欠", "备注"])
                w.writerow(["", "期初结转", "", "", "", "", "", "", "", "", "", st["opening_balance"], ""])
                for e in st["entries"]:
                    w.writerow([e["date"], e["bill_no"], e["kind"], e["fabric_name"], e["color"], e["rolls"], e["quantity"], e["unit"], e["unit_price"], e["debit"], e["credit"], e["balance"], e["notes"]])
                w.writerow(["合计", "", "", "", "", "", "", "", "", st["total_debit"], st["total_credit"], st["ending_balance"], ""])
                raw = ("\ufeff" + buf.getvalue()).encode("utf-8")
                fn = urllib.parse.quote(f"对账单_{st['partner_name']}_{year or '全部'}{month}.csv")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{fn}")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            if path == "/api/reports/factory-ledger":
                kind = q("type", "dye")
                data = build_factory_stock_ledger(
                    conn,
                    kind=kind,
                    factory=q("factory"),
                    fabric=q("fabric"),
                    only_remaining=q("only_remaining") == "1",
                    year=year,
                    month=month,
                )
                return self._send_json(data)

            if path == "/api/export/factory-ledger-csv":
                kind = q("type", "dye")
                data = build_factory_stock_ledger(
                    conn,
                    kind=kind,
                    factory=q("factory"),
                    fabric=q("fabric"),
                    only_remaining=q("only_remaining") == "1",
                    year=year,
                    month=month,
                )
                buf = io.StringIO()
                w = csv.writer(buf)
                s = data["summary"]
                if kind == "finish":
                    w.writerow([
                        "序号", "后整厂", "缸号", "道次", "品名", "色泽", "工艺",
                        "发料入后整日期", "发料投入数量(米)", "完工日期",
                        "实际产出数量(米)", "本道损耗(米)", "损耗率(%)",
                        "已提走/转走(米)", "余后整厂库存数量(米)", "当前状态", "细码明细",
                    ])
                    for idx_r, r in enumerate(data["rows"], 1):
                        w.writerow([
                            idx_r, r["factory_name"], r["lot_no"], f"第{r['step_no']}道",
                            r["fabric_name"], r["color"], r["process_name"],
                            r["send_date"], r["input_meters"], r["complete_date"] or "加工中",
                            r["output_meters"], r["loss_meters"], r["loss_rate"],
                            r["taken_meters"], r["remaining_meters"], r["status_label"], r["roll_details"],
                        ])
                    w.writerow([
                        "合计", "", "", "", "", "", "", "",
                        s["total_input_meters"], "", s["total_output_meters"],
                        s["total_loss_meters"], s["avg_loss_rate"],
                        s["total_taken_meters"], s["total_remaining_meters"], "", "",
                    ])
                    title_prefix = "后整厂存布明细表"
                else:
                    w.writerow([
                        "序号", "染厂", "缸号/批次", "品名", "色泽", "白坯供应商",
                        "白坯入染厂库日期", "白坯入染厂库数量(米)", "白坯投坯日期", "投坯数量(米)",
                        "染厂产出(米)", "染色损耗(%)", "已出仓/转走(米)", "余染厂库存的白坯/布数量(米)", "当前状态",
                    ])
                    for idx_r, r in enumerate(data["rows"], 1):
                        w.writerow([
                            idx_r, r["factory_name"], r["lot_no"], r["fabric_name"],
                            r["color"], r["supplier_name"],
                            r["in_date"], r["in_meters"], r["throw_date"], r["throw_meters"],
                            r["output_meters"], r["loss_rate"], r["out_meters"],
                            r["remaining_meters"], r["status_label"],
                        ])
                    w.writerow([
                        "合计", "", "", "", "", "", "",
                        s["total_in_meters"], "", s["total_throw_meters"],
                        s["total_output_meters"], "", s["total_out_meters"],
                        s["total_remaining_meters"], "",
                    ])
                    title_prefix = "染厂存布明细表"

                raw = ("\ufeff" + buf.getvalue()).encode("utf-8")
                tag = data["factory"] or "全部厂家"
                fn = urllib.parse.quote(f"{title_prefix}_{tag}_{today_str()}.csv")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{fn}")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return

            return self._send_json({"error": "Not found"}, 404)
        except Exception as e:
            return self._send_json({"error": str(e)}, 500)
        finally:
            conn.close()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        conn = get_conn()
        try:
            body = self._read_json()

            if path == "/api/login":
                uname = (body.get("username") or "").strip()
                pwd = body.get("password") or ""
                rl_key = f"{self._client_ip()}:{uname.lower()}"
                wait_sec = _check_login_rate_limit(rl_key)
                if wait_sec > 0:
                    mins = max(1, (wait_sec + 59) // 60)
                    return self._send_json({"error": f"登录失败次数过多，请 {mins} 分钟后再试"}, 429)
                row = conn.execute(
                    "SELECT * FROM users WHERE username = ? AND is_active = 1", (uname,)
                ).fetchone()
                if not row or row["password_hash"] != hash_password(pwd):
                    _record_login_failure(rl_key)
                    return self._send_json({"error": "账号或密码错误"}, 401)
                _clear_login_failures(rl_key)
                token = create_session(conn, row["id"])
                conn.commit()
                sec_flag = "; Secure" if self._is_https() else ""
                return self._send_json(
                    {
                        "token": token,
                        "user": {
                            "id": row["id"],
                            "username": row["username"],
                            "display_name": row["display_name"],
                            "role": row["role"],
                        },
                    },
                    extra_headers=[
                        ("Set-Cookie", f"ledger_session={token}; Path=/; Max-Age=604800; HttpOnly; SameSite=Lax{sec_flag}")
                    ],
                )

            if path == "/api/logout":
                cookie_hdr = self.headers.get("Cookie", "")
                c = cookies.SimpleCookie()
                try:
                    c.load(cookie_hdr)
                    if "ledger_session" in c:
                        conn.execute("DELETE FROM sessions WHERE token = ?", (c["ledger_session"].value,))
                        conn.commit()
                except Exception:
                    pass
                sec_flag = "; Secure" if self._is_https() else ""
                return self._send_json(
                    {"ok": True},
                    extra_headers=[("Set-Cookie", f"ledger_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{sec_flag}")],
                )

            user = self._require_auth(conn)
            if not user:
                return
            now = now_str()

            if path == "/api/change-password":
                old_pwd = body.get("old_password") or ""
                new_pwd = (body.get("new_password") or "").strip()
                if len(new_pwd) < 4:
                    return self._send_json({"error": "新密码至少需要 4 位"}, 400)
                u_row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user["id"],)).fetchone()
                if not u_row or u_row["password_hash"] != hash_password(old_pwd):
                    return self._send_json({"error": "原密码不正确"}, 400)
                conn.execute(
                    "UPDATE users SET password_hash = ? WHERE id = ?",
                    (hash_password(new_pwd), user["id"]),
                )
                conn.commit()
                return self._send_json({"ok": True})

            # 1. 采购入库
            if path == "/api/purchases":
                if user["role"] not in ("老板", "仓管"):
                    return self._send_json({"error": "仅老板或仓管可操作采购入库"}, 403)
                date_str = (body.get("date") or today_str()).strip()
                cat = body.get("category") or "白坯"
                supplier = (body.get("supplier_name") or "").strip()
                fabric = (body.get("fabric_name") or "").strip()
                if not supplier or not fabric:
                    return self._send_json({"error": "供应商和品名不能为空"}, 400)
                unit = body.get("unit") or "米"
                qty = float(body.get("quantity") or 0)
                rolls = float(body.get("rolls") or 0)
                price = float(body.get("unit_price") or 0)
                meters = to_meters(qty, unit)
                amount = round(float(body.get("amount")) if body.get("amount") not in (None, "") else qty * price, 2)
                wh_id = int(body.get("warehouse_id") or get_main_warehouse_id(conn))
                bill_no = gen_bill_no(conn, "grey_purchases", "bill_no", "CG", date_str)

                ensure_partner(conn, supplier, "supplier", "色布" if cat == "色布" else "白坯")
                ensure_fabric(conn, fabric, unit)

                cur = conn.execute(
                    """
                    INSERT INTO grey_purchases (
                        bill_no, date, category, supplier_name, fabric_name, rolls,
                        quantity, unit, meters, used_meters, unit_price, amount,
                        warehouse_id, notes, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bill_no, date_str, cat, supplier, fabric, rolls,
                        qty, unit, meters, meters if cat == "色布" else 0.0,
                        price, amount, wh_id, (body.get("notes") or "").strip(),
                        user["display_name"], now,
                    ),
                )
                gp_id = cur.lastrowid

                # 色布直采直接生成可售缸货进入主库，无需再投坯
                if cat == "色布" and meters > 0:
                    lot_no = gen_bill_no(conn, "dye_lots", "lot_no", "SB", date_str)
                    uc = round(amount / meters, 4) if meters > 0 else 0
                    conn.execute(
                        """
                        INSERT INTO dye_lots (
                            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
                            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
                            dye_finish_date, finished_meters, finished_rolls, total_cost, unit_cost,
                            stock_meters, warehouse_id, status, notes, created_at
                        ) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '在售', ?, ?)
                        """,
                        (
                            lot_no, fabric, (body.get("color") or "现货色").strip(), supplier, date_str,
                            gp_id, meters, rolls, uc, amount,
                            date_str, meters, rolls, amount, uc,
                            meters, wh_id, "色布直采入库", now,
                        ),
                    )

                conn.commit()
                return self._send_json({"id": gp_id, "bill_no": bill_no}, 201)

            # 1B. 同品种多供应商批量进白坯（一次录入自动拆成多张独立采购单）
            if path == "/api/purchases/batch":
                if user["role"] not in ("老板", "仓管"):
                    return self._send_json({"error": "仅老板或仓管可操作采购入库"}, 403)
                date_str = (body.get("date") or today_str()).strip()
                cat = body.get("category") or "白坯"
                fabric = (body.get("fabric_name") or "").strip()
                unit = body.get("unit") or "米"
                rows_in = body.get("items") or []
                if not fabric or not rows_in:
                    return self._send_json({"error": "请填写品名并至少录入一家供应商明细"}, 400)
                wh_id = int(body.get("warehouse_id") or get_main_warehouse_id(conn))
                ensure_fabric(conn, fabric, unit)

                created = []
                for idx_r, it in enumerate(rows_in, 1):
                    supplier = (it.get("supplier_name") or "").strip()
                    qty = round(float(it.get("quantity") or 0), 2)
                    rolls = float(it.get("rolls") or 0)
                    price = float(it.get("unit_price") or 0)
                    if not supplier or qty <= 0:
                        conn.rollback()
                        return self._send_json({"error": f"第 {idx_r} 行请填写供应商和大于 0 的数量"}, 400)
                    meters = to_meters(qty, unit)
                    amount = round(qty * price, 2)
                    bill_no = gen_bill_no(conn, "grey_purchases", "bill_no", "CG", date_str)
                    ensure_partner(conn, supplier, "supplier", "色布" if cat == "色布" else "白坯")
                    cur = conn.execute(
                        """
                        INSERT INTO grey_purchases (
                            bill_no, date, category, supplier_name, fabric_name, rolls,
                            quantity, unit, meters, used_meters, unit_price, amount,
                            warehouse_id, notes, created_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            bill_no, date_str, cat, supplier, fabric, rolls,
                            qty, unit, meters, meters if cat == "色布" else 0.0,
                            price, amount, wh_id, (it.get("notes") or "").strip(),
                            user["display_name"], now,
                        ),
                    )
                    gp_id = cur.lastrowid
                    if cat == "色布" and meters > 0:
                        lot_no = gen_bill_no(conn, "dye_lots", "lot_no", "SB", date_str)
                        uc = round(amount / meters, 4) if meters > 0 else 0
                        conn.execute(
                            """
                            INSERT INTO dye_lots (
                                lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
                                grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
                                dye_finish_date, finished_meters, finished_rolls, total_cost, unit_cost,
                                stock_meters, warehouse_id, status, notes, created_at
                            ) VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '在售', ?, ?)
                            """,
                            (
                                lot_no, fabric, (it.get("color") or "现货色").strip(), supplier, date_str,
                                gp_id, meters, rolls, uc, amount,
                                date_str, meters, rolls, amount, uc,
                                meters, wh_id, "色布直采入库", now,
                            ),
                        )
                    created.append({"id": gp_id, "bill_no": bill_no, "supplier_name": supplier, "meters": meters, "amount": amount})
                conn.commit()
                return self._send_json({"ok": True, "count": len(created), "created": created}, 201)

            # 2. 投坯成一缸（支持单批投坯 & 跨批次/跨供应商合并拼缸，白坯扣减 + 自动转仓到染厂临时库）
            if path == "/api/dye-lots/throw":
                if user["role"] not in ("老板", "仓管"):
                    return self._send_json({"error": "仅老板或仓管可操作投坯"}, 403)
                dye_house = (body.get("dye_house_name") or "").strip()
                throw_rolls = float(body.get("throw_rolls") or 0)
                if not dye_house:
                    return self._send_json({"error": "请选择染厂"}, 400)

                raw_sources = body.get("sources")
                if raw_sources and isinstance(raw_sources, list):
                    src_reqs = []
                    for s in raw_sources:
                        sid = int(s.get("grey_purchase_id") or 0)
                        sm = round(float(s.get("meters") or 0), 2)
                        if sid > 0 and sm > 0:
                            src_reqs.append({"grey_purchase_id": sid, "meters": sm})
                else:
                    gp_id = int(body.get("grey_purchase_id") or 0)
                    tm = round(float(body.get("throw_meters") or 0), 2)
                    src_reqs = [{"grey_purchase_id": gp_id, "meters": tm}] if (gp_id > 0 and tm > 0) else []

                if not src_reqs:
                    return self._send_json({"error": "请选择白坯批次并填写大于 0 的投坯米数"}, 400)

                merged_req = {}
                for sr in src_reqs:
                    merged_req[sr["grey_purchase_id"]] = round(merged_req.get(sr["grey_purchase_id"], 0.0) + sr["meters"], 2)

                resolved_sources = []
                target_fabric = None
                total_grey_m = 0.0
                total_grey_cost = 0.0
                supplier_order = []

                for sid, use_m in merged_req.items():
                    gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (sid,)).fetchone()
                    if not gp or gp["category"] != "白坯":
                        return self._send_json({"error": f"白坯批次 ID {sid} 不存在"}, 404)
                    if target_fabric is None:
                        target_fabric = gp["fabric_name"]
                    elif (gp["fabric_name"] or "").strip().lower() != (target_fabric or "").strip().lower():
                        return self._send_json({"error": f"合并投坯必须为相同品名（发现「{target_fabric}」与「{gp['fabric_name']}」）"}, 400)
                    rem = round(float(gp["meters"] or 0) - float(gp["used_meters"] or 0), 2)
                    if use_m > rem + 0.01:
                        return self._send_json({"error": f"白坯批次 {gp['bill_no']}（{gp['supplier_name']}）可用库存不足！当前仅剩 {rem} 米，本次需领用 {use_m} 米"}, 400)
                    uc = round(float(gp["amount"] or 0) / float(gp["meters"] or 1), 4) if float(gp["meters"] or 0) > 0 else float(gp["unit_price"] or 0)
                    c_amt = round(use_m * uc, 2)
                    total_grey_m = round(total_grey_m + use_m, 2)
                    total_grey_cost = round(total_grey_cost + c_amt, 2)
                    if gp["supplier_name"] and gp["supplier_name"] not in supplier_order:
                        supplier_order.append(gp["supplier_name"])
                    resolved_sources.append({
                        "gp": gp,
                        "grey_purchase_id": sid,
                        "supplier_name": gp["supplier_name"],
                        "bill_no": gp["bill_no"],
                        "warehouse_id": gp["warehouse_id"],
                        "meters": use_m,
                        "unit_cost": uc,
                        "cost_amount": c_amt,
                    })

                throw_date = (body.get("throw_date") or today_str()).strip()
                lot_no = (body.get("lot_no") or "").strip() or gen_bill_no(conn, "dye_lots", "lot_no", "G", throw_date)
                if conn.execute("SELECT 1 FROM dye_lots WHERE lot_no = ?", (lot_no,)).fetchone():
                    return self._send_json({"error": f"缸号「{lot_no}」已存在，请换一个缸号或留空由系统自动生成"}, 400)

                grey_uc = round(total_grey_cost / total_grey_m, 4) if total_grey_m > 0 else 0.0
                combined_supplier = " + ".join(supplier_order) if supplier_order else ""

                ensure_partner(conn, dye_house, "processor", "染厂")
                to_wh_id = ensure_processor_warehouse(conn, dye_house, "染厂")

                for rs in resolved_sources:
                    conn.execute(
                        "UPDATE grey_purchases SET used_meters = ROUND(used_meters + ?, 2) WHERE id = ?",
                        (rs["meters"], rs["grey_purchase_id"]),
                    )

                cur = conn.execute(
                    """
                    INSERT INTO dye_lots (
                        lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
                        grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
                        dye_house_name, dye_process, dye_unit_price, dye_extra_fee,
                        total_cost, unit_cost, stock_meters, warehouse_id, status, notes, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '在制', ?, ?)
                    """,
                    (
                        lot_no, target_fabric, (body.get("color") or "").strip(),
                        combined_supplier, (body.get("salesperson_name") or "").strip(), throw_date,
                        resolved_sources[0]["grey_purchase_id"], total_grey_m, throw_rolls, grey_uc, total_grey_cost,
                        dye_house, (body.get("dye_process") or "常规染色").strip(),
                        float(body.get("dye_unit_price") or 0), float(body.get("dye_extra_fee") or 0),
                        total_grey_cost, grey_uc, total_grey_m, to_wh_id,
                        (body.get("notes") or "").strip(), now,
                    ),
                )
                lot_id = cur.lastrowid

                for rs in resolved_sources:
                    conn.execute(
                        """
                        INSERT INTO dye_lot_grey_sources (
                            dye_lot_id, grey_purchase_id, supplier_name, bill_no, meters, unit_cost, cost_amount
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (lot_id, rs["grey_purchase_id"], rs["supplier_name"], rs["bill_no"], rs["meters"], rs["unit_cost"], rs["cost_amount"]),
                    )

                # 自动生成投坯转仓记录
                tr_no = gen_bill_no(conn, "transfers", "bill_no", "DB", throw_date)
                src_note = (
                    "拼缸投坯：" + " + ".join(f"{rs['supplier_name']}({rs['bill_no']}) {rs['meters']}米" for rs in resolved_sources)
                    if len(resolved_sources) > 1
                    else f"从 {resolved_sources[0]['bill_no']} 投坯至 {dye_house}"
                )
                conn.execute(
                    """
                    INSERT INTO transfers (
                        bill_no, date, from_warehouse_id, to_warehouse_id, item_type,
                        ref_id, ref_no, fabric_name, meters, rolls, transfer_type, operator, notes, created_at
                    ) VALUES (?, ?, ?, ?, '白坯', ?, ?, ?, ?, ?, '投坯自动转仓', ?, ?, ?)
                    """,
                    (
                        tr_no, throw_date, resolved_sources[0]["warehouse_id"], to_wh_id,
                        lot_id, lot_no, target_fabric, total_grey_m, throw_rolls,
                        user["display_name"], src_note, now,
                    ),
                )
                conn.commit()
                return self._send_json({"id": lot_id, "lot_no": lot_no, "source_count": len(resolved_sources)}, 201)

            # 3. 染厂出仓完工确认（自动计算损耗率 + 染费 + 可留在染厂仓或转回主库）
            if path.startswith("/api/dye-lots/") and path.endswith("/finish-dye"):
                lot_id = int(path.split("/")[-2])
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                if not lot:
                    return self._send_json({"error": "缸号不存在"}, 404)

                fin_unit = body.get("finished_unit") or "米"
                fin_qty = round(float(body.get("finished_meters") or 0), 2)
                fin_m = to_meters(fin_qty, fin_unit)
                fin_rolls = float(body.get("finished_rolls") or lot["grey_rolls"])
                if fin_m <= 0:
                    return self._send_json({"error": "实际成品数量必须大于 0"}, 400)
                dye_price = float(body.get("dye_unit_price") if body.get("dye_unit_price") not in (None, "") else lot["dye_unit_price"])
                dye_extra = float(body.get("dye_extra_fee") or 0)
                dye_fee = round(fin_qty * dye_price, 2)
                fin_date = (body.get("dye_finish_date") or today_str()).strip()
                to_wh_id = int(body.get("to_warehouse_id") or lot["warehouse_id"])
                is_issue = 1 if body.get("is_issue") else 0
                issue_note = (body.get("issue_note") or "").strip()

                old_wh_id = lot["warehouse_id"]
                conn.execute(
                    """
                    UPDATE dye_lots SET
                        finished_meters = ?, finished_rolls = ?, dye_unit_price = ?,
                        dye_extra_fee = ?, dye_fee = ?, dye_finish_date = ?,
                        warehouse_id = ?, is_issue = ?, issue_note = ?
                    WHERE id = ?
                    """,
                    (fin_m, fin_rolls, dye_price, dye_extra, dye_fee, fin_date, to_wh_id, is_issue, issue_note, lot_id),
                )
                recalc_dye_lot(conn, lot_id)

                if old_wh_id != to_wh_id:
                    tr_no = gen_bill_no(conn, "transfers", "bill_no", "DB", fin_date)
                    conn.execute(
                        """
                        INSERT INTO transfers (
                            bill_no, date, from_warehouse_id, to_warehouse_id, item_type,
                            ref_id, ref_no, fabric_name, meters, rolls, transfer_type, operator, notes, created_at
                        ) VALUES (?, ?, ?, ?, '缸货', ?, ?, ?, ?, ?, '加工回主库', ?, ?, ?)
                        """,
                        (
                            tr_no, fin_date, old_wh_id, to_wh_id, lot_id, lot["lot_no"],
                            lot["fabric_name"], fin_m, fin_rolls, user["display_name"],
                            f"染厂出仓，投坯 {lot['grey_meters']}米 -> 成品 {fin_qty}{fin_unit}({fin_m}米)", now,
                        ),
                    )
                conn.commit()
                return self._send_json({"ok": True})

            # 4A. 发料至后整厂（支持部分拆段，自动转入{后整厂}·后整仓，状态变为「后整中」，剩余留在染厂仓！）
            if path.startswith("/api/dye-lots/") and path.endswith("/send-finish"):
                lot_id = int(path.split("/")[-2])
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                if not lot:
                    return self._send_json({"error": "缸号不存在"}, 404)
                f_house = (body.get("finish_house_name") or "").strip()
                if not f_house:
                    return self._send_json({"error": "请填写后整厂名称"}, 400)
                f_proc = (body.get("finish_process") or "贴膜").strip()
                f_unit = body.get("finish_unit") or "码"
                f_qty = float(body.get("send_qty") or 0)
                if f_qty <= 0:
                    return self._send_json({"error": "投入后整的数量必须大于 0"}, 400)
                f_price = float(body.get("finish_unit_price") or 0)
                f_date = (body.get("send_date") or today_str()).strip()

                ensure_partner(conn, f_house, "processor", "后整")
                to_wh_id = ensure_processor_warehouse(conn, f_house, "后整")

                send_meters = to_meters(f_qty, f_unit)
                avail_meters = float(lot["stock_meters"] or 0)
                if send_meters > avail_meters + 1.0:
                    return self._send_json(
                        {"error": f"发往后整的数量({send_meters}米)超过当前可用库存({avail_meters}米)"},
                        400,
                    )

                old_wh_id = lot["warehouse_id"]
                target_lot_id = lot_id
                target_lot_no = lot["lot_no"]
                is_partial = send_meters < avail_meters - 0.5

                if is_partial:
                    target_lot_id = split_dye_lot(conn, lot, send_meters, to_wh_id, now)
                    target_lot_no = conn.execute("SELECT lot_no FROM dye_lots WHERE id=?", (target_lot_id,)).fetchone()["lot_no"]

                max_step = conn.execute(
                    "SELECT COALESCE(MAX(step_no), 0) FROM finishing_steps WHERE dye_lot_id = ?",
                    (target_lot_id,),
                ).fetchone()[0]
                next_step = int(max_step) + 1

                conn.execute(
                    """
                    INSERT INTO finishing_steps (
                        dye_lot_id, step_no, finish_house_name, process_name, send_date,
                        input_meters, output_unit, unit_price, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '后整中', ?)
                    """,
                    (target_lot_id, next_step, f_house, f_proc, f_date, send_meters, f_unit, f_price, now),
                )
                conn.execute("UPDATE dye_lots SET warehouse_id = ? WHERE id = ?", (to_wh_id, target_lot_id))
                recalc_dye_lot(conn, target_lot_id)

                if old_wh_id != to_wh_id:
                    tr_no = gen_bill_no(conn, "transfers", "bill_no", "DB", f_date)
                    t_lot = conn.execute("SELECT * FROM dye_lots WHERE id=?", (target_lot_id,)).fetchone()
                    conn.execute(
                        """
                        INSERT INTO transfers (
                            bill_no, date, from_warehouse_id, to_warehouse_id, item_type,
                            ref_id, ref_no, fabric_name, meters, rolls, transfer_type, operator, notes, created_at
                        ) VALUES (?, ?, ?, ?, '缸货', ?, ?, ?, ?, ?, '厂间转加工', ?, ?, ?)
                        """,
                        (
                            tr_no, f_date, old_wh_id, to_wh_id, target_lot_id, target_lot_no,
                            lot["fabric_name"], send_meters, t_lot["finished_rolls"] or t_lot["grey_rolls"],
                            user["display_name"],
                            f"第{next_step}道后整({'拆段' if is_partial else '整缸'})发 {f_house} ({f_proc} {f_qty}{f_unit})",
                            now,
                        ),
                    )
                conn.commit()
                return self._send_json({"ok": True, "split": is_partial, "lot_no": target_lot_no, "step_no": next_step})

            # 4B. 后整完工确认（支持多道后整：更新当前后整工序的产出、损耗与费用！）
            if path.startswith("/api/dye-lots/") and path.endswith("/complete-finish"):
                lot_id = int(path.split("/")[-2])
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                if not lot:
                    return self._send_json({"error": "缸号不存在"}, 404)

                step_id = body.get("step_id")
                if step_id:
                    step = conn.execute(
                        "SELECT * FROM finishing_steps WHERE id = ? AND dye_lot_id = ?",
                        (int(step_id), lot_id),
                    ).fetchone()
                else:
                    step = conn.execute(
                        "SELECT * FROM finishing_steps WHERE dye_lot_id = ? AND status = '后整中' ORDER BY step_no DESC LIMIT 1",
                        (lot_id,),
                    ).fetchone()
                if not step:
                    return self._send_json({"error": "未找到进行中的后整工序"}, 404)

                out_unit = body.get("finish_unit") or step["output_unit"] or "码"
                out_qty = round(float(body.get("output_qty") or 0), 2)
                if out_qty <= 0:
                    return self._send_json({"error": "后整实际产出数量必须大于 0"}, 400)
                out_meters = to_meters(out_qty, out_unit)
                in_m = float(step["input_meters"] or 0)
                loss_m = round(in_m - out_meters, 2) if in_m > 0 else 0.0
                loss_r = round(loss_m / in_m * 100, 1) if in_m > 0 else 0.0
                f_price = float(body.get("finish_unit_price") if body.get("finish_unit_price") not in (None, "") else step["unit_price"])
                f_fee = round(float(body.get("finish_fee")) if body.get("finish_fee") not in (None, "") else out_qty * f_price, 2)
                f_date = (body.get("finish_date") or today_str()).strip()
                to_wh_id = int(body.get("to_warehouse_id") or lot["warehouse_id"])
                roll_details = (body.get("roll_details") or "").strip()
                roll_nums = [x for x in re.split(r"[\s,，、;；+\n\r]+", roll_details) if x and x.replace(".", "", 1).isdigit()]

                old_wh_id = lot["warehouse_id"]
                conn.execute(
                    """
                    UPDATE finishing_steps SET
                        output_unit = ?, output_qty = ?, output_meters = ?,
                        loss_meters = ?, loss_rate = ?, unit_price = ?, fee = ?,
                        complete_date = ?, roll_details = ?, status = '已完工'
                    WHERE id = ?
                    """,
                    (out_unit, out_qty, out_meters, loss_m, loss_r, f_price, f_fee, f_date, roll_details, step["id"]),
                )
                if roll_nums:
                    conn.execute("UPDATE dye_lots SET warehouse_id = ?, finished_rolls = ? WHERE id = ?", (to_wh_id, len(roll_nums), lot_id))
                else:
                    conn.execute("UPDATE dye_lots SET warehouse_id = ? WHERE id = ?", (to_wh_id, lot_id))
                recalc_dye_lot(conn, lot_id)

                if old_wh_id != to_wh_id:
                    tr_no = gen_bill_no(conn, "transfers", "bill_no", "DB", f_date)
                    conn.execute(
                        """
                        INSERT INTO transfers (
                            bill_no, date, from_warehouse_id, to_warehouse_id, item_type,
                            ref_id, ref_no, fabric_name, meters, rolls, transfer_type, operator, notes, created_at
                        ) VALUES (?, ?, ?, ?, '缸货', ?, ?, ?, ?, ?, '加工回主库', ?, ?, ?)
                        """,
                        (
                            tr_no, f_date, old_wh_id, to_wh_id, lot_id, lot["lot_no"],
                            lot["fabric_name"], out_meters, lot["finished_rolls"] or lot["grey_rolls"],
                            user["display_name"],
                            f"第{step['step_no']}道后整完工出仓，投入 {in_m}米 -> 产出 {out_qty}{out_unit}({out_meters}米)",
                            now,
                        ),
                    )
                conn.commit()
                return self._send_json({"ok": True})

            # 4C. 超耗 / 品质理赔扣款（自动扣责任方应付 + 标记缸号已赔 + 冲减本缸成本）
            if path.startswith("/api/dye-lots/") and path.endswith("/claim"):
                lot_id = int(path.split("/")[-2])
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                if not lot:
                    return self._send_json({"error": "缸号不存在"}, 404)
                partner_name = (body.get("partner_name") or "").strip()
                partner_cat = body.get("partner_category") or "processor"
                amt = round(float(body.get("amount") or 0), 2)
                if not partner_name or amt <= 0:
                    return self._send_json({"error": "请选择责任方并填写大于 0 的理赔金额"}, 400)
                c_date = (body.get("date") or today_str()).strip()
                reason = (body.get("reason") or "超耗理赔").strip()
                notes = (body.get("notes") or f"缸号 {lot['lot_no']} {lot['fabric_name']} {reason}").strip()

                conn.execute(
                    """
                    INSERT INTO adjustments (date, partner_name, partner_category, reason, amount, notes, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (c_date, partner_name, partner_cat, reason, -abs(amt), notes, user["display_name"], now),
                )
                prev_note = (lot["claim_note"] or "").strip()
                new_note = f"{prev_note}; {partner_name}赔¥{amt:.2f}({reason})" if prev_note else f"{partner_name}赔¥{amt:.2f}({reason})"
                conn.execute(
                    """
                    UPDATE dye_lots SET
                        claim_amount = ROUND(COALESCE(claim_amount, 0) + ?, 2),
                        claim_partner = ?,
                        claim_note = ?
                    WHERE id = ?
                    """,
                    (abs(amt), partner_name, new_note, lot_id),
                )
                recalc_dye_lot(conn, lot_id)
                conn.commit()
                return self._send_json({"ok": True})

            # 5. 手工调拨转仓（支持部分数量拆仓，剩余留在原仓库！）
            if path == "/api/transfers":
                lot_id = int(body.get("dye_lot_id"))
                to_wh_id = int(body.get("to_warehouse_id"))
                date_str = (body.get("date") or today_str()).strip()
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                if not lot:
                    return self._send_json({"error": "缸号不存在"}, 404)
                if lot["warehouse_id"] == to_wh_id:
                    return self._send_json({"error": "调出仓与调入仓不能相同"}, 400)

                avail = float(lot["stock_meters"] or 0)
                t_unit = body.get("unit") or "米"
                raw_qty = body.get("quantity")
                move_m = to_meters(float(raw_qty), t_unit) if raw_qty not in (None, "") else avail
                if move_m <= 0:
                    return self._send_json({"error": "调拨数量必须大于 0"}, 400)
                if move_m > avail + 1.0:
                    return self._send_json({"error": f"调拨数量({move_m}米)超过当前库存({avail}米)"}, 400)

                old_wh_id = lot["warehouse_id"]
                is_partial = move_m < avail - 0.5
                target_id = lot_id
                target_no = lot["lot_no"]
                if is_partial:
                    target_id = split_dye_lot(conn, lot, move_m, to_wh_id, now)
                    target_no = conn.execute("SELECT lot_no FROM dye_lots WHERE id=?", (target_id,)).fetchone()["lot_no"]
                else:
                    conn.execute("UPDATE dye_lots SET warehouse_id = ? WHERE id = ?", (to_wh_id, lot_id))

                t_lot = conn.execute("SELECT * FROM dye_lots WHERE id=?", (target_id,)).fetchone()
                tr_no = gen_bill_no(conn, "transfers", "bill_no", "DB", date_str)
                conn.execute(
                    """
                    INSERT INTO transfers (
                        bill_no, date, from_warehouse_id, to_warehouse_id, item_type,
                        ref_id, ref_no, fabric_name, meters, rolls, transfer_type, operator, notes, created_at
                    ) VALUES (?, ?, ?, ?, '缸货', ?, ?, ?, ?, ?, '手工调拨', ?, ?, ?)
                    """,
                    (
                        tr_no, date_str, old_wh_id, to_wh_id, target_id, target_no,
                        lot["fabric_name"], t_lot["stock_meters"], t_lot["finished_rolls"] or t_lot["grey_rolls"],
                        (body.get("operator") or user["display_name"]).strip(),
                        (body.get("notes") or ("部分拆仓调拨" if is_partial else "")).strip(), now,
                    ),
                )
                conn.commit()
                return self._send_json({"bill_no": tr_no, "split": is_partial, "lot_no": target_no}, 201)

            # 6. 开销售单（自动扣缸货库存 + 计算毛利与业务员提成）
            if path == "/api/sales":
                if user["role"] not in ("老板", "业务员"):
                    return self._send_json({"error": "仅老板或业务员可开销售单"}, 403)
                customer = (body.get("customer_name") or "").strip()
                items = body.get("items") or []
                if not customer or not items:
                    return self._send_json({"error": "请选择客户并至少填写一行明细"}, 400)

                date_str = (body.get("date") or today_str()).strip()
                sp_name = (body.get("salesperson_name") or "").strip()
                unit = body.get("unit") or "米"
                is_pending = bool(body.get("is_pending"))
                freight_fee = round(float(body.get("freight_fee") or 0), 2)
                bill_no = gen_bill_no(conn, "sales_orders", "bill_no", "XS", date_str)

                ensure_partner(conn, customer, "customer", "公司", sp_name)

                total_rolls = 0.0
                total_qty = 0.0
                total_meters = 0.0
                total_amount = 0.0
                total_cost = 0.0
                prepared = []

                for it in items:
                    qty = float(it.get("quantity") or 0)
                    price = float(it.get("unit_price") or 0)
                    rolls = float(it.get("rolls") or 0)
                    meters = to_meters(qty, unit)
                    amt = round(qty * price, 2)
                    lot_id = int(it["dye_lot_id"]) if it.get("dye_lot_id") else None
                    gp_id = int(it["grey_purchase_id"]) if it.get("grey_purchase_id") else None
                    lot_no = (it.get("lot_no") or "").strip()
                    fabric = (it.get("fabric_name") or "").strip()
                    color = (it.get("color") or "").strip()
                    wh_id = None
                    uc = float(it.get("unit_cost") or 0)

                    if gp_id:
                        lot_id = None
                        gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (gp_id,)).fetchone()
                        if not gp or gp["category"] != "白坯":
                            return self._send_json({"error": f"白坯批次 ID {gp_id} 不存在"}, 400)
                        rem_m = round(float(gp["meters"] or 0) - float(gp["used_meters"] or 0), 2)
                        if not is_pending and meters > rem_m + 0.01:
                            return self._send_json({"error": f"白坯批次 {gp['bill_no']} 库存不足（仅剩 {rem_m} 米，本次需发 {meters} 米）"}, 400)
                        lot_no = gp["bill_no"]
                        fabric = fabric or gp["fabric_name"]
                        color = color or "白坯"
                        wh_id = gp["warehouse_id"]
                        uc = round(float(gp["amount"] or 0) / float(gp["meters"] or 1), 4) if float(gp["meters"] or 0) > 0 else float(gp["unit_price"] or 0)
                    elif lot_id:
                        lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                        if not lot:
                            return self._send_json({"error": f"缸号 ID {lot_id} 不存在"}, 400)
                        if not is_pending and meters > lot["stock_meters"] + 0.01:
                            return self._send_json({"error": f"缸号 {lot['lot_no']} 库存不足（仅剩 {lot['stock_meters']} 米）"}, 400)
                        lot_no = lot["lot_no"]
                        fabric = fabric or lot["fabric_name"]
                        color = color or lot["color"]
                        wh_id = lot["warehouse_id"]
                        uc = lot["unit_cost"]

                    cost_amt = round(meters * uc, 2)
                    total_rolls += rolls
                    total_qty += qty
                    total_meters += meters
                    total_amount += amt
                    total_cost += cost_amt
                    prepared.append(
                        {
                            "dye_lot_id": lot_id,
                            "grey_purchase_id": gp_id,
                            "lot_no": lot_no,
                            "warehouse_id": wh_id,
                            "fabric_name": fabric,
                            "process_desc": (it.get("process_desc") or "").strip(),
                            "color": color,
                            "roll_details": (it.get("roll_details") or "").strip(),
                            "rolls": rolls,
                            "quantity": qty,
                            "unit": unit,
                            "meters": meters,
                            "unit_price": price,
                            "amount": amt,
                            "unit_cost": uc,
                            "cost_amount": cost_amt,
                        }
                    )

                gross_profit = round(total_amount - total_cost - freight_fee, 2)
                comm = calc_commission(conn, sp_name, total_amount, gross_profit)

                cur = conn.execute(
                    """
                    INSERT INTO sales_orders (
                        bill_no, date, customer_name, salesperson_name, unit,
                        total_rolls, total_qty, total_meters, total_amount, total_cost,
                        freight_fee, gross_profit, commission_amount, status, notes, created_by, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bill_no, date_str, customer, sp_name, unit,
                        round(total_rolls, 2), round(total_qty, 2), round(total_meters, 2),
                        round(total_amount, 2), round(total_cost, 2), freight_fee,
                        gross_profit, comm, "待发货" if is_pending else "已出库",
                        (body.get("notes") or "").strip(), user["display_name"], now,
                    ),
                )
                order_id = cur.lastrowid

                item_ids = []
                for p in prepared:
                    ic = conn.execute(
                        """
                        INSERT INTO sales_items (
                            order_id, dye_lot_id, grey_purchase_id, lot_no, warehouse_id, fabric_name, process_desc,
                            color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            order_id, p["dye_lot_id"], p["grey_purchase_id"], p["lot_no"], p["warehouse_id"], p["fabric_name"],
                            p["process_desc"], p["color"], p["roll_details"], p["rolls"], p["quantity"],
                            p["unit"], p["meters"], p["unit_price"], p["amount"], p["unit_cost"], p["cost_amount"],
                        ),
                    )
                    item_ids.append(ic.lastrowid)
                    if not is_pending:
                        if p["grey_purchase_id"]:
                            conn.execute(
                                "UPDATE grey_purchases SET used_meters = ROUND(used_meters + ?, 2) WHERE id = ?",
                                (p["meters"], p["grey_purchase_id"]),
                            )
                        elif p["dye_lot_id"]:
                            conn.execute(
                                "UPDATE dye_lots SET sold_meters = ROUND(sold_meters + ?, 2) WHERE id = ?",
                                (p["meters"], p["dye_lot_id"]),
                            )
                            recalc_dye_lot(conn, p["dye_lot_id"])

                conn.commit()
                return self._send_json({"id": order_id, "bill_no": bill_no, "item_ids": item_ids}, 201)

            # 销售单配缸分批发货 / 红冲
            if path.startswith("/api/sales/") and path.endswith("/ship"):
                oid = int(path.split("/")[-2])
                o = conn.execute("SELECT * FROM sales_orders WHERE id = ?", (oid,)).fetchone()
                if not o or o["status"] != "待发货":
                    return self._send_json({"error": "仅待发货订单可执行配缸出库"}, 400)

                orig_items = [
                    dict(r)
                    for r in conn.execute("SELECT * FROM sales_items WHERE order_id = ? ORDER BY id", (oid,)).fetchall()
                ]
                req_items = body.get("items")
                ship_date = (body.get("ship_date") or today_str()).strip()
                is_final = bool(body.get("is_final"))
                freight_fee = round(float(body.get("freight_fee") if body.get("freight_fee") not in (None, "") else o["freight_fee"]), 2)
                ship_notes = body.get("notes") if body.get("notes") is not None else o["notes"]
                unit = o["unit"] or "米"

                # Legacy quick-ship fallback when no items payload is supplied
                if not req_items:
                    for it in orig_items:
                        if it.get("grey_purchase_id"):
                            gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (it["grey_purchase_id"],)).fetchone()
                            rem_m = round(float(gp["meters"] or 0) - float(gp["used_meters"] or 0), 2) if gp else 0.0
                            if gp and it["meters"] > rem_m + 0.01:
                                return self._send_json({"error": f"白坯批次 {gp['bill_no']} 库存不足（仅剩 {rem_m} 米）"}, 400)
                            conn.execute(
                                "UPDATE grey_purchases SET used_meters = ROUND(used_meters + ?, 2) WHERE id = ?",
                                (it["meters"], it["grey_purchase_id"]),
                            )
                        elif it["dye_lot_id"]:
                            lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (it["dye_lot_id"],)).fetchone()
                            if lot and it["meters"] > float(lot["stock_meters"] or 0) + 0.01:
                                return self._send_json({"error": f"缸号 {lot['lot_no']} 库存不足（仅剩 {lot['stock_meters']} 米）"}, 400)
                            conn.execute(
                                "UPDATE dye_lots SET sold_meters = ROUND(sold_meters + ?, 2) WHERE id = ?",
                                (it["meters"], it["dye_lot_id"]),
                            )
                            recalc_dye_lot(conn, it["dye_lot_id"])
                    conn.execute("UPDATE sales_orders SET status = '已出库', date = ? WHERE id = ?", (ship_date, oid))
                    conn.commit()
                    return self._send_json({"ok": True, "partial": False, "shipped_order_id": oid, "shipped_bill_no": o["bill_no"], "remaining_qty": 0})

                # Validate and prepare allocated shipment items
                prepared = []
                deduct_by_source = {}
                total_rolls = 0.0
                total_qty = 0.0
                total_meters = 0.0
                total_amount = 0.0
                total_cost = 0.0

                for it in req_items:
                    qty = round(float(it.get("quantity") or 0), 2)
                    if qty <= 0:
                        continue
                    price = float(it.get("unit_price") or 0)
                    rolls = float(it.get("rolls") or 0)
                    meters = to_meters(qty, unit)
                    amt = round(qty * price, 2)
                    lot_id = int(it["dye_lot_id"]) if it.get("dye_lot_id") else None
                    gp_id = int(it["grey_purchase_id"]) if it.get("grey_purchase_id") else None
                    lot_no = (it.get("lot_no") or "").strip()
                    fabric = (it.get("fabric_name") or "").strip()
                    color = (it.get("color") or "").strip()
                    wh_id = None
                    uc = float(it.get("unit_cost") or 0)

                    if gp_id:
                        lot_id = None
                        gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (gp_id,)).fetchone()
                        if not gp or gp["category"] != "白坯":
                            return self._send_json({"error": f"白坯批次 ID {gp_id} 不存在"}, 400)
                        src_item = next((oi for oi in orig_items if oi["id"] == (int(it["source_item_id"]) if it.get("source_item_id") else -1)), None)
                        req_fab = (src_item["fabric_name"] if src_item else fabric).strip()
                        gp_fab = (gp["fabric_name"] or "").strip()
                        if req_fab and gp_fab.lower() != req_fab.lower():
                            return self._send_json({"error": f"白坯批次 {gp['bill_no']} 的品名（{gp_fab}）与订单品名（{req_fab}）不一致，禁止发货"}, 400)
                        rem_m = round(float(gp["meters"] or 0) - float(gp["used_meters"] or 0), 2)
                        if meters > rem_m + 0.01:
                            return self._send_json({"error": f"白坯批次 {gp['bill_no']} 库存不足（仅剩 {rem_m} 米，本次需发 {meters} 米）"}, 400)
                        lot_no = gp["bill_no"]
                        fabric = fabric or gp["fabric_name"]
                        color = color or "白坯"
                        wh_id = gp["warehouse_id"]
                        uc = round(float(gp["amount"] or 0) / float(gp["meters"] or 1), 4) if float(gp["meters"] or 0) > 0 else float(gp["unit_price"] or 0)
                    elif lot_id:
                        lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                        if not lot:
                            return self._send_json({"error": f"缸号 ID {lot_id} 不存在"}, 400)
                        src_item = next((oi for oi in orig_items if oi["id"] == (int(it["source_item_id"]) if it.get("source_item_id") else -1)), None)
                        req_fab = (src_item["fabric_name"] if src_item else fabric).strip()
                        req_col = (src_item["color"] if src_item else color).strip()
                        lot_fab = (lot["fabric_name"] or "").strip()
                        lot_col = (lot["color"] or "").strip()
                        if req_fab and lot_fab.lower() != req_fab.lower():
                            return self._send_json({"error": f"缸号 {lot['lot_no']} 的品名（{lot_fab}）与订单品名（{req_fab}）不一致，禁止发货"}, 400)
                        if req_col and lot_col.lower() != req_col.lower():
                            return self._send_json({"error": f"缸号 {lot['lot_no']} 的色泽（{lot_col or '无色泽'}）与订单色泽（{req_col}）不一致，禁止跨色发货"}, 400)
                        if meters > float(lot["stock_meters"] or 0) + 0.01:
                            return self._send_json({"error": f"缸号 {lot['lot_no']} 库存不足（仅剩 {lot['stock_meters']} 米，本次需发 {meters} 米）"}, 400)
                        lot_no = lot["lot_no"]
                        fabric = fabric or lot["fabric_name"]
                        color = color or lot["color"]
                        wh_id = lot["warehouse_id"]
                        uc = float(lot["unit_cost"] or 0)

                    cost_amt = round(meters * uc, 2)
                    total_rolls += rolls
                    total_qty += qty
                    total_meters += meters
                    total_amount += amt
                    total_cost += cost_amt
                    src_id = int(it["source_item_id"]) if it.get("source_item_id") else None
                    if src_id:
                        deduct_by_source[src_id] = round(deduct_by_source.get(src_id, 0.0) + qty, 2)
                    prepared.append(
                        {
                            "dye_lot_id": lot_id,
                            "grey_purchase_id": gp_id,
                            "lot_no": lot_no,
                            "warehouse_id": wh_id,
                            "fabric_name": fabric,
                            "process_desc": (it.get("process_desc") or "").strip(),
                            "color": color,
                            "roll_details": (it.get("roll_details") or "").strip(),
                            "rolls": rolls,
                            "quantity": qty,
                            "unit": unit,
                            "meters": meters,
                            "unit_price": price,
                            "amount": amt,
                            "unit_cost": uc,
                            "cost_amount": cost_amt,
                        }
                    )

                if not prepared:
                    return self._send_json({"error": "请至少填写一行大于 0 的本次实发数量"}, 400)

                # Calculate remaining unshipped quantities on original pending order
                rem_items = []
                if not is_final:
                    if deduct_by_source:
                        for oi in orig_items:
                            used_q = deduct_by_source.get(oi["id"], 0.0)
                            rem_q = round(float(oi["quantity"] or 0) - used_q, 2)
                            if rem_q > 0.5:
                                rem_m = to_meters(rem_q, unit)
                                rem_amt = round(rem_q * float(oi["unit_price"] or 0), 2)
                                rem_items.append({**oi, "quantity": rem_q, "meters": rem_m, "amount": rem_amt})
                    else:
                        rem_total_q = round(float(o["total_qty"] or 0) - total_qty, 2)
                        if rem_total_q > 0.5 and orig_items:
                            first = orig_items[0]
                            rem_items.append({
                                **first,
                                "quantity": rem_total_q,
                                "meters": to_meters(rem_total_q, unit),
                                "amount": round(rem_total_q * float(first["unit_price"] or 0), 2),
                            })

                gross_profit = round(total_amount - total_cost - freight_fee, 2)
                comm = calc_commission(conn, o["salesperson_name"], total_amount, gross_profit)

                if rem_items:
                    # Partial batch shipment: create a new 已出库 delivery order, keep original 待发货 order with remaining qty
                    new_bill_no = gen_bill_no(conn, "sales_orders", "bill_no", "XS", ship_date)
                    batch_note = f"分批出库(原单 {o['bill_no']})" + (f" · {ship_notes}" if ship_notes and f"原单 {o['bill_no']}" not in ship_notes else "")
                    cur = conn.execute(
                        """
                        INSERT INTO sales_orders (
                            bill_no, date, customer_name, salesperson_name, unit,
                            total_rolls, total_qty, total_meters, total_amount, total_cost,
                            freight_fee, gross_profit, commission_amount, status, notes, created_by, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '已出库', ?, ?, ?)
                        """,
                        (
                            new_bill_no, ship_date, o["customer_name"], o["salesperson_name"], unit,
                            round(total_rolls, 2), round(total_qty, 2), round(total_meters, 2),
                            round(total_amount, 2), round(total_cost, 2), freight_fee,
                            gross_profit, comm, batch_note.strip(), user["display_name"], now,
                        ),
                    )
                    shipped_id = cur.lastrowid
                    for p in prepared:
                        conn.execute(
                            """
                            INSERT INTO sales_items (
                                order_id, dye_lot_id, grey_purchase_id, lot_no, warehouse_id, fabric_name, process_desc,
                                color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                shipped_id, p["dye_lot_id"], p["grey_purchase_id"], p["lot_no"], p["warehouse_id"], p["fabric_name"],
                                p["process_desc"], p["color"], p["roll_details"], p["rolls"], p["quantity"],
                                p["unit"], p["meters"], p["unit_price"], p["amount"], p["unit_cost"], p["cost_amount"],
                            ),
                        )
                        if p["grey_purchase_id"]:
                            conn.execute(
                                "UPDATE grey_purchases SET used_meters = ROUND(used_meters + ?, 2) WHERE id = ?",
                                (p["meters"], p["grey_purchase_id"]),
                            )
                        elif p["dye_lot_id"]:
                            conn.execute(
                                "UPDATE dye_lots SET sold_meters = ROUND(sold_meters + ?, 2) WHERE id = ?",
                                (p["meters"], p["dye_lot_id"]),
                            )
                            recalc_dye_lot(conn, p["dye_lot_id"])

                    # Update original pending order to remaining items
                    conn.execute("DELETE FROM sales_items WHERE order_id = ?", (oid,))
                    r_qty = round(sum(x["quantity"] for x in rem_items), 2)
                    r_m = round(sum(x["meters"] for x in rem_items), 2)
                    r_amt = round(sum(x["amount"] for x in rem_items), 2)
                    for x in rem_items:
                        conn.execute(
                            """
                            INSERT INTO sales_items (
                                order_id, dye_lot_id, lot_no, warehouse_id, fabric_name, process_desc,
                                color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                oid, None, "", None, x["fabric_name"],
                                x["process_desc"], x["color"], "", 0, x["quantity"],
                                unit, x["meters"], x["unit_price"], x["amount"], 0, 0,
                            ),
                        )
                    conn.execute(
                        """
                        UPDATE sales_orders SET
                            total_rolls = 0, total_qty = ?, total_meters = ?, total_amount = ?,
                            total_cost = 0, gross_profit = 0, commission_amount = 0
                        WHERE id = ?
                        """,
                        (r_qty, r_m, r_amt, oid),
                    )
                    conn.commit()
                    return self._send_json({
                        "ok": True,
                        "partial": True,
                        "shipped_order_id": shipped_id,
                        "shipped_bill_no": new_bill_no,
                        "remaining_qty": r_qty,
                    })

                # Final / complete shipment: convert original order itself into 已出库 with allocated lots & real costs
                conn.execute("DELETE FROM sales_items WHERE order_id = ?", (oid,))
                for p in prepared:
                    conn.execute(
                        """
                        INSERT INTO sales_items (
                            order_id, dye_lot_id, grey_purchase_id, lot_no, warehouse_id, fabric_name, process_desc,
                            color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            oid, p["dye_lot_id"], p["grey_purchase_id"], p["lot_no"], p["warehouse_id"], p["fabric_name"],
                            p["process_desc"], p["color"], p["roll_details"], p["rolls"], p["quantity"],
                            p["unit"], p["meters"], p["unit_price"], p["amount"], p["unit_cost"], p["cost_amount"],
                        ),
                    )
                    if p["grey_purchase_id"]:
                        conn.execute(
                            "UPDATE grey_purchases SET used_meters = ROUND(used_meters + ?, 2) WHERE id = ?",
                            (p["meters"], p["grey_purchase_id"]),
                        )
                    elif p["dye_lot_id"]:
                        conn.execute(
                            "UPDATE dye_lots SET sold_meters = ROUND(sold_meters + ?, 2) WHERE id = ?",
                            (p["meters"], p["dye_lot_id"]),
                        )
                        recalc_dye_lot(conn, p["dye_lot_id"])
                conn.execute(
                    """
                    UPDATE sales_orders SET
                        date = ?, total_rolls = ?, total_qty = ?, total_meters = ?,
                        total_amount = ?, total_cost = ?, freight_fee = ?,
                        gross_profit = ?, commission_amount = ?, status = '已出库', notes = ?
                    WHERE id = ?
                    """,
                    (
                        ship_date, round(total_rolls, 2), round(total_qty, 2), round(total_meters, 2),
                        round(total_amount, 2), round(total_cost, 2), freight_fee,
                        gross_profit, comm, (ship_notes or "").strip(), oid,
                    ),
                )
                conn.commit()
                return self._send_json({
                    "ok": True,
                    "partial": False,
                    "shipped_order_id": oid,
                    "shipped_bill_no": o["bill_no"],
                    "remaining_qty": 0,
                })

            if path.startswith("/api/sales/") and path.endswith("/void"):
                oid = int(path.split("/")[-2])
                o = conn.execute("SELECT * FROM sales_orders WHERE id = ?", (oid,)).fetchone()
                if not o or o["status"] == "已红冲":
                    return self._send_json({"error": "订单已红冲"}, 400)
                restored_parent = None
                if o["status"] == "已出库":
                    o_items = conn.execute("SELECT * FROM sales_items WHERE order_id = ?", (oid,)).fetchall()
                    for it in o_items:
                        if it["grey_purchase_id"]:
                            conn.execute(
                                "UPDATE grey_purchases SET used_meters = MAX(0, ROUND(used_meters - ?, 2)) WHERE id = ?",
                                (it["meters"], it["grey_purchase_id"]),
                            )
                        elif it["dye_lot_id"]:
                            conn.execute(
                                "UPDATE dye_lots SET sold_meters = MAX(0, ROUND(sold_meters - ?, 2)) WHERE id = ?",
                                (it["meters"], it["dye_lot_id"]),
                            )
                            recalc_dye_lot(conn, it["dye_lot_id"])
                    restored_parent = restore_batch_to_parent_order(conn, o, o_items)
                conn.execute("UPDATE sales_orders SET status = '已红冲' WHERE id = ?", (oid,))
                conn.commit()
                return self._send_json({"ok": True, "restored_parent_bill_no": restored_parent})

            # 7. 收款 / 付款
            if path == "/api/payments":
                direction = body.get("direction", "in")
                partner = (body.get("partner_name") or "").strip()
                amt = round(float(body.get("amount") or 0), 2)
                if not partner or amt <= 0:
                    return self._send_json({"error": "请填写单位与大于 0 的收付款金额"}, 400)
                date_str = (body.get("date") or today_str()).strip()
                prefix = "SK" if direction == "in" else "FK"
                bill_no = gen_bill_no(conn, "payments", "bill_no", prefix, date_str)
                cat = "customer" if direction == "in" else (body.get("partner_category") or "supplier")
                conn.execute(
                    """
                    INSERT INTO payments (bill_no, date, direction, partner_name, partner_category, account_name, amount, notes, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        bill_no, date_str, direction, partner, cat,
                        body.get("account_name") or "对公账户", amt,
                        (body.get("notes") or "").strip(), user["display_name"], now,
                    ),
                )
                conn.commit()
                return self._send_json({"bill_no": bill_no}, 201)

            # 8. 调账（短码、次品理赔、期初结转等）
            if path == "/api/adjustments":
                partner = (body.get("partner_name") or "").strip()
                amt = round(float(body.get("amount") or 0), 2)
                if not partner or amt == 0:
                    return self._send_json({"error": "请填写单位和非零金额"}, 400)
                direction = body.get("adjust_dir", "decrease") # increase | decrease
                signed = abs(amt) if direction == "increase" else -abs(amt)
                p_cat = body.get("partner_category") or "customer"
                sub_type = body.get("sub_type") or ""
                ensure_partner(conn, partner, p_cat, sub_type)
                conn.execute(
                    """
                    INSERT INTO adjustments (date, partner_name, partner_category, reason, amount, notes, created_by, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        (body.get("date") or today_str()).strip(),
                        partner,
                        p_cat,
                        body.get("reason") or "折让抹零",
                        signed,
                        (body.get("notes") or "").strip(),
                        user["display_name"],
                        now,
                    ),
                )
                conn.commit()
                return self._send_json({"ok": True}, 201)

            # 9. 基础档案与账号权限管理
            if path == "/api/settings/partners":
                name = (body.get("name") or "").strip()
                cat = body.get("category") or "customer"
                sub = body.get("sub_type") or "公司"
                if not name:
                    return self._send_json({"error": "名称不能为空"}, 400)
                conn.execute(
                    """
                    INSERT INTO partners (name, category, sub_type, default_salesperson, credit_days, phone, notes, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        category=excluded.category, sub_type=excluded.sub_type,
                        default_salesperson=excluded.default_salesperson,
                        credit_days=excluded.credit_days, phone=excluded.phone, notes=excluded.notes
                    """,
                    (
                        name, cat, sub, (body.get("default_salesperson") or "").strip(),
                        int(body.get("credit_days") or 30), (body.get("phone") or "").strip(),
                        (body.get("notes") or "").strip(), now,
                    ),
                )
                if cat == "processor":
                    ensure_processor_warehouse(conn, name)
                conn.commit()
                return self._send_json({"ok": True}, 201)

            if path == "/api/settings/salespersons":
                name = (body.get("name") or "").strip()
                if not name:
                    return self._send_json({"error": "姓名不能为空"}, 400)
                conn.execute(
                    """
                    INSERT INTO salespersons (name, commission_type, commission_rate, phone, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET
                        commission_type=excluded.commission_type,
                        commission_rate=excluded.commission_rate,
                        phone=excluded.phone
                    """,
                    (
                        name, body.get("commission_type") or "按毛利",
                        float(body.get("commission_rate") or 10),
                        (body.get("phone") or "").strip(), now,
                    ),
                )
                conn.commit()
                return self._send_json({"ok": True}, 201)

            if path == "/api/settings/fabrics":
                name = (body.get("name") or "").strip()
                if not name:
                    return self._send_json({"error": "品名不能为空"}, 400)
                conn.execute(
                    """
                    INSERT INTO fabrics (name, spec, default_unit, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(name) DO UPDATE SET spec=excluded.spec, default_unit=excluded.default_unit
                    """,
                    (name, (body.get("spec") or "").strip(), body.get("default_unit") or "米", now),
                )
                conn.commit()
                return self._send_json({"ok": True}, 201)

            if path == "/api/settings/process-prices":
                proc = (body.get("process_name") or "").strip()
                if not proc:
                    return self._send_json({"error": "工艺名称不能为空"}, 400)
                conn.execute(
                    """
                    INSERT INTO process_prices (partner_name, process_name, spec, unit_price, unit, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        (body.get("partner_name") or "").strip(), proc,
                        (body.get("spec") or "").strip(), float(body.get("unit_price") or 0),
                        body.get("unit") or "米", now,
                    ),
                )
                conn.commit()
                return self._send_json({"ok": True}, 201)

            if path == "/api/settings/users":
                if user["role"] != "老板":
                    return self._send_json({"error": "仅老板可管理账号"}, 403)
                uname = (body.get("username") or "").strip()
                dname = (body.get("display_name") or uname).strip()
                pwd = body.get("password") or "123456"
                role = body.get("role") or "业务员"
                if not uname:
                    return self._send_json({"error": "账号不能为空"}, 400)
                conn.execute(
                    "INSERT INTO users (username, password_hash, display_name, role, is_active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                    (uname, hash_password(pwd), dname, role, now),
                )
                conn.commit()
                return self._send_json({"ok": True}, 201)

            if path == "/api/settings/sync-warehouses":
                for r in conn.execute("SELECT name FROM partners WHERE category = 'processor'").fetchall():
                    ensure_processor_warehouse(conn, r["name"])
                conn.commit()
                return self._send_json({"ok": True})

            return self._send_json({"error": "Not found"}, 404)
        except Exception as e:
            return self._send_json({"error": str(e)}, 400)
        finally:
            conn.close()

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        conn = get_conn()
        try:
            user = self._require_auth(conn, allowed_roles=["老板", "仓管"])
            if not user:
                return
            body = self._read_json()
            parts = path.strip("/").split("/")

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "purchases":
                gp_id = int(parts[2])
                gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (gp_id,)).fetchone()
                if not gp:
                    return self._send_json({"error": "采购单不存在"}, 404)

                date_str = (body.get("date") or gp["date"]).strip()
                supplier = (body.get("supplier_name") or gp["supplier_name"]).strip()
                fabric = (body.get("fabric_name") or gp["fabric_name"]).strip()
                unit = body.get("unit") or gp["unit"]
                qty = float(body.get("quantity") if body.get("quantity") not in (None, "") else gp["quantity"])
                rolls = float(body.get("rolls") if body.get("rolls") not in (None, "") else gp["rolls"])
                price = float(body.get("unit_price") if body.get("unit_price") not in (None, "") else gp["unit_price"])
                notes = body.get("notes") if "notes" in body else gp["notes"]
                meters = to_meters(qty, unit)
                amount = round(qty * price, 2)

                if gp["category"] == "白坯" and meters < float(gp["used_meters"] or 0) - 0.01:
                    return self._send_json(
                        {"error": f"修改后的入库米数({meters}米)不能小于已投坯米数({gp['used_meters']}米)"},
                        400,
                    )

                ensure_partner(conn, supplier, "supplier", "色布" if gp["category"] == "色布" else "白坯")
                ensure_fabric(conn, fabric, unit)

                conn.execute(
                    """
                    UPDATE grey_purchases SET
                        date = ?, supplier_name = ?, fabric_name = ?, rolls = ?,
                        quantity = ?, unit = ?, meters = ?, unit_price = ?, amount = ?, notes = ?
                    WHERE id = ?
                    """,
                    (date_str, supplier, fabric, rolls, qty, unit, meters, price, amount, (notes or "").strip(), gp_id),
                )

                # Sync linked dye lots (both multi-source dye_lot_grey_sources and legacy grey_purchase_id)
                new_uc = round(amount / meters, 4) if meters > 0 else price
                conn.execute(
                    "UPDATE dye_lot_grey_sources SET supplier_name = ?, unit_cost = ?, cost_amount = ROUND(meters * ?, 2) WHERE grey_purchase_id = ?",
                    (supplier, new_uc, new_uc, gp_id),
                )
                multi_lot_ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT DISTINCT dye_lot_id FROM dye_lot_grey_sources WHERE grey_purchase_id = ?",
                        (gp_id,),
                    ).fetchall()
                ]
                handled_lots = set(multi_lot_ids)
                for mlid in multi_lot_ids:
                    srcs = conn.execute(
                        "SELECT supplier_name, meters, cost_amount FROM dye_lot_grey_sources WHERE dye_lot_id = ? ORDER BY id ASC",
                        (mlid,),
                    ).fetchall()
                    tot_m = round(sum(float(x["meters"] or 0) for x in srcs), 2)
                    tot_c = round(sum(float(x["cost_amount"] or 0) for x in srcs), 2)
                    w_uc = round(tot_c / tot_m, 4) if tot_m > 0 else new_uc
                    sup_list = []
                    for x in srcs:
                        if x["supplier_name"] and x["supplier_name"] not in sup_list:
                            sup_list.append(x["supplier_name"])
                    conn.execute(
                        "UPDATE dye_lots SET fabric_name = ?, supplier_name = ?, grey_unit_cost = ?, grey_cost = ? WHERE id = ?",
                        (fabric, " + ".join(sup_list), w_uc, tot_c, mlid),
                    )
                    recalc_dye_lot(conn, mlid)

                linked_lots = conn.execute(
                    "SELECT id, grey_meters, sold_meters FROM dye_lots WHERE grey_purchase_id = ?",
                    (gp_id,),
                ).fetchall()
                for l in linked_lots:
                    if l["id"] in handled_lots:
                        continue
                    if gp["category"] == "色布" and float(l["sold_meters"] or 0) <= 0.01:
                        conn.execute(
                            """
                            UPDATE dye_lots SET
                                fabric_name = ?, supplier_name = ?, grey_meters = ?, finished_meters = ?,
                                grey_rolls = ?, finished_rolls = ?, grey_unit_cost = ?, grey_cost = ?
                            WHERE id = ?
                            """,
                            (fabric, supplier, meters, meters, rolls, rolls, new_uc, amount, l["id"]),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE dye_lots SET
                                fabric_name = ?, supplier_name = ?,
                                grey_unit_cost = ?, grey_cost = ROUND(grey_meters * ?, 2)
                            WHERE id = ?
                            """,
                            (fabric, supplier, new_uc, new_uc, l["id"]),
                        )
                    recalc_dye_lot(conn, l["id"])

                conn.commit()
                return self._send_json({"ok": True})

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "dye-lots":
                lot_id = int(parts[2])
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                if not lot:
                    return self._send_json({"error": "缸号不存在"}, 404)

                lot_no = (body.get("lot_no") or lot["lot_no"]).strip()
                if lot_no != lot["lot_no"] and conn.execute("SELECT 1 FROM dye_lots WHERE lot_no = ? AND id != ?", (lot_no, lot_id)).fetchone():
                    return self._send_json({"error": f"缸号「{lot_no}」已存在，请换一个缸号"}, 400)
                color = body.get("color") if "color" in body else lot["color"]
                throw_date = (body.get("throw_date") or lot["throw_date"]).strip()
                dye_house = (body.get("dye_house_name") or lot["dye_house_name"]).strip()
                dye_proc = body.get("dye_process") if "dye_process" in body else lot["dye_process"]
                dye_fin_date = body.get("dye_finish_date") if "dye_finish_date" in body else lot["dye_finish_date"]
                fin_unit = body.get("finished_unit") or "米"
                raw_fin = body.get("finished_meters")
                if raw_fin not in (None, ""):
                    fin_qty = round(float(raw_fin), 2)
                    fin_m = to_meters(fin_qty, fin_unit)
                else:
                    fin_qty = float(lot["finished_meters"] or 0)
                    fin_m = fin_qty
                fin_rolls = float(body.get("finished_rolls") if body.get("finished_rolls") not in (None, "") else lot["finished_rolls"])
                dye_price = float(body.get("dye_unit_price") if body.get("dye_unit_price") not in (None, "") else lot["dye_unit_price"])
                dye_extra = float(body.get("dye_extra_fee") if body.get("dye_extra_fee") not in (None, "") else lot["dye_extra_fee"])
                freight = float(body.get("freight_fee") if body.get("freight_fee") not in (None, "") else lot["freight_fee"])
                notes = body.get("notes") if "notes" in body else lot["notes"]
                dye_fee = round(fin_qty * dye_price, 2) if fin_m > 0 else 0.0

                if dye_house:
                    ensure_partner(conn, dye_house, "processor", "染厂")

                conn.execute(
                    """
                    UPDATE dye_lots SET
                        lot_no = ?, color = ?, throw_date = ?, dye_house_name = ?,
                        dye_process = ?, dye_finish_date = ?, finished_meters = ?,
                        finished_rolls = ?, dye_unit_price = ?, dye_extra_fee = ?,
                        dye_fee = ?, freight_fee = ?, notes = ?
                    WHERE id = ?
                    """,
                    (
                        lot_no, (color or "").strip(), throw_date, dye_house,
                        (dye_proc or "").strip(), (dye_fin_date or "").strip(), fin_m,
                        fin_rolls, dye_price, dye_extra, dye_fee, freight,
                        (notes or "").strip(), lot_id,
                    ),
                )
                recalc_dye_lot(conn, lot_id)
                conn.commit()
                return self._send_json({"ok": True})

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "finish-steps":
                step_id = int(parts[2])
                st = conn.execute("SELECT * FROM finishing_steps WHERE id = ?", (step_id,)).fetchone()
                if not st:
                    return self._send_json({"error": "后整工序不存在"}, 404)

                f_house = (body.get("finish_house_name") or st["finish_house_name"]).strip()
                proc = body.get("process_name") if "process_name" in body else st["process_name"]
                send_date = (body.get("send_date") or st["send_date"]).strip()
                comp_date = body.get("complete_date") if "complete_date" in body else st["complete_date"]
                in_m = round(float(body.get("input_meters") if body.get("input_meters") not in (None, "") else st["input_meters"]), 2)
                out_unit = body.get("output_unit") or st["output_unit"] or "码"
                out_qty = round(float(body.get("output_qty") if body.get("output_qty") not in (None, "") else st["output_qty"]), 2)
                unit_price = float(body.get("unit_price") if body.get("unit_price") not in (None, "") else st["unit_price"])
                roll_details = (body.get("roll_details") if "roll_details" in body else (st["roll_details"] if "roll_details" in st.keys() else "")) or ""
                roll_details = roll_details.strip()

                if f_house:
                    ensure_partner(conn, f_house, "processor", "后整")

                if out_qty > 0:
                    out_m = to_meters(out_qty, out_unit)
                    loss_m = round(in_m - out_m, 2) if in_m > 0 else 0.0
                    loss_r = round(loss_m / in_m * 100, 1) if in_m > 0 else 0.0
                    fee = round(out_qty * unit_price, 2)
                    status = "已完工"
                else:
                    out_m = 0.0
                    loss_m = 0.0
                    loss_r = 0.0
                    fee = 0.0
                    status = "后整中"

                conn.execute(
                    """
                    UPDATE finishing_steps SET
                        finish_house_name = ?, process_name = ?, send_date = ?, complete_date = ?,
                        input_meters = ?, output_unit = ?, output_qty = ?, output_meters = ?,
                        loss_meters = ?, loss_rate = ?, unit_price = ?, fee = ?, roll_details = ?, status = ?
                    WHERE id = ?
                    """,
                    (
                        f_house, (proc or "").strip(), send_date, (comp_date or "").strip(),
                        in_m, out_unit, out_qty, out_m, loss_m, loss_r,
                        unit_price, fee, roll_details, status, step_id,
                    ),
                )
                roll_nums = [x for x in re.split(r"[\s,，、;；+\n\r]+", roll_details) if x and x.replace(".", "", 1).isdigit()]
                if roll_nums:
                    conn.execute("UPDATE dye_lots SET finished_rolls = ? WHERE id = ?", (len(roll_nums), st["dye_lot_id"]))

                # If step 1 input_meters was reduced below lot's dye finished_meters, split the un-sent remainder back to dye-house warehouse!
                split_rem_m = 0.0
                rem_lot_no = ""
                rem_wh_name = ""
                lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (st["dye_lot_id"],)).fetchone()
                if lot and int(st["step_no"]) == 1 and in_m > 0 and float(lot["finished_meters"] or 0) > in_m + 0.5:
                    fin_m = float(lot["finished_meters"] or 0)
                    grey_m = float(lot["grey_meters"] or 0)
                    split_rem_m = round(fin_m - in_m, 2)
                    rem_ratio = split_rem_m / fin_m if fin_m > 0 else 0.0
                    if lot["dye_house_name"]:
                        rem_wh_id = ensure_processor_warehouse(conn, lot["dye_house_name"], "染厂")
                    else:
                        rem_wh_id = lot["warehouse_id"]
                    rem_wh_row = conn.execute("SELECT name FROM warehouses WHERE id = ?", (rem_wh_id,)).fetchone()
                    rem_wh_name = rem_wh_row["name"] if rem_wh_row else ""

                    r_grey_m = round(grey_m * rem_ratio, 2)
                    r_grey_rolls = round(float(lot["grey_rolls"] or 0) * rem_ratio, 1)
                    r_fin_rolls = round(float(lot["finished_rolls"] or 0) * rem_ratio, 1)
                    r_grey_cost = round(float(lot["grey_cost"] or 0) * rem_ratio, 2)
                    r_dye_fee = round(float(lot["dye_fee"] or 0) * rem_ratio, 2)
                    r_dye_extra = round(float(lot["dye_extra_fee"] or 0) * rem_ratio, 2)
                    r_freight = round(float(lot["freight_fee"] or 0) * rem_ratio, 2)

                    conn.execute(
                        """
                        UPDATE dye_lots SET
                            grey_meters = ?, grey_rolls = ?, grey_cost = ?,
                            finished_meters = ?, finished_rolls = ?,
                            dye_fee = ?, dye_extra_fee = ?, freight_fee = ?
                        WHERE id = ?
                        """,
                        (
                            round(max(0.0, grey_m - r_grey_m), 2),
                            round(max(0.0, float(lot["grey_rolls"] or 0) - r_grey_rolls), 1),
                            round(float(lot["grey_cost"] or 0) - r_grey_cost, 2),
                            in_m,
                            round(max(0.0, float(lot["finished_rolls"] or 0) - r_fin_rolls), 1),
                            round(float(lot["dye_fee"] or 0) - r_dye_fee, 2),
                            round(float(lot["dye_extra_fee"] or 0) - r_dye_extra, 2),
                            round(float(lot["freight_fee"] or 0) - r_freight, 2),
                            lot["id"],
                        ),
                    )
                    rem_lot_no = gen_split_lot_no(conn, lot["lot_no"])
                    cur_rem = conn.execute(
                        """
                        INSERT INTO dye_lots (
                            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
                            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
                            dye_house_name, dye_process, dye_unit_price, dye_extra_fee, dye_fee, dye_finish_date,
                            finished_meters, finished_rolls, finish_house_name, finish_process, finish_unit,
                            finish_qty, finish_unit_price, finish_fee, finish_date, freight_fee,
                            sold_meters, warehouse_id, status, notes, created_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'','','码',0,0,0,'',?,0,?,'在售',?,?)
                        """,
                        (
                            rem_lot_no, lot["fabric_name"], lot["color"], lot["supplier_name"],
                            lot["salesperson_name"], lot["throw_date"], lot["grey_purchase_id"],
                            r_grey_m, r_grey_rolls, lot["grey_unit_cost"], r_grey_cost,
                            lot["dye_house_name"], lot["dye_process"], lot["dye_unit_price"],
                            r_dye_extra, r_dye_fee, lot["dye_finish_date"],
                            split_rem_m, r_fin_rolls, r_freight, rem_wh_id,
                            f"由 {lot['lot_no']} 调减后整投入退回染厂仓", now_str(),
                        ),
                    )
                    recalc_dye_lot(conn, cur_rem.lastrowid)

                recalc_dye_lot(conn, st["dye_lot_id"])
                conn.commit()
                return self._send_json({
                    "ok": True,
                    "split_remainder_meters": split_rem_m,
                    "remainder_lot_no": rem_lot_no,
                    "remainder_warehouse": rem_wh_name,
                })

            if len(parts) == 3 and parts[0] == "api" and parts[1] == "sales":
                if user["role"] not in ("老板", "业务员"):
                    return self._send_json({"error": "仅老板或业务员可修改销售单"}, 403)
                oid = int(parts[2])
                o = conn.execute("SELECT * FROM sales_orders WHERE id = ?", (oid,)).fetchone()
                if not o:
                    return self._send_json({"error": "销售单不存在"}, 404)
                if o["status"] == "已红冲":
                    return self._send_json({"error": "已红冲的销售单不可修改"}, 400)

                customer = (body.get("customer_name") or o["customer_name"]).strip()
                items = body.get("items") or []
                if not customer or not items:
                    return self._send_json({"error": "客户和明细不能为空"}, 400)

                date_str = (body.get("date") or o["date"]).strip()
                sp_name = (body.get("salesperson_name") if "salesperson_name" in body else o["salesperson_name"]) or ""
                sp_name = sp_name.strip()
                unit = body.get("unit") or o["unit"] or "米"
                freight_fee = round(float(body.get("freight_fee") if body.get("freight_fee") not in (None, "") else o["freight_fee"]), 2)
                notes = (body.get("notes") if "notes" in body else o["notes"]) or ""
                notes = notes.strip()
                is_shipped = o["status"] == "已出库"

                ensure_partner(conn, customer, "customer", "公司", sp_name)

                # If already shipped, roll back old lot / grey deductions inside this transaction first
                if is_shipped:
                    old_items = conn.execute("SELECT * FROM sales_items WHERE order_id = ?", (oid,)).fetchall()
                    for old_it in old_items:
                        if old_it["grey_purchase_id"]:
                            conn.execute(
                                "UPDATE grey_purchases SET used_meters = MAX(0, ROUND(used_meters - ?, 2)) WHERE id = ?",
                                (old_it["meters"], old_it["grey_purchase_id"]),
                            )
                        elif old_it["dye_lot_id"]:
                            conn.execute(
                                "UPDATE dye_lots SET sold_meters = MAX(0, ROUND(sold_meters - ?, 2)) WHERE id = ?",
                                (old_it["meters"], old_it["dye_lot_id"]),
                            )
                            recalc_dye_lot(conn, old_it["dye_lot_id"])

                total_rolls = 0.0
                total_qty = 0.0
                total_meters = 0.0
                total_amount = 0.0
                total_cost = 0.0
                prepared = []

                for it in items:
                    qty = round(float(it.get("quantity") or 0), 2)
                    if qty <= 0:
                        continue
                    price = float(it.get("unit_price") or 0)
                    rolls = float(it.get("rolls") or 0)
                    meters = to_meters(qty, unit)
                    amt = round(qty * price, 2)
                    lot_id = int(it["dye_lot_id"]) if it.get("dye_lot_id") else None
                    gp_id = int(it["grey_purchase_id"]) if it.get("grey_purchase_id") else None
                    lot_no = (it.get("lot_no") or "").strip()
                    fabric = (it.get("fabric_name") or "").strip()
                    color = (it.get("color") or "").strip()
                    wh_id = None
                    uc = float(it.get("unit_cost") or 0)

                    if gp_id:
                        lot_id = None
                        gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (gp_id,)).fetchone()
                        if not gp or gp["category"] != "白坯":
                            conn.rollback()
                            return self._send_json({"error": f"白坯批次 ID {gp_id} 不存在"}, 400)
                        rem_m = round(float(gp["meters"] or 0) - float(gp["used_meters"] or 0), 2)
                        if is_shipped and meters > rem_m + 0.01:
                            conn.rollback()
                            return self._send_json({"error": f"白坯批次 {gp['bill_no']} 可用库存不足（仅剩 {rem_m} 米，修改后需 {meters} 米）"}, 400)
                        lot_no = gp["bill_no"]
                        fabric = fabric or gp["fabric_name"]
                        color = color or "白坯"
                        wh_id = gp["warehouse_id"]
                        uc = round(float(gp["amount"] or 0) / float(gp["meters"] or 1), 4) if float(gp["meters"] or 0) > 0 else float(gp["unit_price"] or 0)
                    elif lot_id:
                        lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
                        if not lot:
                            conn.rollback()
                            return self._send_json({"error": f"缸号 ID {lot_id} 不存在"}, 400)
                        if is_shipped and meters > float(lot["stock_meters"] or 0) + 0.01:
                            conn.rollback()
                            return self._send_json({"error": f"缸号 {lot['lot_no']} 可用库存不足（仅剩 {lot['stock_meters']} 米，修改后需 {meters} 米）"}, 400)
                        lot_no = lot["lot_no"]
                        fabric = fabric or lot["fabric_name"]
                        color = color or lot["color"]
                        wh_id = lot["warehouse_id"]
                        uc = float(lot["unit_cost"] or 0)

                    cost_amt = round(meters * uc, 2) if is_shipped else 0.0
                    total_rolls += rolls
                    total_qty += qty
                    total_meters += meters
                    total_amount += amt
                    total_cost += cost_amt
                    prepared.append(
                        {
                            "dye_lot_id": lot_id,
                            "grey_purchase_id": gp_id,
                            "lot_no": lot_no,
                            "warehouse_id": wh_id,
                            "fabric_name": fabric,
                            "process_desc": (it.get("process_desc") or "").strip(),
                            "color": color,
                            "roll_details": (it.get("roll_details") or "").strip(),
                            "rolls": rolls,
                            "quantity": qty,
                            "unit": unit,
                            "meters": meters,
                            "unit_price": price,
                            "amount": amt,
                            "unit_cost": uc if is_shipped else 0.0,
                            "cost_amount": cost_amt,
                        }
                    )

                if not prepared:
                    conn.rollback()
                    return self._send_json({"error": "请至少保留一行大于 0 的明细"}, 400)

                gross_profit = round(total_amount - total_cost - freight_fee, 2) if is_shipped else 0.0
                comm = calc_commission(conn, sp_name, total_amount, gross_profit) if is_shipped else 0.0

                conn.execute("DELETE FROM sales_items WHERE order_id = ?", (oid,))
                for p in prepared:
                    conn.execute(
                        """
                        INSERT INTO sales_items (
                            order_id, dye_lot_id, grey_purchase_id, lot_no, warehouse_id, fabric_name, process_desc,
                            color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            oid, p["dye_lot_id"], p["grey_purchase_id"], p["lot_no"], p["warehouse_id"], p["fabric_name"],
                            p["process_desc"], p["color"], p["roll_details"], p["rolls"], p["quantity"],
                            p["unit"], p["meters"], p["unit_price"], p["amount"], p["unit_cost"], p["cost_amount"],
                        ),
                    )
                    if is_shipped:
                        if p["grey_purchase_id"]:
                            conn.execute(
                                "UPDATE grey_purchases SET used_meters = ROUND(used_meters + ?, 2) WHERE id = ?",
                                (p["meters"], p["grey_purchase_id"]),
                            )
                        elif p["dye_lot_id"]:
                            conn.execute(
                                "UPDATE dye_lots SET sold_meters = ROUND(sold_meters + ?, 2) WHERE id = ?",
                                (p["meters"], p["dye_lot_id"]),
                            )
                            recalc_dye_lot(conn, p["dye_lot_id"])

                conn.execute(
                    """
                    UPDATE sales_orders SET
                        date = ?, customer_name = ?, salesperson_name = ?, unit = ?,
                        total_rolls = ?, total_qty = ?, total_meters = ?, total_amount = ?,
                        total_cost = ?, freight_fee = ?, gross_profit = ?, commission_amount = ?, notes = ?
                    WHERE id = ?
                    """,
                    (
                        date_str, customer, sp_name, unit,
                        round(total_rolls, 2), round(total_qty, 2), round(total_meters, 2),
                        round(total_amount, 2), round(total_cost, 2), freight_fee,
                        gross_profit, comm, notes, oid,
                    ),
                )
                conn.commit()
                return self._send_json({"ok": True, "id": oid, "bill_no": o["bill_no"]})

            return self._send_json({"error": "Not found"}, 404)
        except Exception as e:
            return self._send_json({"error": str(e)}, 400)
        finally:
            conn.close()

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        conn = get_conn()
        try:
            user = self._require_auth(conn, allowed_roles=["老板"])
            if not user:
                return
            parts = path.strip("/").split("/")
            if len(parts) == 3 and parts[0] == "api":
                row_id = int(parts[2])
                if parts[1] == "sales":
                    o = conn.execute("SELECT * FROM sales_orders WHERE id = ?", (row_id,)).fetchone()
                    if not o:
                        return self._send_json({"error": "销售单不存在"}, 404)
                    restored_parent = None
                    if o["status"] == "已出库":
                        o_items = conn.execute("SELECT * FROM sales_items WHERE order_id = ?", (row_id,)).fetchall()
                        for it in o_items:
                            if it["grey_purchase_id"]:
                                conn.execute(
                                    "UPDATE grey_purchases SET used_meters = MAX(0, ROUND(used_meters - ?, 2)) WHERE id = ?",
                                    (it["meters"], it["grey_purchase_id"]),
                                )
                            elif it["dye_lot_id"]:
                                conn.execute(
                                    "UPDATE dye_lots SET sold_meters = MAX(0, ROUND(sold_meters - ?, 2)) WHERE id = ?",
                                    (it["meters"], it["dye_lot_id"]),
                                )
                                recalc_dye_lot(conn, it["dye_lot_id"])
                        restored_parent = restore_batch_to_parent_order(conn, o, o_items)
                    conn.execute("DELETE FROM sales_orders WHERE id = ?", (row_id,))
                    conn.commit()
                    return self._send_json({"ok": True, "restored_parent_bill_no": restored_parent})

                if parts[1] == "dye-lots":
                    lot = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (row_id,)).fetchone()
                    if not lot:
                        return self._send_json({"error": "缸号不存在"}, 404)
                    if float(lot["sold_meters"] or 0) > 0.01:
                        return self._send_json({"error": "该缸号已有销售出库记录，请先删除对应销售单"}, 400)
                    src_rows = conn.execute(
                        "SELECT grey_purchase_id, meters FROM dye_lot_grey_sources WHERE dye_lot_id = ?",
                        (row_id,),
                    ).fetchall()
                    if src_rows:
                        for sr in src_rows:
                            if sr["grey_purchase_id"]:
                                conn.execute(
                                    "UPDATE grey_purchases SET used_meters = MAX(0, ROUND(used_meters - ?, 2)) WHERE id = ?",
                                    (sr["meters"], sr["grey_purchase_id"]),
                                )
                    elif lot["grey_purchase_id"]:
                        conn.execute(
                            "UPDATE grey_purchases SET used_meters = MAX(0, ROUND(used_meters - ?, 2)) WHERE id = ?",
                            (lot["grey_meters"], lot["grey_purchase_id"]),
                        )
                    conn.execute("DELETE FROM transfers WHERE ref_id = ?", (row_id,))
                    conn.execute("DELETE FROM dye_lots WHERE id = ?", (row_id,))
                    conn.commit()
                    return self._send_json({"ok": True})

                if parts[1] == "finish-steps":
                    st = conn.execute("SELECT * FROM finishing_steps WHERE id = ?", (row_id,)).fetchone()
                    if not st:
                        return self._send_json({"error": "后整工序不存在"}, 404)
                    lot_id = st["dye_lot_id"]
                    conn.execute("DELETE FROM finishing_steps WHERE id = ?", (row_id,))
                    recalc_dye_lot(conn, lot_id)
                    conn.commit()
                    return self._send_json({"ok": True})

                if parts[1] == "transfers":
                    conn.execute("DELETE FROM transfers WHERE id = ?", (row_id,))
                    conn.commit()
                    return self._send_json({"ok": True})

                if parts[1] == "purchases":
                    gp = conn.execute("SELECT * FROM grey_purchases WHERE id = ?", (row_id,)).fetchone()
                    if gp and gp["category"] == "色布":
                        conn.execute("DELETE FROM dye_lots WHERE grey_purchase_id = ? AND sold_meters <= 0.01", (row_id,))
                    conn.execute("DELETE FROM grey_purchases WHERE id = ?", (row_id,))
                    conn.commit()
                    return self._send_json({"ok": True})

                table_map = {
                    "payments": "payments",
                    "adjustments": "adjustments",
                    "users": "users",
                }
                if parts[1] in table_map:
                    if parts[1] == "users":
                        u = conn.execute("SELECT id, username, role FROM users WHERE id=?", (row_id,)).fetchone()
                        if u and u["id"] == user["id"]:
                            return self._send_json({"error": "不能删除当前正在登录的账号"}, 400)
                        if u and u["role"] == "老板":
                            boss_cnt = conn.execute("SELECT COUNT(*) FROM users WHERE role='老板' AND is_active=1").fetchone()[0]
                            if boss_cnt <= 1:
                                return self._send_json({"error": "系统至少需保留 1 个老板账号"}, 400)
                    conn.execute(f"DELETE FROM {table_map[parts[1]]} WHERE id = ?", (row_id,))
                    conn.commit()
                    return self._send_json({"ok": True})
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "settings":
                smap = {
                    "partners": "partners",
                    "salespersons": "salespersons",
                    "fabrics": "fabrics",
                    "process-prices": "process_prices",
                }
                if parts[2] in smap:
                    conn.execute(f"DELETE FROM {smap[parts[2]]} WHERE id = ?", (int(parts[3]),))
                    conn.commit()
                    return self._send_json({"ok": True})
            return self._send_json({"error": "Not found"}, 404)
        except Exception as e:
            return self._send_json({"error": str(e)}, 400)
        finally:
            conn.close()


def run():
    init_db()
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((HOST, PORT), LedgerHandler)
    print(f"布料账务系统已启动: http://{HOST}:{PORT}")
    print(f"数据库文件: {DB_PATH}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    run()
