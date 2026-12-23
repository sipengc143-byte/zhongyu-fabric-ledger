import hashlib
import os
import secrets
import sqlite3
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fabric_ledger.db")
YARD_TO_METER = 0.9144


def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def hash_password(password: str, salt: str = "zhongyu_local_salt_v1") -> str:
    return hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()


def now_str() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def to_meters(qty: float, unit: str) -> float:
    q = float(qty or 0)
    if unit == "码":
        return round(q * YARD_TO_METER, 2)
    return round(q, 2)


def init_db():
    conn = get_conn()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            display_name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT '业务员', -- 老板 | 业务员 | 仓管
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS salespersons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            commission_type TEXT NOT NULL DEFAULT '按毛利', -- 按毛利 | 按销售额
            commission_rate REAL NOT NULL DEFAULT 10.0,
            phone TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS partners (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            category TEXT NOT NULL, -- customer | supplier | processor
            sub_type TEXT NOT NULL DEFAULT '公司', -- 公司 | 白坯 | 色布 | 染厂 | 后整
            default_salesperson TEXT DEFAULT '',
            credit_days INTEGER NOT NULL DEFAULT 30,
            phone TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS fabrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            spec TEXT DEFAULT '',
            default_unit TEXT NOT NULL DEFAULT '米',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS process_prices (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            partner_name TEXT NOT NULL DEFAULT '',
            process_name TEXT NOT NULL,
            spec TEXT DEFAULT '',
            unit_price REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT '米',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            type TEXT NOT NULL DEFAULT '银行',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS warehouses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            type TEXT NOT NULL DEFAULT '主库', -- 主库 | 加工厂临时库 | 普通仓
            partner_name TEXT DEFAULT '',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        -- 采购入库单（白坯 / 直采色布 / 小样布费）
        CREATE TABLE IF NOT EXISTS grey_purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_no TEXT NOT NULL UNIQUE,
            date TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '白坯', -- 白坯 | 色布 | 小样布费
            supplier_name TEXT NOT NULL,
            fabric_name TEXT NOT NULL,
            rolls REAL NOT NULL DEFAULT 0,
            quantity REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT '米',
            meters REAL NOT NULL DEFAULT 0,
            used_meters REAL NOT NULL DEFAULT 0, -- 已投坯领用米数
            unit_price REAL NOT NULL DEFAULT 0,
            amount REAL NOT NULL DEFAULT 0,
            warehouse_id INTEGER NOT NULL,
            notes TEXT DEFAULT '',
            created_by TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (warehouse_id) REFERENCES warehouses(id)
        );

        -- 缸号成本卡（投坯 -> 染厂完工与损耗 -> 后整加工 -> 成品库存）
        CREATE TABLE IF NOT EXISTS dye_lots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lot_no TEXT NOT NULL UNIQUE,
            fabric_name TEXT NOT NULL,
            color TEXT DEFAULT '',
            supplier_name TEXT DEFAULT '',
            salesperson_name TEXT DEFAULT '',
            throw_date TEXT NOT NULL,
            grey_purchase_id INTEGER,
            grey_meters REAL NOT NULL DEFAULT 0,
            grey_rolls REAL NOT NULL DEFAULT 0,
            grey_unit_cost REAL NOT NULL DEFAULT 0,
            grey_cost REAL NOT NULL DEFAULT 0,

            dye_house_name TEXT DEFAULT '',
            dye_process TEXT DEFAULT '',
            dye_unit_price REAL NOT NULL DEFAULT 0,
            dye_extra_fee REAL NOT NULL DEFAULT 0,
            dye_fee REAL NOT NULL DEFAULT 0,
            dye_finish_date TEXT DEFAULT '',
            finished_meters REAL NOT NULL DEFAULT 0, -- 染厂实际出仓成品米数
            finished_rolls REAL NOT NULL DEFAULT 0,
            loss_meters REAL NOT NULL DEFAULT 0,
            loss_rate REAL NOT NULL DEFAULT 0, -- 百分比，如 18.5

            finish_house_name TEXT DEFAULT '',
            finish_process TEXT DEFAULT '',
            finish_unit TEXT NOT NULL DEFAULT '码',
            finish_qty REAL NOT NULL DEFAULT 0,
            finish_unit_price REAL NOT NULL DEFAULT 0,
            finish_fee REAL NOT NULL DEFAULT 0,
            finish_date TEXT DEFAULT '',

            freight_fee REAL NOT NULL DEFAULT 0,
            total_cost REAL NOT NULL DEFAULT 0,
            unit_cost REAL NOT NULL DEFAULT 0, -- 元/米

            sold_meters REAL NOT NULL DEFAULT 0,
            stock_meters REAL NOT NULL DEFAULT 0, -- 当前可用结存米数
            warehouse_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT '在制', -- 在制 | 在售 | 已清空
            is_issue INTEGER NOT NULL DEFAULT 0,
            issue_note TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (grey_purchase_id) REFERENCES grey_purchases(id) ON DELETE SET NULL,
            FOREIGN KEY (warehouse_id) REFERENCES warehouses(id)
        );

        -- 调拨 / 转仓记录
        CREATE TABLE IF NOT EXISTS finishing_steps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dye_lot_id INTEGER NOT NULL,
            step_no INTEGER NOT NULL DEFAULT 1,
            finish_house_name TEXT NOT NULL,
            process_name TEXT DEFAULT '',
            send_date TEXT NOT NULL,
            complete_date TEXT DEFAULT '',
            input_meters REAL NOT NULL DEFAULT 0,
            output_unit TEXT NOT NULL DEFAULT '码',
            output_qty REAL NOT NULL DEFAULT 0,
            output_meters REAL NOT NULL DEFAULT 0,
            loss_meters REAL NOT NULL DEFAULT 0,
            loss_rate REAL NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0,
            fee REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '后整中', -- 后整中 | 已完工
            claim_amount REAL NOT NULL DEFAULT 0,
            claim_note TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (dye_lot_id) REFERENCES dye_lots(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_fs_lot ON finishing_steps(dye_lot_id);
        CREATE INDEX IF NOT EXISTS idx_fs_house ON finishing_steps(finish_house_name);

        -- 缸号多批次/多供应商白坯领用明细（支持尾布扫尾与跨供应商拼缸）
        CREATE TABLE IF NOT EXISTS dye_lot_grey_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            dye_lot_id INTEGER NOT NULL,
            grey_purchase_id INTEGER NOT NULL,
            supplier_name TEXT DEFAULT '',
            bill_no TEXT DEFAULT '',
            meters REAL NOT NULL DEFAULT 0,
            unit_cost REAL NOT NULL DEFAULT 0,
            cost_amount REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (dye_lot_id) REFERENCES dye_lots(id) ON DELETE CASCADE,
            FOREIGN KEY (grey_purchase_id) REFERENCES grey_purchases(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_dlgs_lot ON dye_lot_grey_sources(dye_lot_id);
        CREATE INDEX IF NOT EXISTS idx_dlgs_gp ON dye_lot_grey_sources(grey_purchase_id);

        CREATE TABLE IF NOT EXISTS transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_no TEXT NOT NULL UNIQUE,
            date TEXT NOT NULL,
            from_warehouse_id INTEGER NOT NULL,
            to_warehouse_id INTEGER NOT NULL,
            item_type TEXT NOT NULL DEFAULT '白坯', -- 白坯 | 缸货
            ref_id INTEGER NOT NULL,
            ref_no TEXT NOT NULL,
            fabric_name TEXT NOT NULL,
            meters REAL NOT NULL DEFAULT 0,
            rolls REAL NOT NULL DEFAULT 0,
            transfer_type TEXT NOT NULL DEFAULT '投坯自动转仓', -- 投坯自动转仓 | 加工回主库 | 厂间转加工 | 手工调拨
            operator TEXT DEFAULT '',
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (from_warehouse_id) REFERENCES warehouses(id),
            FOREIGN KEY (to_warehouse_id) REFERENCES warehouses(id)
        );

        -- 销售单主表
        CREATE TABLE IF NOT EXISTS sales_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_no TEXT NOT NULL UNIQUE,
            date TEXT NOT NULL,
            customer_name TEXT NOT NULL,
            salesperson_name TEXT DEFAULT '',
            unit TEXT NOT NULL DEFAULT '米',
            total_rolls REAL NOT NULL DEFAULT 0,
            total_qty REAL NOT NULL DEFAULT 0,
            total_meters REAL NOT NULL DEFAULT 0,
            total_amount REAL NOT NULL DEFAULT 0,
            total_cost REAL NOT NULL DEFAULT 0,
            freight_fee REAL NOT NULL DEFAULT 0,
            gross_profit REAL NOT NULL DEFAULT 0,
            commission_amount REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT '已出库', -- 已出库 | 待发货 | 已红冲
            notes TEXT DEFAULT '',
            created_by TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        -- 销售单明细行
        CREATE TABLE IF NOT EXISTS sales_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            dye_lot_id INTEGER,
            grey_purchase_id INTEGER,
            lot_no TEXT DEFAULT '',
            warehouse_id INTEGER,
            fabric_name TEXT NOT NULL,
            process_desc TEXT DEFAULT '',
            color TEXT DEFAULT '',
            roll_details TEXT DEFAULT '', -- 细码，如 "132 126 132"
            rolls REAL NOT NULL DEFAULT 0,
            quantity REAL NOT NULL DEFAULT 0,
            unit TEXT NOT NULL DEFAULT '米',
            meters REAL NOT NULL DEFAULT 0,
            unit_price REAL NOT NULL DEFAULT 0,
            amount REAL NOT NULL DEFAULT 0,
            unit_cost REAL NOT NULL DEFAULT 0,
            cost_amount REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (order_id) REFERENCES sales_orders(id) ON DELETE CASCADE,
            FOREIGN KEY (dye_lot_id) REFERENCES dye_lots(id) ON DELETE SET NULL
        );

        -- 收款 / 付款记录
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_no TEXT NOT NULL UNIQUE,
            date TEXT NOT NULL,
            direction TEXT NOT NULL, -- in(客户收款) | out(付供应商/加工厂)
            partner_name TEXT NOT NULL,
            partner_category TEXT NOT NULL, -- customer | supplier | processor
            account_name TEXT NOT NULL DEFAULT '对公账户',
            amount REAL NOT NULL DEFAULT 0,
            notes TEXT DEFAULT '',
            created_by TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        -- 调账 / 期初结转 / 理赔扣款
        CREATE TABLE IF NOT EXISTS adjustments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            partner_name TEXT NOT NULL,
            partner_category TEXT NOT NULL, -- customer | supplier | processor
            reason TEXT NOT NULL DEFAULT '折让抹零',
            amount REAL NOT NULL DEFAULT 0, -- 正数增加未结，负数减少未结
            notes TEXT DEFAULT '',
            created_by TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_gp_supplier ON grey_purchases(supplier_name);
        CREATE INDEX IF NOT EXISTS idx_dl_status ON dye_lots(status);
        CREATE INDEX IF NOT EXISTS idx_dl_dye ON dye_lots(dye_house_name);
        CREATE INDEX IF NOT EXISTS idx_dl_finish ON dye_lots(finish_house_name);
        CREATE INDEX IF NOT EXISTS idx_so_customer ON sales_orders(customer_name);
        CREATE INDEX IF NOT EXISTS idx_so_salesperson ON sales_orders(salesperson_name);
        CREATE INDEX IF NOT EXISTS idx_pay_partner ON payments(partner_name, direction);
        CREATE INDEX IF NOT EXISTS idx_adj_partner ON adjustments(partner_name, partner_category);
        """
    )

    # Seed default built-in accounts only when users table is empty (never resurrect deleted demo accounts!)
    now = now_str()
    user_count = cur.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    if user_count == 0:
        if os.environ.get("PROD_INIT") == "1":
            default_users = [("admin", "123456", "老板", "老板")]
        else:
            default_users = [
                ("admin", "123456", "老板", "老板"),
                ("sales1", "123456", "小王(业务)", "业务员"),
                ("warehouse1", "123456", "老李(仓管)", "仓管"),
            ]
        for uname, pwd, dname, role in default_users:
            cur.execute(
                """
                INSERT OR IGNORE INTO users (username, password_hash, display_name, role, is_active, created_at)
                VALUES (?, ?, ?, ?, 1, ?)
                """,
                (uname, hash_password(pwd), dname, role, now),
            )

    cur.execute(
        "INSERT OR IGNORE INTO warehouses (name, type, partner_name, is_active, created_at) VALUES ('主库', '主库', '', 1, ?)",
        (now,),
    )
    for acc_name, acc_type in [("对公账户", "银行"), ("老板私人卡", "银行"), ("微信/支付宝", "微信/支付宝"), ("现金", "现金")]:
        cur.execute(
            "INSERT OR IGNORE INTO accounts (name, type, created_at) VALUES (?, ?, ?)",
            (acc_name, acc_type, now),
        )

    # Safe in-place migrations for existing databases (zero data loss)
    existing_cols = {r[1] for r in cur.execute("PRAGMA table_info(dye_lots)").fetchall()}
    for col_name, col_def in [
        ("finish_input_meters", "REAL NOT NULL DEFAULT 0"),
        ("finish_output_meters", "REAL NOT NULL DEFAULT 0"),
        ("finish_loss_meters", "REAL NOT NULL DEFAULT 0"),
        ("finish_loss_rate", "REAL NOT NULL DEFAULT 0"),
        ("claim_amount", "REAL NOT NULL DEFAULT 0"),
        ("claim_partner", "TEXT DEFAULT ''"),
        ("claim_note", "TEXT DEFAULT ''"),
        ("roll_details", "TEXT DEFAULT ''"),
    ]:
        if col_name not in existing_cols:
            cur.execute(f"ALTER TABLE dye_lots ADD COLUMN {col_name} {col_def}")

    fs_cols = {r[1] for r in cur.execute("PRAGMA table_info(finishing_steps)").fetchall()}
    if "roll_details" not in fs_cols:
        cur.execute("ALTER TABLE finishing_steps ADD COLUMN roll_details TEXT DEFAULT ''")

    si_cols = {r[1] for r in cur.execute("PRAGMA table_info(sales_items)").fetchall()}
    if "grey_purchase_id" not in si_cols:
        cur.execute("ALTER TABLE sales_items ADD COLUMN grey_purchase_id INTEGER")

    # Migrate legacy '加工厂临时库' into explicit '染厂仓' / '后整仓'
    cur.execute(
        """
        UPDATE warehouses
        SET type = CASE
            WHEN partner_name IN (SELECT name FROM partners WHERE sub_type = '后整') THEN '后整仓'
            ELSE '染厂仓'
        END
        WHERE type = '加工厂临时库'
        """
    )

    # Migrate any legacy single-step finishing data on dye_lots into finishing_steps
    legacy_fin = cur.execute(
        """
        SELECT dl.* FROM dye_lots dl
        WHERE dl.finish_house_name != ''
          AND NOT EXISTS (SELECT 1 FROM finishing_steps fs WHERE fs.dye_lot_id = dl.id)
        """
    ).fetchall()
    for l in legacy_fin:
        in_m = float(l["finish_input_meters"] or l["finished_meters"] or l["grey_meters"] or 0)
        out_m = float(l["finish_output_meters"] or (to_meters(l["finish_qty"], l["finish_unit"]) if l["finish_qty"] else 0))
        st = "已完工" if out_m > 0 else "后整中"
        lm = round(in_m - out_m, 2) if out_m > 0 else 0.0
        lr = round(lm / in_m * 100, 1) if (out_m > 0 and in_m > 0) else 0.0
        cur.execute(
            """
            INSERT INTO finishing_steps (
                dye_lot_id, step_no, finish_house_name, process_name, send_date, complete_date,
                input_meters, output_unit, output_qty, output_meters, loss_meters, loss_rate,
                unit_price, fee, status, created_at
            ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                l["id"], l["finish_house_name"], l["finish_process"] or "",
                l["finish_date"] or l["throw_date"], l["finish_date"] if st == "已完工" else "",
                in_m, l["finish_unit"] or "码", l["finish_qty"] or 0, out_m, lm, lr,
                l["finish_unit_price"] or 0, l["finish_fee"] or 0, st, l["created_at"] or now,
            ),
        )

    conn.commit()
    conn.close()


