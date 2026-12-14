"""
灌入贴近真实布料业务的演示数据：
- 3 位业务员（不同提成规则）
- 多家供应商、染厂、后整厂、客户（自动生成各加工厂临时库）
- 白坯采购入库（含剩余未投白坯）
- 投坯成缸 + 转仓记录 + 染厂完工与损耗核算 + 后整加工
- 销售出库（含细码、毛利、业务员提成）+ 部分收付款核销 + 调账
"""
from db import (
    ensure_fabric,
    ensure_partner,
    ensure_processor_warehouse,
    gen_bill_no,
    get_conn,
    get_main_warehouse_id,
    init_db,
    now_str,
    recalc_dye_lot,
)


def seed():
    init_db()
    conn = get_conn()
    if conn.execute("SELECT COUNT(*) FROM grey_purchases").fetchone()[0] > 0:
        print("数据库已有业务数据，跳过演示数据灌入。")
        conn.close()
        return

    now = now_str()
    main_wh = get_main_warehouse_id(conn)

    # 1. 业务员
    for name, ctype, rate, phone in [
        ("小王", "按毛利", 12.0, "13800138001"),
        ("老陈", "按毛利", 10.0, "13800138002"),
        ("阿林", "按销售额", 2.0, "13800138003"),
    ]:
        conn.execute(
            "INSERT OR IGNORE INTO salespersons (name, commission_type, commission_rate, phone, created_at) VALUES (?,?,?,?,?)",
            (name, ctype, rate, phone, now),
        )

    # 2. 往来单位
    for name, sp in [
        ("超越者", "小王"),
        ("联合众兴", "老陈"),
        ("杰克传洋", "小王"),
        ("优铭新服饰", "阿林"),
        ("乘风达", "老陈"),
        ("合伙人", "小王"),
    ]:
        ensure_partner(conn, name, "customer", "公司", sp)

    for name, sub in [("恒耀", "白坯"), ("中服", "白坯"), ("东方英伦", "白坯"), ("东距", "色布")]:
        ensure_partner(conn, name, "supplier", sub)

    for name, sub in [
        ("和诚福", "染厂"),
        ("婼得", "染厂"),
        ("明达染厂", "染厂"),
        ("信昌贴膜", "后整"),
        ("新益贴膜", "后整"),
        ("凯德科技", "后整"),
    ]:
        ensure_partner(conn, name, "processor", sub)

    # 3. 品名 & 工艺单价
    for fn in ["75双经双纬", "横条牛津", "酷丝绵1/2斜", "30D春亚纺0.15双线", "5061登山布"]:
        ensure_fabric(conn, fn, "米")

    for p, proc, spec, price, u in [
        ("和诚福", "染色", "防水静电", 1.05, "米"),
        ("婼得", "染色", "常规染色", 1.15, "米"),
        ("信昌贴膜", "贴膜", "1.5透明", 0.90, "码"),
        ("新益贴膜", "贴膜", "0.8透明", 0.65, "码"),
        ("信昌贴膜", "三合一", "30D双A可特", 4.10, "码"),
    ]:
        conn.execute(
            "INSERT INTO process_prices (partner_name, process_name, spec, unit_price, unit, created_at) VALUES (?,?,?,?,?,?)",
            (p, proc, spec, price, u, now),
        )

    # 4. 采购白坯入主库
    # 批1: 恒耀 75双经双纬 30000米 -> 已投 22000米，主库还剩 8000米 白坯可继续投坯
    c1 = conn.execute(
        """INSERT INTO grey_purchases (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, notes, created_by, created_at)
           VALUES ('CG2606-001','2026-06-05','白坯','恒耀','75双经双纬',150,30000,'米',30000,22000,2.10,63000,?,'余8000米白坯在主库待投','老板',?)""",
        (main_wh, now),
    ).lastrowid

    # 批2: 中服 横条牛津 20000米 -> 已投 14000米，主库还剩 6000米 白坯
    c2 = conn.execute(
        """INSERT INTO grey_purchases (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, notes, created_by, created_at)
           VALUES ('CG2606-002','2026-06-10','白坯','中服','横条牛津',96,20000,'米',20000,14000,2.95,59000,?,'余6000米白坯待投','老板',?)""",
        (main_wh, now),
    ).lastrowid

    # 批3: 东距 5061登山布 色布直采 5000米
    c3 = conn.execute(
        """INSERT INTO grey_purchases (bill_no, date, category, supplier_name, fabric_name, rolls, quantity, unit, meters, used_meters, unit_price, amount, warehouse_id, notes, created_by, created_at)
           VALUES ('CG2607-001','2026-07-04','色布','东距','5061登山布',40,5000,'米',5000,5000,8.80,44000,?,'色布直采现货','老板',?)""",
        (main_wh, now),
    ).lastrowid

    wh_hcf = ensure_processor_warehouse(conn, "和诚福")
    wh_rd = ensure_processor_warehouse(conn, "婼得")
    wh_xc = ensure_processor_warehouse(conn, "信昌贴膜")

    # 5. 缸号成本卡（体现 投坯 -> 转仓 -> 损耗 -> 后整 -> 结存）
    # 缸1: 已染完(损耗18.0%) + 信昌贴膜 + 已回主库 + 已部分销售
    l1 = conn.execute(
        """INSERT INTO dye_lots (
            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
            dye_house_name, dye_process, dye_unit_price, dye_extra_fee, dye_fee, dye_finish_date,
            finished_meters, finished_rolls, finish_house_name, finish_process, finish_unit,
            finish_qty, finish_unit_price, finish_fee, finish_date, freight_fee,
            sold_meters, warehouse_id, status, notes, created_at
        ) VALUES (
            'G2606-001','75双经双纬','黑色','恒耀','小王','2026-06-08',
            ?,12000,60,2.10,25200,
            '和诚福','防水静电',1.05,0,10332,'2026-06-16',
            9840,58,'信昌贴膜','贴膜1.5透明','码',
            10761,0.90,9684.9,'2026-06-20',240,
            6200,?,'在售','投12000米出9840米(损耗18%)',?
        )""",
        (c1, main_wh, now),
    ).lastrowid
    recalc_dye_lot(conn, l1)

    # 缸2: 仍在和诚福染厂【在制】中（压在和诚福临时库，方便体验“染厂完工”与损耗计算）
    l2 = conn.execute(
        """INSERT INTO dye_lots (
            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
            dye_house_name, dye_process, dye_unit_price, dye_extra_fee, dye_fee,
            warehouse_id, status, notes, created_at
        ) VALUES (
            'G2606-002','75双经双纬','卡其','恒耀','小王','2026-06-22',
            ?,10000,50,2.10,21000,
            '和诚福','防水静电',1.05,500,0,
            ?,'在制','正在染厂染色，出仓后点「染厂完工」录入实际米数算损耗',?
        )""",
        (c1, wh_hcf, now),
    ).lastrowid
    recalc_dye_lot(conn, l2)

    # 缸3: 中服 横条牛津 -> 婼得染厂(损耗16.5%) -> 新益贴膜 -> 目前押在信昌/主库
    l3 = conn.execute(
        """INSERT INTO dye_lots (
            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
            dye_house_name, dye_process, dye_unit_price, dye_extra_fee, dye_fee, dye_finish_date,
            finished_meters, finished_rolls, finish_house_name, finish_process, finish_unit,
            finish_qty, finish_unit_price, finish_fee, finish_date, freight_fee,
            sold_meters, warehouse_id, status, notes, created_at
        ) VALUES (
            'G2606-003','横条牛津','藏青','中服','老陈','2026-06-12',
            ?,14000,68,2.95,41300,
            '婼得','常规染色',1.15,0,13443.5,'2026-06-22',
            11690,66,'新益贴膜','0.8透明膜','码',
            12784,0.65,8309.6,'2026-06-26',232,
            8500,?,'在售','余3190米在信昌贴膜临时库',?
        )""",
        (c2, wh_xc, now),
    ).lastrowid
    recalc_dye_lot(conn, l3)

    # 缸4: 色布直采 5061登山布
    l4 = conn.execute(
        """INSERT INTO dye_lots (
            lot_no, fabric_name, color, supplier_name, salesperson_name, throw_date,
            grey_purchase_id, grey_meters, grey_rolls, grey_unit_cost, grey_cost,
            dye_finish_date, finished_meters, finished_rolls,
            sold_meters, warehouse_id, status, notes, created_at
        ) VALUES (
            'SB2607-001','5061登山布','军绿','东距','阿林','2026-07-04',
            ?,5000,40,8.80,44000,
            '2026-07-04',5000,40,
            3200,?,'在售','色布直采现货',?
        )""",
        (c3, main_wh, now),
    ).lastrowid
    recalc_dye_lot(conn, l4)

    # 6. 转仓记录
    transfers_seed = [
        ("DB2606-001", "2026-06-08", main_wh, wh_hcf, "白坯", l1, "G2606-001", "75双经双纬", 12000, 60, "投坯自动转仓", "老李(仓管)", "从 CG2606-001 投坯至和诚福"),
        ("DB2606-002", "2026-06-16", wh_hcf, main_wh, "缸货", l1, "G2606-001", "75双经双纬", 9840, 58, "加工回主库", "老李(仓管)", "染厂出仓，损耗 2160米 (18%)"),
        ("DB2606-003", "2026-06-22", main_wh, wh_hcf, "白坯", l2, "G2606-002", "75双经双纬", 10000, 50, "投坯自动转仓", "老李(仓管)", "从 CG2606-001 投坯至和诚福"),
        ("DB2606-004", "2026-06-12", main_wh, wh_rd, "白坯", l3, "G2606-003", "横条牛津", 14000, 68, "投坯自动转仓", "老李(仓管)", "从 CG2606-002 投坯至婼得"),
        ("DB2606-005", "2026-06-26", wh_rd, wh_xc, "缸货", l3, "G2606-003", "横条牛津", 11690, 66, "厂间转加工", "老李(仓管)", "染厂出仓转后整厂"),
    ]
    for row in transfers_seed:
        conn.execute(
            """INSERT INTO transfers (bill_no, date, from_warehouse_id, to_warehouse_id, item_type, ref_id, ref_no, fabric_name, meters, rolls, transfer_type, operator, notes, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (*row, now),
        )

    # 7. 销售单（含提成）
    # 销售单1: 超越者 - 75双经双纬 6200米 @ 5.50 (业务员: 小王 按毛利12%)
    l1_uc = conn.execute("SELECT unit_cost FROM dye_lots WHERE id=?", (l1,)).fetchone()[0]
    s1_amt = round(6200 * 5.50, 2)
    s1_cost = round(6200 * l1_uc, 2)
    s1_gp = round(s1_amt - s1_cost - 180, 2)
    s1_comm = round(s1_gp * 0.12, 2)
    o1 = conn.execute(
        """INSERT INTO sales_orders (bill_no, date, customer_name, salesperson_name, unit, total_rolls, total_qty, total_meters, total_amount, total_cost, freight_fee, gross_profit, commission_amount, status, notes, created_by, created_at)
           VALUES ('XS2606-001','2026-06-24','超越者','小王','米',36,6200,6200,?,?,180,?,?,'已出库','广达货运','老板',?)""",
        (s1_amt, s1_cost, s1_gp, s1_comm, now),
    ).lastrowid
    conn.execute(
        """INSERT INTO sales_items (order_id, dye_lot_id, lot_no, warehouse_id, fabric_name, color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount)
           VALUES (?,?,'G2606-001',?,'75双经双纬','黑色','',36,6200,'米',6200,5.50,?,?,?)""",
        (o1, l1, main_wh, s1_amt, l1_uc, s1_cost),
    )

    # 销售单2: 联合众兴 - 横条牛津 8500米 @ 6.50 (业务员: 老陈 按毛利10%)
    l3_uc = conn.execute("SELECT unit_cost FROM dye_lots WHERE id=?", (l3,)).fetchone()[0]
    s2_amt = round(8500 * 6.50, 2)
    s2_cost = round(8500 * l3_uc, 2)
    s2_gp = round(s2_amt - s2_cost - 220, 2)
    s2_comm = round(s2_gp * 0.10, 2)
    o2 = conn.execute(
        """INSERT INTO sales_orders (bill_no, date, customer_name, salesperson_name, unit, total_rolls, total_qty, total_meters, total_amount, total_cost, freight_fee, gross_profit, commission_amount, status, notes, created_by, created_at)
           VALUES ('XS2606-002','2026-06-28','联合众兴','老陈','米',48,8500,8500,?,?,220,?,?,'已出库','物流直发','老板',?)""",
        (s2_amt, s2_cost, s2_gp, s2_comm, now),
    ).lastrowid
    conn.execute(
        """INSERT INTO sales_items (order_id, dye_lot_id, lot_no, warehouse_id, fabric_name, color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount)
           VALUES (?,?,'G2606-003',?,'横条牛津','藏青','',48,8500,'米',8500,6.50,?,?,?)""",
        (o2, l3, wh_xc, s2_amt, l3_uc, s2_cost),
    )

    # 销售单3: 乘风达 - 5061登山布 3200米 @ 10.60 (业务员: 阿林 按销售额2%)
    s3_amt = round(3200 * 10.60, 2)
    s3_cost = round(3200 * 8.80, 2)
    s3_gp = round(s3_amt - s3_cost - 100, 2)
    s3_comm = round(s3_amt * 0.02, 2)
    o3 = conn.execute(
        """INSERT INTO sales_orders (bill_no, date, customer_name, salesperson_name, unit, total_rolls, total_qty, total_meters, total_amount, total_cost, freight_fee, gross_profit, commission_amount, status, notes, created_by, created_at)
           VALUES ('XS2607-001','2026-07-06','乘风达','阿林','米',25,3200,3200,?,?,100,?,?,'已出库','国辉送货','老板',?)""",
        (s3_amt, s3_cost, s3_gp, s3_comm, now),
    ).lastrowid
    conn.execute(
        """INSERT INTO sales_items (order_id, dye_lot_id, lot_no, warehouse_id, fabric_name, color, roll_details, rolls, quantity, unit, meters, unit_price, amount, unit_cost, cost_amount)
           VALUES (?,?,'SB2607-001',?,'5061登山布','军绿','',25,3200,'米',3200,10.60,?,?,?)""",
        (o3, l4, main_wh, s3_amt, 8.80, s3_cost),
    )

    # 8. 部分收付款与调账
    conn.execute(
        """INSERT INTO payments (bill_no, date, direction, partner_name, partner_category, account_name, amount, notes, created_by, created_at)
           VALUES ('SK2606-001','2026-06-30','in','超越者','customer','对公账户',20000,'首笔货款','老板',?)""",
        (now,),
    )
    conn.execute(
        """INSERT INTO payments (bill_no, date, direction, partner_name, partner_category, account_name, amount, notes, created_by, created_at)
           VALUES ('FK2606-001','2026-06-25','out','恒耀','supplier','对公账户',30000,'先付部分白坯款','老板',?)""",
        (now,),
    )
    conn.execute(
        """INSERT INTO adjustments (date, partner_name, partner_category, reason, amount, notes, created_by, created_at)
           VALUES ('2026-06-29','联合众兴','customer','短码扣款',-250,'核对短码扣减250元','老板',?)""",
        (now,),
    )

    conn.commit()
    conn.close()
    print("已成功灌入完整布料业务演示数据（含白坯库存、投坯转仓、损耗核算、业务员提成与往来对账）！")


if __name__ == "__main__":
    seed()
