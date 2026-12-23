#!/usr/bin/env python3
"""Automated tests for GET /api/dye-lots/trace (lot search & full process timeline)."""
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


class TestLotTraceAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_path = os.path.join(cls._tmpdir.name, "test_trace.db")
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
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_full_lot_trace_and_role_filtering(self):
        boss = self._client("admin", "123456")

        # 1. Purchase grey fabric
        st, gp = self._req(
            boss,
            "POST",
            "/api/purchases",
            {
                "date": "2026-12-01",
                "category": "白坯",
                "supplier_name": "宏达织布厂",
                "fabric_name": "26225尼龙四面弹",
                "rolls": 20,
                "quantity": 2000,
                "unit": "米",
                "unit_price": 8.0,
                "notes": "测试批次白坯",
            },
        )
        self.assertEqual(st, 201)

        # 2. Throw to dye house
        st, dl = self._req(
            boss,
            "POST",
            "/api/dye-lots/throw",
            {
                "grey_purchase_id": gp["id"],
                "lot_no": "4032",
                "color": "绿黑",
                "dye_house_name": "华兴染厂",
                "dye_process": "分散染色",
                "throw_date": "2026-12-02",
                "throw_meters": 1600,
                "throw_rolls": 12,
                "dye_unit_price": 1.8,
            },
        )
        self.assertEqual(st, 201)
        lot_id = dl["id"]

        # 3. Finish dyeing
        st, _ = self._req(
            boss,
            "POST",
            f"/api/dye-lots/{lot_id}/finish-dye",
            {
                "finished_meters": 1580,
                "finished_rolls": 12,
                "dye_unit_price": 1.8,
                "dye_extra_fee": 100,
                "dye_finish_date": "2026-12-03",
            },
        )
        self.assertEqual(st, 200)

        # 4. Send to finishing and complete with roll_details
        st, send_res = self._req(
            boss,
            "POST",
            f"/api/dye-lots/{lot_id}/send-finish",
            {
                "finish_house_name": "飞龙达贴膜",
                "finish_process": "防水白膜",
                "send_qty": 1580,
                "finish_unit": "米",
                "send_date": "2026-12-03",
            },
        )
        self.assertEqual(st, 200)
        st, _ = self._req(
            boss,
            "POST",
            f"/api/dye-lots/{lot_id}/complete-finish",
            {
                "output_qty": 1559,
                "finish_unit": "米",
                "finish_unit_price": 1.2,
                "finish_date": "2026-12-04",
                "roll_details": "131 133 128 122 131 135 134 136 133 129 126 121",
            },
        )
        self.assertEqual(st, 200)

        # 5. Create shipped sale order consuming this lot
        st, _ = self._req(
            boss,
            "POST",
            "/api/sales",
            {
                "date": "2026-12-05",
                "customer_name": "联合众兴",
                "salesperson_name": "顺子",
                "unit": "米",
                "is_pending": False,
                "items": [
                    {
                        "dye_lot_id": lot_id,
                        "fabric_name": "26225尼龙四面弹",
                        "color": "绿黑",
                        "roll_details": "131 133 128 122 131 135 134 136 133 129 126 121",
                        "rolls": 12,
                        "quantity": 1559,
                        "unit_price": 16.5,
                    }
                ],
            },
        )
        self.assertEqual(st, 201)

        # 6. Search by partial lot number "403" as boss
        st, res = self._req(boss, "GET", "/api/dye-lots/trace?q=403")
        self.assertEqual(st, 200)
        self.assertEqual(len(res["matches"]), 1)
        self.assertEqual(res["matches"][0]["lot_no"], "4032")

        sel = res["selected"]
        self.assertIsNotNone(sel)
        stages = [ev["stage"] for ev in sel["timeline"]]
        for expected in ("purchase", "throw", "dye_done", "finish", "transfer", "sale", "current"):
            self.assertIn(expected, stages)

        # Verify finishing step includes roll_details and sale step includes amount for boss
        fin_ev = next(ev for ev in sel["timeline"] if ev["stage"] == "finish")
        self.assertIn("131", fin_ev["roll_details"])
        sale_ev = next(ev for ev in sel["timeline"] if ev["stage"] == "sale")
        sale_labels = [m["label"] for m in sale_ev["metrics"]]
        self.assertIn("单价", sale_labels)
        self.assertIn("金额", sale_labels)

        # 7. Warehouse role should see the sale shipment quantity/customer, but NOT selling price/amount
        wh = self._client("warehouse1", "123456")
        st, wh_res = self._req(wh, "GET", "/api/dye-lots/trace?q=4032")
        self.assertEqual(st, 200)
        wh_sale_ev = next(ev for ev in wh_res["selected"]["timeline"] if ev["stage"] == "sale")
        wh_labels = [m["label"] for m in wh_sale_ev["metrics"]]
        self.assertNotIn("单价", wh_labels)
        self.assertNotIn("金额", wh_labels)
        self.assertIn("发货数量", wh_labels)

        # 8. Non-existent lot query returns clean empty state
        st, empty_res = self._req(boss, "GET", "/api/dye-lots/trace?q=" + urllib.parse.quote("NOTEXIST999"))
        self.assertEqual(st, 200)
        self.assertEqual(empty_res["matches"], [])
        self.assertIsNone(empty_res["selected"])


if __name__ == "__main__":
    unittest.main()
