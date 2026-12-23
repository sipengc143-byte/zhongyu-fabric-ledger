#!/usr/bin/env python3
"""Automated end-to-end tests for grey fabric (白坯) direct sales & inventory synchronization."""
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


class TestGreyFabricSalesSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls._db_path = os.path.join(cls._tmpdir.name, "test_grey_sales.db")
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

    def _grey_remaining(self, client, gp_id: int) -> float:
        _, inv = self._req(client, "GET", "/api/grey-inventory")
        for it in inv["items"]:
            if it["id"] == gp_id:
                return float(it["remaining_meters"])
        return 0.0

    def test_grey_sale_create_ship_edit_void_delete_sync(self):
        boss = self._client("admin", "123456")

        # 1. Purchase 2000m grey fabric @ ¥8/m
        st, gp = self._req(
            boss,
            "POST",
            "/api/purchases",
            {
                "date": "2026-12-20",
                "category": "白坯",
                "supplier_name": "宏达织布厂",
                "fabric_name": "75D双经双纬",
                "rolls": 20,
                "quantity": 2000,
                "unit": "米",
                "unit_price": 8.0,
            },
        )
        self.assertEqual(st, 201)
        gp_id = gp["id"]
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 2000.0)

        # 2. Direct shipped grey fabric sale (500m @ ¥10/m) => remaining 1500m, cost 4000, profit 1000
        st, s1 = self._req(
            boss,
            "POST",
            "/api/sales",
            {
                "date": "2026-12-21",
                "customer_name": "测试白坯客户",
                "salesperson_name": "顺子",
                "unit": "米",
                "is_pending": False,
                "items": [
                    {
                        "grey_purchase_id": gp_id,
                        "fabric_name": "75D双经双纬",
                        "color": "白坯",
                        "rolls": 5,
                        "quantity": 500,
                        "unit_price": 10.0,
                    }
                ],
            },
        )
        self.assertEqual(st, 201)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 1500.0)
        _, inv_all = self._req(boss, "GET", "/api/inventory")
        self.assertAlmostEqual(inv_all["stage_totals"]["grey_meters"], 1500.0)

        # Verify order cost & profit
        _, sales_list = self._req(boss, "GET", "/api/sales")
        o1 = next(o for o in sales_list["orders"] if o["id"] == s1["id"])
        self.assertAlmostEqual(o1["total_cost"], 4000.0)
        self.assertAlmostEqual(o1["gross_profit"], 1000.0)
        self.assertEqual(o1["items"][0]["grey_purchase_id"], gp_id)

        # 3. Create pending grey order (600m), verify enrich_pending_shortage matches grey stock, then partial ship 400m
        st, s2 = self._req(
            boss,
            "POST",
            "/api/sales",
            {
                "date": "2026-12-22",
                "customer_name": "测试白坯客户",
                "salesperson_name": "顺子",
                "unit": "米",
                "is_pending": True,
                "items": [
                    {
                        "fabric_name": "75D双经双纬",
                        "color": "白坯",
                        "quantity": 600,
                        "unit_price": 10.5,
                    }
                ],
            },
        )
        self.assertEqual(st, 201)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 1500.0)  # pending does not deduct

        _, sales_list = self._req(boss, "GET", "/api/sales")
        o2 = next(o for o in sales_list["orders"] if o["id"] == s2["id"])
        self.assertAlmostEqual(o2["avail_ready_m"], 600.0)
        self.assertAlmostEqual(o2["shortage_m"], 0.0)

        st, ship_res = self._req(
            boss,
            "POST",
            f"/api/sales/{s2['id']}/ship",
            {
                "ship_date": "2026-12-22",
                "is_final": False,
                "items": [
                    {
                        "source_item_id": s2["item_ids"][0],
                        "grey_purchase_id": gp_id,
                        "fabric_name": "75D双经双纬",
                        "color": "白坯",
                        "rolls": 4,
                        "quantity": 400,
                        "unit_price": 10.5,
                    }
                ],
            },
        )
        self.assertEqual(st, 200)
        self.assertTrue(ship_res["partial"])
        self.assertAlmostEqual(ship_res["remaining_qty"], 200.0)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 1100.0)

        # 4. Edit order s1 from 500m -> 700m => remaining drops 1100 -> 900m
        st, _ = self._req(
            boss,
            "PUT",
            f"/api/sales/{s1['id']}",
            {
                "date": "2026-12-21",
                "customer_name": "测试白坯客户",
                "salesperson_name": "顺子",
                "unit": "米",
                "freight_fee": 0,
                "items": [
                    {
                        "grey_purchase_id": gp_id,
                        "fabric_name": "75D双经双纬",
                        "color": "白坯",
                        "rolls": 7,
                        "quantity": 700,
                        "unit_price": 10.0,
                    }
                ],
            },
        )
        self.assertEqual(st, 200)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 900.0)

        # 5. Oversell check: attempting to edit s1 to 1700m (exceeds 900+700=1600m) must fail atomically
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._req(
                boss,
                "PUT",
                f"/api/sales/{s1['id']}",
                {
                    "date": "2026-12-21",
                    "customer_name": "测试白坯客户",
                    "salesperson_name": "顺子",
                    "unit": "米",
                    "items": [
                        {
                            "grey_purchase_id": gp_id,
                            "fabric_name": "75D双经双纬",
                            "color": "白坯",
                            "quantity": 1700,
                            "unit_price": 10.0,
                        }
                    ],
                },
            )
        self.assertEqual(ctx.exception.code, 400)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 900.0)

        # 6. Void s1 (700m) => remaining restores 900 -> 1600m
        st, _ = self._req(boss, "POST", f"/api/sales/{s1['id']}/void", {})
        self.assertEqual(st, 200)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 1600.0)

        # 7. Delete shipped batch (400m) => remaining restores 1600 -> 2000m (zero drift!)
        st, _ = self._req(boss, "DELETE", f"/api/sales/{ship_res['shipped_order_id']}")
        self.assertEqual(st, 200)
        self.assertAlmostEqual(self._grey_remaining(boss, gp_id), 2000.0)


if __name__ == "__main__":
    unittest.main()
