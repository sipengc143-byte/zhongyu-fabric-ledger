#!/usr/bin/env python3
"""Automated tests for dye house & finishing factory anti-retention stock ledgers and CSV exports."""
from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))


class TestFactoryStockLedger(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_path = os.path.join(cls._tmpdir.name, "test_factory_ledger.db")
        import db
        import server

        cls._orig_db_path = db.DB_PATH
        cls._orig_server_db_path = server.DB_PATH
        db.DB_PATH = cls._db_path
        server.DB_PATH = cls._db_path
        db.init_db()

        cls._httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.LedgerHandler)
        cls._port = cls._httpd.server_address[1]
        cls._thread = threading.Thread(target=cls._httpd.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls):
        cls._httpd.shutdown()
        cls._httpd.server_close()
        import db
        import server

        db.DB_PATH = cls._orig_db_path
        server.DB_PATH = cls._orig_server_db_path
        cls._tmpdir.cleanup()

    def _client(self, username: str = "admin", password: str = "123456"):
        cj = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}/api/login",
            data=json.dumps({"username": username, "password": password}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with opener.open(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        return opener

    def _req(self, opener, method: str, path: str, payload=None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}{path}", data=data, headers=headers, method=method
        )
        with opener.open(req, timeout=5) as resp:
            raw = resp.read()
            ctype = resp.headers.get("Content-Type", "")
            if "application/json" in ctype:
                return resp.status, json.loads(raw.decode("utf-8"))
            return resp.status, raw.decode("utf-8-sig")

    def test_dye_and_finish_stock_ledger_and_csv(self):
        boss = self._client("admin", "123456")

        # 1. Purchase 5000m grey fabric
        _, gp = self._req(
            boss,
            "POST",
            "/api/purchases",
            {
                "date": "2026-12-10",
                "category": "白坯",
                "supplier_name": "宏达织布厂",
                "fabric_name": "75D双经双纬",
                "rolls": 50,
                "quantity": 5000,
                "unit": "米",
                "unit_price": 8.0,
            },
        )

        # 2. Throw 3000m into 华兴染厂 (Lot A: finish 2900m, leave 900m at dye house, send 2000m to 飞龙达贴膜)
        _, lot_a = self._req(
            boss,
            "POST",
            "/api/dye-lots/throw",
            {
                "grey_purchase_id": gp["id"],
                "lot_no": "DYE-001",
                "throw_date": "2026-12-11",
                "throw_meters": 3000,
                "dye_house_name": "华兴染厂",
                "color": "大黑",
            },
        )
        self._req(
            boss,
            "POST",
            f"/api/dye-lots/{lot_a['id']}/finish-dye",
            {
                "finished_meters": 2900,
                "dye_unit_price": 1.5,
                "dye_finish_date": "2026-12-12",
            },
        )
        # Send 2000m to finishing (splits child lot DYE-001-1 into 飞龙达贴膜·后整仓, leaving 900m in 华兴染厂·染厂仓)
        _, fin_send = self._req(
            boss,
            "POST",
            f"/api/dye-lots/{lot_a['id']}/send-finish",
            {
                "finish_house_name": "飞龙达贴膜",
                "finish_process": "防水白膜",
                "send_qty": 2000,
                "finish_unit": "米",
                "send_date": "2026-12-13",
            },
        )
        _, all_lots = self._req(boss, "GET", "/api/dye-lots")
        fin_lot = next(l for l in all_lots["lots"] if l["lot_no"] == fin_send["lot_no"])
        fin_lot_id = fin_lot["id"]
        # Complete finishing with 1950m output, staying in 飞龙达贴膜·后整仓
        self._req(
            boss,
            "POST",
            f"/api/dye-lots/{fin_lot_id}/complete-finish",
            {
                "output_qty": 1950,
                "finish_unit": "米",
                "finish_unit_price": 1.2,
                "finish_date": "2026-12-14",
                "roll_details": "130 130 130",
            },
        )

        # 3. Also throw 1000m into 华兴染厂 (Lot B: still in dyeing / 在制)
        self._req(
            boss,
            "POST",
            "/api/dye-lots/throw",
            {
                "grey_purchase_id": gp["id"],
                "lot_no": "DYE-002",
                "throw_date": "2026-12-15",
                "throw_meters": 1000,
                "dye_house_name": "华兴染厂",
                "color": "藏青",
            },
        )

        # Verify Dye House Ledger (华兴染厂): 900m (finished remainder) + 1000m (in dyeing) = 1900m remaining at dye house!
        st, dye_rep = self._req(
            boss,
            "GET",
            "/api/reports/factory-ledger?type=dye&factory=" + urllib.parse.quote("华兴染厂"),
        )
        self.assertEqual(st, 200)
        self.assertAlmostEqual(dye_rep["summary"]["total_remaining_meters"], 1900.0)
        self.assertEqual(dye_rep["summary"]["remaining_count"], 2)

        # Verify only_remaining=1 excludes the 2000m branch that already moved to 飞龙达贴膜
        st, dye_rem = self._req(
            boss,
            "GET",
            "/api/reports/factory-ledger?type=dye&only_remaining=1&factory=" + urllib.parse.quote("华兴染厂"),
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(dye_rem["rows"]), 2)
        self.assertAlmostEqual(dye_rem["summary"]["total_remaining_meters"], 1900.0)

        # Verify Dye CSV contains exact Excel columns requested by user
        st, dye_csv = self._req(boss, "GET", "/api/export/factory-ledger-csv?type=dye")
        self.assertEqual(st, 200)
        for col in ("白坯入染厂库日期", "白坯入染厂库数量(米)", "白坯投坯日期", "投坯数量(米)", "余染厂库存的白坯/布数量(米)"):
            self.assertIn(col, dye_csv)

        # Verify Finishing Factory Ledger (飞龙达贴膜): input 2000m, output 1950m, loss 50m (2.5%), remaining 1950m!
        st, fin_rep = self._req(
            boss,
            "GET",
            "/api/reports/factory-ledger?type=finish&factory=" + urllib.parse.quote("飞龙达贴膜"),
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(fin_rep["rows"]), 1)
        self.assertAlmostEqual(fin_rep["summary"]["total_input_meters"], 2000.0)
        self.assertAlmostEqual(fin_rep["summary"]["total_output_meters"], 1950.0)
        self.assertAlmostEqual(fin_rep["summary"]["total_remaining_meters"], 1950.0)
        self.assertIn("130", fin_rep["rows"][0]["roll_details"])

        # Verify Finishing CSV export
        st, fin_csv = self._req(boss, "GET", "/api/export/factory-ledger-csv?type=finish")
        self.assertEqual(st, 200)
        self.assertIn("余后整厂库存数量(米)", fin_csv)
        self.assertIn("飞龙达贴膜", fin_csv)


if __name__ == "__main__":
    unittest.main()