def gen_bill_no(conn, table: str, col: str, prefix: str, date_str: str) -> str:
    ymd = (date_str or today_str()).replace("-", "")[2:8]
    base = f"{prefix}{ymd}-"
    row = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM {table} WHERE {col} LIKE ?", (base + "%",)
    ).fetchone()
    seq = (row["cnt"] if row else 0) + 1
    while True:
        cand = f"{base}{seq:03d}"
        if not conn.execute(f"SELECT 1 FROM {table} WHERE {col} = ?", (cand,)).fetchone():
            return cand
        seq += 1


def get_main_warehouse_id(conn) -> int:
    row = conn.execute("SELECT id FROM warehouses WHERE name = '主库'").fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO warehouses (name, type, partner_name, is_active, created_at) VALUES ('主库', '主库', '', 1, ?)",
        (now_str(),),
    )
    return cur.lastrowid


def ensure_processor_warehouse(conn, processor_name: str, sub_type: str = "") -> int:
    clean = (processor_name or "").strip()
    if not clean:
        return get_main_warehouse_id(conn)
    if not sub_type:
        p = conn.execute("SELECT sub_type FROM partners WHERE name = ?", (clean,)).fetchone()
        sub_type = p["sub_type"] if p else "染厂"
    wtype = "后整仓" if sub_type == "后整" else "染厂仓"
    suffix = "后整仓" if wtype == "后整仓" else "染厂仓"
    wname = f"{clean}·{suffix}"
    # Reuse existing legacy warehouse if present
    row = conn.execute(
        "SELECT id FROM warehouses WHERE name = ? OR (partner_name = ? AND type = ?)",
        (wname, clean, wtype),
    ).fetchone()
    if row:
        return row["id"]
    legacy = conn.execute(
        "SELECT id FROM warehouses WHERE partner_name = ?", (clean,)
    ).fetchone()
    if legacy:
        conn.execute("UPDATE warehouses SET type = ? WHERE id = ?", (wtype, legacy["id"]))
        return legacy["id"]
    cur = conn.execute(
        "INSERT INTO warehouses (name, type, partner_name, is_active, created_at) VALUES (?, ?, ?, 1, ?)",
        (wname, wtype, clean, now_str()),
    )
    return cur.lastrowid


