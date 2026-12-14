#!/usr/bin/env python3
"""
Automated acceptance & regression tests for GET /api/alerts/summary and the
home alerts card contract.

Usage:
  # Against main repo (default):
  python3 tests/test_alerts.py

  # Against backend/frontend worktrees before merge:
  FABRIC_REPO_DIR=/path/to/fabric-wt-backend \
  FABRIC_FRONTEND_DIR=/path/to/fabric-wt-frontend \
  python3 tests/test_alerts.py
"""
from __future__ import annotations

import hashlib
import http.cookiejar
import importlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path

MAIN_REPO_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = Path(os.environ.get("FABRIC_REPO_DIR") or MAIN_REPO_DIR).resolve()
FRONTEND_DIR = Path(os.environ.get("FABRIC_FRONTEND_DIR") or REPO_DIR).resolve()

VALID_ROUTES = {
    "home",
    "sales",
    "purchases",
    "process-overview",
    "grey-stock",
    "dye-lots",
    "finish-lots",
    "transfers",
    "inv-overview",
    "inv-warehouses",
    "recon-customers",
    "recon-payables",
    "report-profit",
    "report-monthly",
    "settings",
}


def _stat_if_exists(path: Path):
    if path.exists():
        st = path.stat()
        return (st.st_size, st.st_mtime_ns)
    return None


