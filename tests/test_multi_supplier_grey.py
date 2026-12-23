#!/usr/bin/env python3
"""Automated tests for multi-supplier grey purchase, supplier breakdown, and cross-batch merge throw."""
from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_DIR))


class TestMultiSupplierGreyFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_path = os.path.join(cls._tmpdir.name, "test_multi_grey.db")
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

    def test_batch_purchase_merge_throw_recalc_trace_and_delete(self):
        boss = self._client("admin", "123456")

        # 1. Batch purchase same fabric from 2 different suppliers
        st, batch = self._req(
            boss,
            "POST",
            "/api/purchases/batch",
            {
                "date": "2026-12-23",
                "category": "白坯",
                "fabric_name": "75D双经双纬",
                "unit": "米",
                "items": [
                    {"supplier_name": "宏达织布厂", "rolls": 6, "quantity": 600, "unit_price": 8.0, "notes": "尾布批"},
                    {"supplier_name": "永兴织布厂", "rolls": 30, "quantity": 3000, "unit_price": 8.5, "notes": "新进批"},
                ],
            },
        )
        self.assertEqual(st, 201)
        self.assertEqual(batch["count"], 2)
        gp1_id = batch["created"][0]["id"]
        gp2_id = batch["created"][1]["id"]

        # 2. Verify grey-inventory supplier breakdown
        _, inv = self._req(boss, "GET", "/api/grey-inventory")
        self.assertEqual(len(inv["by_fabric"]), 1)
        sups = {s["supplier_name"]: s for s in inv["by_fabric"][0]["suppliers"]}
        self.assertAlmostEqual(sups["宏达织布厂"]["remaining_meters"], 600.0)
        self.assertAlmostEqual(sups["永兴织布厂"]["remaining_meters"], 3000.0)

        # 3. Also buy another fabric to ensure cross-fabric merge throw is rejected
        _, gp_other = self._req(
            boss,
            "POST",
            "/api/purchases",
            {
                "date": "2026-12-23",
                "category": "白坯",
                "supplier_name": "宏达织布厂",
                "fabric_name": "100D弹力丝",
                "quantity": 1000,
                "unit": "米",
                "unit_price": 9.0,
            },
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req(
                boss,
                "POST",
                "/api/dye-lots/throw",
                {
                    "sources": [
                        {"grey_purchase_id": gp1_id, "meters": 600},
                        {"grey_purchase_id": gp_other["id"], "meters": 400},
                    ],
                    "dye_house_name": "华兴染厂",
                    "color": "大黑",
                },
            )
        self.assertEqual(ctx.exception.code, 400)

        # 4. Merge throw: sweep 600m from 宏达织布厂 + 2400m from 永兴织布厂 = 3000m into 1 cylinder!
        st, th = self._req(
            boss,
            "POST",
            "/api/dye-lots/throw",
            {
                "sources": [
                    {"grey_purchase_id": gp1_id, "meters": 600},
                    {"grey_purchase_id": gp2_id, "meters": 2400},
                ],
                "lot_no": "G-MERGE-01",
                "throw_date": "2026-12-23",
                "throw_rolls": 30,
                "dye_house_name": "华兴染厂",
                "color": "大黑",
                "dye_process": "分散染色",
                "dye_unit_price": 1.2,
            },
        )
        self.assertEqual(st, 201)
        self.assertEqual(th["source_count"], 2)
        lot_id = th["id"]

        # Verify grey stock: gp1 depleted (0m), gp2 remaining 600m
        _, inv2 = self._req(boss, "GET", "/api/grey-inventory")
        rem_map = {x["id"]: x["remaining_meters"] for x in inv2["items"]}
        self.assertNotIn(gp1_id, rem_map)
        self.assertAlmostEqual(rem_map[gp2_id], 600.0)

        # Verify weighted grey cost = 600*8 + 2400*8.5 = 25200, unit_cost = 8.4
        _, lots_res = self._req(boss, "GET", "/api/dye-lots")
        lot = next(l for l in lots_res["lots"] if l["id"] == lot_id)
        self.assertEqual(lot["supplier_name"], "宏达织布厂 + 永兴织布厂")
        self.assertAlmostEqual(lot["grey_meters"], 3000.0)
        self.assertAlmostEqual(lot["grey_cost"], 25200.0)
        self.assertAlmostEqual(lot["grey_unit_cost"], 8.4)

        # Verify lot trace shows BOTH grey purchase source cards
        _, tr = self._req(boss, "GET", "/api/dye-lots/trace?q=G-MERGE-01")
        p_cards = [ev for ev in tr["selected"]["timeline"] if ev["stage"] == "purchase"]
        self.assertEqual(len(p_cards), 2)
        self.assertIn("宏达织布厂", p_cards[0]["title"])
        self.assertIn("永兴织布厂", p_cards[1]["title"])

        # 5. Edit gp2 unit_price from 8.5 -> 9.0 => weighted grey_cost becomes 600*8 + 2400*9 = 26400 (uc 8.8)
        st, _ = self._req(boss, "PUT", f"/api/purchases/{gp2_id}", {"unit_price": 9.0})
        self.assertEqual(st, 200)
        _, lots_res2 = self._req(boss, "GET", "/api/dye-lots")
        lot2 = next(l for l in lots_res2["lots"] if l["id"] == lot_id)
        self.assertAlmostEqual(lot2["grey_cost"], 26400.0)
        self.assertAlmostEqual(lot2["grey_unit_cost"], 8.8)

        # 6. Delete merged lot => BOTH suppliers' grey stocks restore cleanly (600m and 3000m)
        st, _ = self._req(boss, "DELETE", f"/api/dye-lots/{lot_id}")
        self.assertEqual(st, 200)
        _, inv3 = self._req(boss, "GET", "/api/grey-inventory")
        rem_map3 = {x["id"]: x["remaining_meters"] for x in inv3["items"]}
        self.assertAlmostEqual(rem_map3[gp1_id], 600.0)
        self.assertAlmostEqual(rem_map3[gp2_id], 3000.0)


if __name__ == "__main__":
    unittest.main()