def ensure_partner(conn, name: str, category: str, sub_type: str = "", default_salesperson: str = ""):
    clean = (name or "").strip()
    if not clean:
        return
    st = sub_type or ("公司" if category == "customer" else "白坯" if category == "supplier" else "染厂")
    row = conn.execute("SELECT id FROM partners WHERE name = ?", (clean,)).fetchone()
    if not row:
        conn.execute(
            """
            INSERT INTO partners (name, category, sub_type, default_salesperson, credit_days, phone, notes, created_at)
            VALUES (?, ?, ?, ?, 30, '', '', ?)
            """,
            (clean, category, st, default_salesperson, now_str()),
        )
    if category == "processor":
        ensure_processor_warehouse(conn, clean, st)


def ensure_fabric(conn, name: str, default_unit: str = "米"):
    clean = (name or "").strip()
    if not clean:
        return
    conn.execute(
        "INSERT OR IGNORE INTO fabrics (name, spec, default_unit, created_at) VALUES (?, '', ?, ?)",
        (clean, default_unit or "米", now_str()),
    )


def recalc_dye_lot(conn, lot_id: int):
    row = conn.execute("SELECT * FROM dye_lots WHERE id = ?", (lot_id,)).fetchone()
    if not row:
        return
    grey_m = float(row["grey_meters"] or 0)
    fin_m = float(row["finished_meters"] or 0)
    sold_m = float(row["sold_meters"] or 0)
    grey_cost = float(row["grey_cost"] or 0)
    dye_fee = float(row["dye_fee"] or 0)
    dye_extra = float(row["dye_extra_fee"] or 0)
    freight_fee = float(row["freight_fee"] or 0)
    claim_amount = float(row["claim_amount"] or 0)

    steps = conn.execute(
        "SELECT * FROM finishing_steps WHERE dye_lot_id = ? ORDER BY step_no ASC, id ASC",
        (lot_id,),
    ).fetchall()

    if steps:
        finish_fee = round(sum(float(s["fee"] or 0) for s in steps), 2)
        latest = steps[-1]
        f_house_summary = " → ".join(s["finish_house_name"] for s in steps if s["finish_house_name"])
        f_proc_summary = " → ".join(
            f"{s['finish_house_name']}({s['process_name']})" if s["process_name"] else s["finish_house_name"]
            for s in steps
        )
        f_in_m = float(latest["input_meters"] or 0)
        f_out_m = float(latest["output_meters"] or 0)
        f_loss_m = float(latest["loss_meters"] or 0)
        f_loss_rate = float(latest["loss_rate"] or 0)
        f_qty = float(latest["output_qty"] or 0)
        f_unit = latest["output_unit"] or "码"
        f_price = float(latest["unit_price"] or 0)
        f_date = latest["complete_date"] or latest["send_date"] or ""
        f_roll_details = ""
        for s in reversed(steps):
            rd = (s["roll_details"] if "roll_details" in s.keys() else "") or ""
            if rd.strip():
                f_roll_details = rd.strip()
                break
    else:
        finish_fee = 0.0
        f_house_summary = ""
        f_proc_summary = ""
        f_in_m = 0.0
        f_out_m = 0.0
        f_loss_m = 0.0
        f_loss_rate = 0.0
        f_qty = 0.0
        f_unit = "码"
        f_price = 0.0
        f_date = ""
        f_roll_details = (row["roll_details"] if "roll_details" in row.keys() else "") or ""

    total_cost = round(grey_cost + dye_fee + dye_extra + finish_fee + freight_fee - claim_amount, 2)

    # Dye stage loss
    if fin_m > 0:
        loss_m = round(grey_m - fin_m, 2)
        loss_rate = round((loss_m / grey_m * 100), 1) if grey_m > 0 else 0.0
    else:
        loss_m = 0.0
        loss_rate = 0.0

    # Effective inventory meters & status
    if steps and steps[-1]["status"] == "后整中":
        eff_m = f_in_m
        stock_m = round(max(0.0, eff_m - sold_m), 2)
        status = "后整中"
    elif steps and f_out_m > 0:
        eff_m = f_out_m
        stock_m = round(max(0.0, eff_m - sold_m), 2)
        status = "已清空" if stock_m <= 0.01 else "在售"
    elif fin_m > 0:
        eff_m = fin_m
        stock_m = round(max(0.0, eff_m - sold_m), 2)
        status = "已清空" if stock_m <= 0.01 else "在售"
    else:
        eff_m = grey_m
        stock_m = round(max(0.0, eff_m - sold_m), 2)
        status = "在制"

    unit_cost = round(total_cost / eff_m, 4) if eff_m > 0 else 0.0

    conn.execute(
        """
        UPDATE dye_lots SET
            loss_meters = ?, loss_rate = ?,
            finish_house_name = ?, finish_process = ?, finish_unit = ?,
            finish_qty = ?, finish_unit_price = ?, finish_fee = ?, finish_date = ?,
            finish_input_meters = ?, finish_output_meters = ?,
            finish_loss_meters = ?, finish_loss_rate = ?,
            total_cost = ?, unit_cost = ?,
            stock_meters = ?, status = ?, roll_details = ?
        WHERE id = ?
        """,
        (
            loss_m, loss_rate,
            f_house_summary, f_proc_summary, f_unit,
            f_qty, f_price, finish_fee, f_date,
            f_in_m, f_out_m, f_loss_m, f_loss_rate,
            total_cost, unit_cost, stock_m, status, f_roll_details, lot_id,
        ),
    )


def create_session(conn, user_id: int) -> str:
    token = secrets.token_hex(24)
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
        (token, user_id, now_str()),
    )
    return token