def _snapshot_db_non_session(db_path: str) -> str:
    """Return a deterministic SHA-256 digest of schema + all non-session table rows."""
    conn = sqlite3.connect(db_path)
    try:
        h = hashlib.sha256()
        tables = [
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        for tbl in tables:
            if tbl == "sessions":
                continue
            h.update(f"TABLE:{tbl}\n".encode("utf-8"))
            rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
            for row in rows:
                h.update((repr(row) + "\n").encode("utf-8"))
        return h.hexdigest()
    finally:
        conn.close()


class _AppHarness:
    """Loads db/seed_data/server from REPO_DIR bound strictly to an isolated temp SQLite DB."""

    _loaded_modules = None

    @classmethod
    def load_modules(cls, initial_db_path: str):
        if cls._loaded_modules is None:
            repo_str = str(REPO_DIR)
            if repo_str not in sys.path:
                sys.path.insert(0, repo_str)
            db_mod = importlib.import_module("db")
            db_mod.DB_PATH = initial_db_path
            seed_mod = importlib.import_module("seed_data")
            server_mod = importlib.import_module("server")
            server_mod.DB_PATH = initial_db_path
            server_mod.STATIC_DIR = str(REPO_DIR / "static")
            cls._loaded_modules = (db_mod, seed_mod, server_mod)
        else:
            db_mod, seed_mod, server_mod = cls._loaded_modules
            db_mod.DB_PATH = initial_db_path
            server_mod.DB_PATH = initial_db_path
            server_mod.STATIC_DIR = str(REPO_DIR / "static")
        return cls._loaded_modules


class AlertsSummaryTestBase(unittest.TestCase):
    _prod_db_before = {}

    @classmethod
    def setUpClass(cls):
        cls._prod_db_before = {
            MAIN_REPO_DIR / "fabric_ledger.db": _stat_if_exists(MAIN_REPO_DIR / "fabric_ledger.db"),
            REPO_DIR / "fabric_ledger.db": _stat_if_exists(REPO_DIR / "fabric_ledger.db"),
        }

    @classmethod
    def tearDownClass(cls):
        for path, before in cls._prod_db_before.items():
            after = _stat_if_exists(path)
            assert after == before, (
                f"Production database {path} was modified! before={before}, after={after}"
            )

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="fabric_alerts_test_")
        self.db_path = os.path.join(self._tmpdir.name, "test_fabric_ledger.db")
        self.db_mod, self.seed_mod, self.server_mod = _AppHarness.load_modules(self.db_path)
        self.db_mod.init_db()

        class QuietHandler(self.server_mod.LedgerHandler):
            def log_message(self, format, *args):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=5)
        self._tmpdir.cleanup()
        # Verify production DB untouched after every individual test
        for path, before in self._prod_db_before.items():
            self.assertEqual(
                _stat_if_exists(path),
                before,
                f"Production DB {path} changed during {self._testMethodName}",
            )

    def make_opener(self):
        cj = http.cookiejar.CookieJar()
        return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    def request_json(self, path: str, method: str = "GET", body=None, opener=None, headers=None):
        op = opener or self.make_opener()
        data = None
        req_headers = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=req_headers, method=method
        )
        try:
            with op.open(req, timeout=10) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, json.loads(raw)
        except urllib.error.HTTPError as e:
            try:
                raw = e.read().decode("utf-8")
                try:
                    parsed = json.loads(raw)
                except Exception:
                    parsed = {"raw": raw}
                return e.code, parsed
            finally:
                e.close()

    def login(self, username: str = "admin", password: str = "123456"):
        opener = self.make_opener()
        status, data = self.request_json(
            "/api/login", method="POST", body={"username": username, "password": password}, opener=opener
        )
        self.assertEqual(status, 200, f"Login failed for {username}: {data}")
        self.assertIn("token", data)
        return opener

    def assert_alerts_schema_and_invariants(self, data: dict):
        required_top = {
            "generated_at",
            "has_alerts",
            "total_count",
            "summary",
            "thresholds",
            "dye_alerts",
            "reconciliation_alerts",
            "inventory_alerts",
        }
        self.assertTrue(required_top.issubset(data.keys()), f"Missing top keys: {required_top - set(data.keys())}")
        self.assertIsInstance(data["generated_at"], str)
        self.assertTrue(len(data["generated_at"]) >= 10)
        self.assertIsInstance(data["has_alerts"], bool)
        self.assertIsInstance(data["total_count"], int)

        summary = data["summary"]
        for k in ("dye_count", "reconciliation_count", "inventory_count"):
            self.assertIsInstance(summary[k], int)
            self.assertGreaterEqual(summary[k], 0)

        thresholds = data["thresholds"]
        for k in (
            "dye_loss_rate_pct",
            "dye_overdue_days",
            "grey_low_stock_meters",
            "finished_low_stock_meters",
            "stagnant_stock_days",
            "reconciliation_top_n",
        ):
            self.assertIn(k, thresholds)
            self.assertIsInstance(thresholds[k], (int, float))
        self.assertEqual(thresholds["reconciliation_top_n"], 3)

        # Dye alerts
        dye = data["dye_alerts"]
        self.assertIsInstance(dye["count"], int)
        self.assertIsInstance(dye["high_loss_count"], int)
        self.assertIsInstance(dye["overdue_count"], int)
        self.assertIsInstance(dye["marked_issue_count"], int)
        self.assertIn(dye["target_route"], VALID_ROUTES)
        self.assertIsInstance(dye["items"], list)
        self.assertEqual(summary["dye_count"], dye["count"])
        self.assertEqual(dye["count"], len(dye["items"]))
        seen_dye_ids = set()
        for it in dye["items"]:
            self.assertNotIn(it["id"], seen_dye_ids, f"Duplicate dye alert lot id={it['id']}")
            seen_dye_ids.add(it["id"])
            self.assertIn(it["alert_type"], {"high_loss", "overdue", "marked_issue"})
            self.assertIn(it["severity"], {"high", "medium", "low"})
            self.assertIn(it["target_route"], VALID_ROUTES)
            self.assertIsInstance(it["target_filter"], dict)
            self.assertIsInstance(it["reasons"], list)
            self.assertTrue(it["reason"])

        # Reconciliation alerts
        recon = data["reconciliation_alerts"]
        for k in ("count", "receivable_count", "payable_count"):
            self.assertIsInstance(recon[k], int)
            self.assertGreaterEqual(recon[k], 0)
        for k in ("receivable_total", "payable_total"):
            self.assertIsInstance(recon[k], (int, float))
            self.assertGreaterEqual(recon[k], 0.0)
        self.assertIn(recon["target_route"], VALID_ROUTES)
        self.assertEqual(summary["reconciliation_count"], recon["count"])
        self.assertEqual(recon["count"], recon["receivable_count"] + recon["payable_count"])

        top_r = recon["top_receivables"]
        top_p = recon["top_payables"]
        self.assertIsInstance(top_r, list)
        self.assertIsInstance(top_p, list)
        self.assertLessEqual(len(top_r), 3)
        self.assertLessEqual(len(top_p), 3)
        self.assertEqual(len(top_r), min(3, recon["receivable_count"]))
        self.assertEqual(len(top_p), min(3, recon["payable_count"]))

        r_amounts = [x["unpaid_amount"] for x in top_r]
        self.assertEqual(r_amounts, sorted(r_amounts, reverse=True))
        for x in top_r:
            self.assertGreater(x["unpaid_amount"], 0.01)
            self.assertEqual(x["partner_type"], "customer")
            self.assertEqual(x["target_route"], "recon-customers")
            self.assertTrue(x["partner_name"])

        p_amounts = [x["unpaid_amount"] for x in top_p]
        self.assertEqual(p_amounts, sorted(p_amounts, reverse=True))
        for x in top_p:
            self.assertGreater(x["unpaid_amount"], 0.01)
            self.assertEqual(x["partner_type"], "payable")
            self.assertEqual(x["target_route"], "recon-payables")
            self.assertTrue(x["partner_name"])

        # Inventory alerts
        inv = data["inventory_alerts"]
        for k in (
            "count",
            "negative_stock_count",
            "pending_shortage_count",
            "low_stock_count",
            "stagnant_stock_count",
        ):
            self.assertIsInstance(inv[k], int)
            self.assertGreaterEqual(inv[k], 0)
        self.assertIn(inv["target_route"], VALID_ROUTES)
        self.assertIsInstance(inv["items"], list)
        self.assertEqual(summary["inventory_count"], inv["count"])
        self.assertEqual(inv["count"], len(inv["items"]))
        self.assertEqual(
            inv["count"],
            inv["negative_stock_count"]
            + inv["pending_shortage_count"]
            + inv["low_stock_count"]
            + inv["stagnant_stock_count"],
        )
        for it in inv["items"]:
            self.assertIn(it["alert_type"], {"negative_stock", "pending_shortage", "low_stock", "stagnant_stock"})
            self.assertIn(it["severity"], {"high", "medium", "low"})
            self.assertIn(it["target_route"], VALID_ROUTES)
            self.assertIsInstance(it["target_filter"], dict)
            self.assertIsInstance(it["reasons"], list)
            self.assertTrue(it["reason"])

        # Global consistency
        expected_total = summary["dye_count"] + summary["reconciliation_count"] + summary["inventory_count"]
        self.assertEqual(data["total_count"], expected_total)
        self.assertEqual(data["has_alerts"], expected_total > 0)


class TestAlertsSummaryAPI(AlertsSummaryTestBase):
    def test_01_unauthenticated_access_rejected(self):
        status, body = self.request_json("/api/alerts/summary")
        self.assertIn(status, (401, 403), f"Expected 401/403 without auth, got {status}: {body}")
        self.assertIn("error", body)

        status2, body2 = self.request_json(
            "/api/alerts/summary",
            headers={"Cookie": "ledger_session=invalid_nonexistent_token_12345"},
        )
        self.assertIn(status2, (401, 403), f"Expected 401/403 with bogus cookie, got {status2}: {body2}")

    def test_02_empty_db_returns_zero_and_no_alerts(self):
        opener = self.login("admin", "123456")
        before_hash = _snapshot_db_non_session(self.db_path)

        status, data = self.request_json("/api/alerts/summary", opener=opener)
        self.assertEqual(status, 200, f"Empty DB failed: {data}")
        self.assert_alerts_schema_and_invariants(data)

        self.assertFalse(data["has_alerts"])
        self.assertEqual(data["total_count"], 0)
        self.assertEqual(data["dye_alerts"]["items"], [])
        self.assertEqual(data["reconciliation_alerts"]["top_receivables"], [])
        self.assertEqual(data["reconciliation_alerts"]["top_payables"], [])
        self.assertEqual(data["reconciliation_alerts"]["receivable_total"], 0.0)
        self.assertEqual(data["reconciliation_alerts"]["payable_total"], 0.0)
        self.assertEqual(data["inventory_alerts"]["items"], [])

        after_hash = _snapshot_db_non_session(self.db_path)
        self.assertEqual(before_hash, after_hash, "GET /api/alerts/summary mutated empty DB")

    def test_03_seeded_db_contract_reconciliation_cross_check_and_readonly(self):
        self.seed_mod.seed()
        opener = self.login("admin", "123456")
        before_hash = _snapshot_db_non_session(self.db_path)

        status, data = self.request_json("/api/alerts/summary", opener=opener)
        self.assertEqual(status, 200, f"Seeded DB failed: {data}")
        self.assert_alerts_schema_and_invariants(data)
        self.assertTrue(data["has_alerts"])

        # Cross-check reconciliation numbers against existing reconciliation endpoints
        st_c, cust_resp = self.request_json("/api/reconciliation/customers?mode=ledger", opener=opener)
        st_p, pay_resp = self.request_json("/api/reconciliation/payables?mode=ledger", opener=opener)
        self.assertEqual(st_c, 200)
        self.assertEqual(st_p, 200)

        expected_unpaid_cust = sorted(
            [r for r in cust_resp["rows"] if float(r.get("unpaid_amount") or 0) > 0.01],
            key=lambda x: (-float(x["unpaid_amount"]), x.get("partner_name") or ""),
        )
        expected_unpaid_pay = sorted(
            [r for r in pay_resp["rows"] if float(r.get("unpaid_amount") or 0) > 0.01],
            key=lambda x: (-float(x["unpaid_amount"]), x.get("partner_name") or ""),
        )

        recon = data["reconciliation_alerts"]
        self.assertEqual(recon["receivable_count"], len(expected_unpaid_cust))
        self.assertAlmostEqual(
            recon["receivable_total"],
            round(sum(float(r["unpaid_amount"]) for r in expected_unpaid_cust), 2),
            places=2,
        )
        self.assertEqual(
            [x["partner_name"] for x in recon["top_receivables"]],
            [x["partner_name"] for x in expected_unpaid_cust[:3]],
        )
        self.assertEqual(recon["payable_count"], len(expected_unpaid_pay))
        self.assertAlmostEqual(
            recon["payable_total"],
            round(sum(float(r["unpaid_amount"]) for r in expected_unpaid_pay), 2),
            places=2,
        )
        self.assertEqual(
            [x["partner_name"] for x in recon["top_payables"]],
            [x["partner_name"] for x in expected_unpaid_pay[:3]],
        )

        # Verify non-admin authenticated user (业务员) can also read summary
        sales_opener = self.login("sales1", "123456")
        st_s, data_s = self.request_json("/api/alerts/summary", opener=sales_opener)
        self.assertEqual(st_s, 200)
        self.assertEqual(data_s["total_count"], data["total_count"])

        # Strict read-only verification
        after_hash = _snapshot_db_non_session(self.db_path)
        self.assertEqual(before_hash, after_hash, "GET /api/alerts/summary modified seeded DB")

    def test_04_healthy_normal_data_produces_zero_alerts(self):
        today = datetime.now().strftime("%Y-%m-%d")
        now = self.db_mod.now_str()
        conn = self.db_mod.get_conn()
        try:
            main_wh = self.db_mod.get_main_warehouse_id(conn)
            self.db_mod.ensure_partner(conn, "正常供应商", "supplier", "白坯")
            self.db_mod.ensure_partner(conn, "正常染厂", "processor", "染厂")
            self.db_mod.ensure_partner(conn, "正常客户", "customer", "公司", "小王")
            wh_dye = self.db_mod.ensure_processor_warehouse(conn, "正常染厂", "染厂")

            # White grey purchase today: 3000m total, 1000m used -> 2000m rem (>=500m), age 0 (<90d)
            gp_id = conn.execute(
                """INSERT INTO grey_purchases
                   (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, created_at)
                   VALUES ('CG-OK-001', ?, '白坯', '正常供应商', '正常面料', 30, 3000, '米', 3000, 1000, 2.0, 6000, ?, ?)""",
                (today, main_wh, now),
            ).lastrowid
            # Pay supplier in full
            conn.execute(
                """INSERT INTO payments (bill_no, date, direction, partner_name, partner_category, account_name, amount, created_at)
                   VALUES ('FK-OK-001', ?, 'out', '正常供应商', 'supplier', '对公账户', 6000, ?)""",
                (today, now),
            )

            # Completed healthy dye lot: loss_rate 10% (<20%), stock 900m (>=300m), today
            lot_ok = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, supplier_name, throw_date, grey_purchase_id,
                    grey_meters, grey_rolls, grey_unit_cost, grey_cost,
                    dye_house_name, dye_unit_price, dye_fee, dye_finish_date,
                    finished_meters, finished_rolls, sold_meters, warehouse_id, status, created_at)
                   VALUES ('G-OK-001', '正常面料', '黑色', '正常供应商', ?, ?,
                           1000, 10, 2.0, 2000,
                           '正常染厂', 1.0, 900, ?,
                           900, 9, 0, ?, '在售', ?)""",
                (today, gp_id, today, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, lot_ok)
            # Pay dye house in full
            conn.execute(
                """INSERT INTO payments (bill_no, date, direction, partner_name, partner_category, account_name, amount, created_at)
                   VALUES ('FK-OK-002', ?, 'out', '正常染厂', 'processor', '对公账户', 900, ?)""",
                (today, now),
            )

            # Fresh in-production dye lot (0 days old < 14d)
            lot_wip = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, supplier_name, throw_date,
                    grey_meters, grey_rolls, grey_unit_cost, grey_cost,
                    dye_house_name, warehouse_id, status, created_at)
                   VALUES ('G-OK-002', '正常面料', '白色', '正常供应商', ?,
                           500, 5, 2.0, 1000,
                           '正常染厂', ?, '在制', ?)""",
                (today, wh_dye, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, lot_wip)

            # Delivered sales order paid in full
            conn.execute(
                """INSERT INTO sales_orders
                   (bill_no, date, customer_name, salesperson_name, unit, total_qty, total_meters, total_amount, total_cost, gross_profit, status, created_at)
                   VALUES ('XS-OK-001', ?, '正常客户', '小王', '米', 100, 100, 1500, 1000, 500, '已出库', ?)""",
                (today, now),
            )
            conn.execute(
                """INSERT INTO payments (bill_no, date, direction, partner_name, partner_category, account_name, amount, created_at)
                   VALUES ('SK-OK-001', ?, 'in', '正常客户', 'customer', '对公账户', 1500, ?)""",
                (today, now),
            )
            conn.commit()
        finally:
            conn.close()

        opener = self.login("admin", "123456")
        status, data = self.request_json("/api/alerts/summary", opener=opener)
        self.assertEqual(status, 200)
        self.assert_alerts_schema_and_invariants(data)
        self.assertFalse(data["has_alerts"], f"Expected 0 alerts on healthy data, got: {data}")
        self.assertEqual(data["total_count"], 0)

    def test_05_synthetic_anomalies_full_detection_and_top3_sorting(self):
        today = datetime.now().date()
        d_today = today.strftime("%Y-%m-%d")
        d_20 = (today - timedelta(days=20)).strftime("%Y-%m-%d")
        d_18 = (today - timedelta(days=18)).strftime("%Y-%m-%d")
        d_120 = (today - timedelta(days=120)).strftime("%Y-%m-%d")
        d_110 = (today - timedelta(days=110)).strftime("%Y-%m-%d")
        now = self.db_mod.now_str()

        conn = self.db_mod.get_conn()
        try:
            main_wh = self.db_mod.get_main_warehouse_id(conn)
            wh_dye = self.db_mod.ensure_processor_warehouse(conn, "测试染厂", "染厂")
            wh_fin = self.db_mod.ensure_processor_warehouse(conn, "测试后整", "后整")

            # --- A. Dye lot anomalies ---
            # 1) High loss (25%) without claim -> high_loss
            l_high = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, warehouse_id, status, claim_amount, created_at)
                   VALUES ('G-HIGH-LOSS', '超耗布', '黑色', ?, 1000, 750, '测试染厂', ?, 0, ?, '在售', 0, ?)""",
                (d_today, d_today, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_high)

            # 2) High loss (25%) WITH claim -> should NOT trigger high_loss
            l_claimed = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, warehouse_id, status, claim_amount, created_at)
                   VALUES ('G-CLAIMED', '已赔布', '灰色', ?, 1000, 750, '测试染厂', ?, 0, ?, '在售', 500, ?)""",
                (d_today, d_today, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_claimed)

            # 3) Marked issue -> marked_issue
            l_issue = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, warehouse_id, status, is_issue, issue_note, created_at)
                   VALUES ('G-ISSUE', '色差布', '藏青', ?, 1000, 900, '测试染厂', ?, 0, ?, '在售', 1, '色差严重', ?)""",
                (d_today, d_today, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_issue)

            # 4) Overdue in-production (20 days) -> overdue -> dye-lots
            l_over_dye = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, warehouse_id, status, created_at)
                   VALUES ('G-OVERDUE-DYE', '拖期染布', '卡其', ?, 1000, 0, '测试染厂', ?, '在制', ?)""",
                (d_20, wh_dye, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_over_dye)

            # 5) Overdue finishing (18 days) -> overdue -> finish-lots
            l_over_fin = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, warehouse_id, status, created_at)
                   VALUES ('G-OVERDUE-FIN', '拖期后整布', '米白', ?, 1000, 900, '测试染厂', ?, ?, '后整中', ?)""",
                (d_20, d_18, wh_fin, now),
            ).lastrowid
            conn.execute(
                """INSERT INTO finishing_steps
                   (dye_lot_id, step_no, finish_house_name, process_name, send_date, input_meters, status, created_at)
                   VALUES (?, 1, '测试后整', '贴膜', ?, 900, '后整中', ?)""",
                (l_over_fin, d_18, now),
            )
            self.db_mod.recalc_dye_lot(conn, l_over_fin)

            # 6) Combined high_loss + marked_issue -> deduplicated to 1 lot item with 2 reasons
            l_combo = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, warehouse_id, status, claim_amount, is_issue, issue_note, created_at)
                   VALUES ('G-COMBO', '复合异常布', '军绿', ?, 1000, 700, '测试染厂', ?, 0, ?, '在售', 0, 1, '缸差大', ?)""",
                (d_today, d_today, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_combo)

            # --- B. Reconciliation (>3 unpaid receivables & >3 unpaid payables) ---
            for idx, (cname, amt) in enumerate(
                [("客户A", 1000.0), ("客户B", 5000.0), ("客户C", 3000.0), ("客户D", 8000.0), ("客户E", 2000.0)],
                start=1,
            ):
                self.db_mod.ensure_partner(conn, cname, "customer", "公司", "小王")
                conn.execute(
                    """INSERT INTO sales_orders
                       (bill_no, date, customer_name, salesperson_name, unit, total_qty, total_meters, total_amount, total_cost, gross_profit, status, created_at)
                       VALUES (?, ?, ?, '小王', '米', 100, 100, ?, 500, 500, '已出库', ?)""",
                    (f"XS-REC-{idx}", d_today, cname, amt, now),
                )

            for idx, (sname, amt) in enumerate(
                [("供货甲", 4000.0), ("供货乙", 9000.0), ("供货丙", 1500.0), ("供货丁", 6000.0)],
                start=1,
            ):
                self.db_mod.ensure_partner(conn, sname, "supplier", "白坯")
                # Use meters=2000, used=0 so these healthy batches don't add low/stagnant noise
                conn.execute(
                    """INSERT INTO grey_purchases
                       (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, created_at)
                       VALUES (?, ?, '白坯', ?, ?, 20, 2000, '米', 2000, 0, ?, ?, ?, ?)""",
                    (f"CG-PAY-{idx}", d_today, sname, f"充足白坯{idx}", round(amt / 2000.0, 2), amt, main_wh, now),
                )

            # --- C. Inventory / shortage anomalies ---
            # 1) Negative grey stock (-200m)
            conn.execute(
                """INSERT INTO grey_purchases
                   (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, created_at)
                   VALUES ('CG-NEG-01', ?, '白坯', '供货甲', '负库存白坯', 10, 1000, '米', 1000, 1200, 0, 0, ?, ?)""",
                (d_today, main_wh, now),
            )

            # 2) Oversold / negative finished lot (-100m)
            conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, stock_meters, warehouse_id, status, created_at)
                   VALUES ('G-NEG-01', '超卖面料', '红色', ?, 550, 500, '测试染厂', ?, 600, -100, ?, '在售', ?)""",
                (d_today, d_today, main_wh, now),
            )

            # 3) Pending sales order shortage (needs 1500m, ready stock 0m -> shortage 1500m)
            po_id = conn.execute(
                """INSERT INTO sales_orders
                   (bill_no, date, customer_name, salesperson_name, unit, total_qty, total_meters, total_amount, status, created_at)
                   VALUES ('XS-SHORT-01', ?, '客户A', '小王', '米', 1500, 1500, 0, '待发货', ?)""",
                (d_today, now),
            ).lastrowid
            conn.execute(
                """INSERT INTO sales_items
                   (order_id, fabric_name, color, quantity, unit, meters, unit_price, amount)
                   VALUES (?, '紧缺面料', '亮蓝', 1500, '米', 1500, 0, 0)""",
                (po_id,),
            )

            # 4) Low grey stock (remaining 200m < 500m)
            conn.execute(
                """INSERT INTO grey_purchases
                   (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, created_at)
                   VALUES ('CG-LOW-01', ?, '白坯', '供货甲', '低库存白坯', 10, 1000, '米', 1000, 800, 0, 0, ?, ?)""",
                (d_today, main_wh, now),
            )

            # 5) Low finished stock (on-sale 120m < 300m)
            l_low_fin = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, warehouse_id, status, created_at)
                   VALUES ('G-LOW-FIN', '低库存成品', '浅灰', ?, 1000, 900, '测试染厂', ?, 780, ?, '在售', ?)""",
                (d_today, d_today, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_low_fin)

            # 6) Stagnant grey stock (aged 120d >= 90d, remaining 800m >= 500m)
            conn.execute(
                """INSERT INTO grey_purchases
                   (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, created_at)
                   VALUES ('CG-STAG-01', ?, '白坯', '供货甲', '积压白坯', 10, 1000, '米', 1000, 200, 0, 0, ?, ?)""",
                (d_120, main_wh, now),
            )

            # 7) Stagnant finished stock (aged 110d >= 90d, remaining 600m >= 300m)
            l_stag_fin = conn.execute(
                """INSERT INTO dye_lots
                   (lot_no, fabric_name, color, throw_date, grey_meters, finished_meters,
                    dye_house_name, dye_finish_date, sold_meters, warehouse_id, status, created_at)
                   VALUES ('G-STAG-FIN', '积压成品', '墨绿', ?, 1000, 900, '测试染厂', ?, 300, ?, '在售', ?)""",
                (d_110, d_110, main_wh, now),
            ).lastrowid
            self.db_mod.recalc_dye_lot(conn, l_stag_fin)

            conn.commit()
        finally:
            conn.close()

        opener = self.login("admin", "123456")
        before_hash = _snapshot_db_non_session(self.db_path)

        status, data = self.request_json("/api/alerts/summary", opener=opener)
        self.assertEqual(status, 200)
        self.assert_alerts_schema_and_invariants(data)
        self.assertTrue(data["has_alerts"])

        # Verify dye alerts
        dye_by_lot = {x["lot_no"]: x for x in data["dye_alerts"]["items"]}
        self.assertIn("G-HIGH-LOSS", dye_by_lot)
        self.assertEqual(dye_by_lot["G-HIGH-LOSS"]["alert_type"], "high_loss")
        self.assertEqual(dye_by_lot["G-HIGH-LOSS"]["target_filter"], {"lotStatus": "__overloss__"})

        self.assertNotIn("G-CLAIMED", dye_by_lot, "Claimed high-loss lot should not trigger dye alert")

        self.assertIn("G-ISSUE", dye_by_lot)
        self.assertEqual(dye_by_lot["G-ISSUE"]["alert_type"], "marked_issue")

        self.assertIn("G-OVERDUE-DYE", dye_by_lot)
        self.assertEqual(dye_by_lot["G-OVERDUE-DYE"]["alert_type"], "overdue")
        self.assertGreaterEqual(dye_by_lot["G-OVERDUE-DYE"]["overdue_days"], 20)
        self.assertEqual(dye_by_lot["G-OVERDUE-DYE"]["target_route"], "dye-lots")

        self.assertIn("G-OVERDUE-FIN", dye_by_lot)
        self.assertEqual(dye_by_lot["G-OVERDUE-FIN"]["alert_type"], "overdue")
        self.assertGreaterEqual(dye_by_lot["G-OVERDUE-FIN"]["overdue_days"], 18)
        self.assertEqual(dye_by_lot["G-OVERDUE-FIN"]["target_route"], "finish-lots")

        self.assertIn("G-COMBO", dye_by_lot)
        self.assertEqual(len(dye_by_lot["G-COMBO"]["reasons"]), 2)
        self.assertEqual(data["dye_alerts"]["count"], 5)

        # Verify reconciliation Top 3
        recon = data["reconciliation_alerts"]
        self.assertEqual(recon["receivable_count"], 5)
        self.assertAlmostEqual(recon["receivable_total"], 19000.0, places=2)
        self.assertEqual(
            [(x["partner_name"], x["unpaid_amount"]) for x in recon["top_receivables"]],
            [("客户D", 8000.0), ("客户B", 5000.0), ("客户C", 3000.0)],
        )
        self.assertEqual(recon["payable_count"], 4)
        self.assertAlmostEqual(recon["payable_total"], 20500.0, places=2)
        self.assertEqual(
            [(x["partner_name"], x["unpaid_amount"]) for x in recon["top_payables"]],
            [("供货乙", 9000.0), ("供货丁", 6000.0), ("供货甲", 4000.0)],
        )

        # Verify inventory / shortage alerts
        inv_by_ref = {x["ref_no"]: x for x in data["inventory_alerts"]["items"]}
        self.assertEqual(inv_by_ref["CG-NEG-01"]["alert_type"], "negative_stock")
        self.assertEqual(inv_by_ref["CG-NEG-01"]["target_route"], "grey-stock")
        self.assertEqual(inv_by_ref["G-NEG-01"]["alert_type"], "negative_stock")
        self.assertEqual(inv_by_ref["G-NEG-01"]["target_route"], "inv-overview")
        self.assertEqual(inv_by_ref["XS-SHORT-01"]["alert_type"], "pending_shortage")
        self.assertAlmostEqual(inv_by_ref["XS-SHORT-01"]["shortage_meters"], 1500.0, places=2)
        self.assertEqual(inv_by_ref["XS-SHORT-01"]["target_route"], "sales")
        self.assertEqual(inv_by_ref["XS-SHORT-01"]["target_filter"], {"salesStatus": "待发货"})
        self.assertEqual(inv_by_ref["CG-LOW-01"]["alert_type"], "low_stock")
        self.assertEqual(inv_by_ref["G-LOW-FIN"]["alert_type"], "low_stock")
        self.assertEqual(inv_by_ref["CG-STAG-01"]["alert_type"], "stagnant_stock")
        self.assertEqual(inv_by_ref["G-STAG-FIN"]["alert_type"], "stagnant_stock")

        inv = data["inventory_alerts"]
        self.assertEqual(inv["negative_stock_count"], 2)
        self.assertEqual(inv["pending_shortage_count"], 1)
        self.assertEqual(inv["low_stock_count"], 2)
        self.assertEqual(inv["stagnant_stock_count"], 2)
        self.assertEqual(inv["count"], 7)

        # Confirm strictly read-only
        self.assertEqual(before_hash, _snapshot_db_non_session(self.db_path))


class TestFrontendStaticContract(unittest.TestCase):
    def test_06_app_js_syntax_and_contract_references(self):
        app_js = FRONTEND_DIR / "static" / "app.js"
        self.assertTrue(app_js.is_file(), f"Missing {app_js}")

        # Node syntax check
        proc = subprocess.run(
            ["node", "--check", str(app_js)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"node --check failed:\n{proc.stderr}")

        content = app_js.read_text(encoding="utf-8")
        # When checking a tree containing the alerts card (frontend worktree or merged main),
        # validate all required API contract field references & routing/escaping hooks.
        if "/api/alerts/summary" in content:
            required_tokens = [
                "/api/alerts/summary",
                "dye_alerts",
                "reconciliation_alerts",
                "inventory_alerts",
                "top_receivables",
                "top_payables",
                "has_alerts",
                "total_count",
                "target_route",
                "goRoute(",
                "esc(",
            ]
            for tok in required_tokens:
                self.assertIn(tok, content, f"static/app.js missing expected contract token: {tok}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
