#!/usr/bin/env python3
"""
清空测试数据、初始化干净生产数据库脚本。

安全特性：
1. 清空前会自动使用 SQLite 在线备份 API 将旧的 fabric_ledger.db / agent_data.db
   备份到 backups/pre_clean_YYYYMMDD_HHMMSS/，绝不丢数据。
2. 清空所有业务单据、客户/供应商/加工厂、测试业务员、测试员工账号（sales1/warehouse1）。
3. 仅保留：主库、4 个常用收付款账户（对公账户/老板私人卡/微信支付宝/现金）、以及唯一老板账号 admin。
4. 支持 --boss-password 指定新强密码，或 --keep-admin-password 沿用当前老板密码，
   若两者都不传则自动生成 12 位随机强密码并打印一次。
"""

import argparse
import os
import secrets
import sqlite3
import string
import sys
from datetime import datetime

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT_DIR)

os.environ["PROD_INIT"] = "1"
import db  # noqa: E402

try:
    from agent import store as agent_store  # noqa: E402
except ImportError:
    agent_store = None


def atomic_backup(src_path: str, dst_path: str) -> bool:
    if not os.path.isfile(src_path):
        return False
    os.makedirs(os.path.dirname(dst_path), exist_ok=True)
    src = sqlite3.connect(src_path, timeout=10)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return True


def remove_sqlite_files(base_path: str):
    for suffix in ("", "-wal", "-shm", "-journal"):
        p = base_path + suffix
        if os.path.exists(p):
            os.remove(p)


def generate_strong_password(length: int = 12) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def main():
    parser = argparse.ArgumentParser(description="安全备份并清空测试数据，初始化干净生产数据库")
    parser.add_argument("--boss-username", default="admin", help="自定义初始老板登录账号（默认 admin，建议上线改成专属账号）")
    parser.add_argument("--boss-name", default="老板", help="自定义老板显示姓名（默认 老板）")
    parser.add_argument("--boss-password", default="", help="指定老板账号的新登录密码（建议至少 8 位）")
    parser.add_argument("--keep-admin-password", action="store_true", help="保留旧库中首个老板账号的原密码")
    parser.add_argument("--reset-agent-config", action="store_true", help="同时重置 AI 账务助手的模型配置与 API Key")
    parser.add_argument("--no-backup", action="store_true", help="跳过清理前自动备份（不推荐）")
    args = parser.parse_args()

    boss_username = (args.boss_username or "admin").strip()
    boss_name = (args.boss_name or "老板").strip()
    if not boss_username:
        raise SystemExit("错误：--boss-username 不能为空")

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_dir = os.path.join(ROOT_DIR, "backups", f"pre_clean_{ts}")

    # 1. Read existing admin password hash / agent_config before wiping if needed
    old_admin_hash = None
    if args.keep_admin_password and os.path.isfile(db.DB_PATH):
        try:
            c = sqlite3.connect(db.DB_PATH, timeout=5)
            row = c.execute("SELECT password_hash FROM users WHERE role = '老板' ORDER BY id LIMIT 1").fetchone()
            if row:
                old_admin_hash = row[0]
            c.close()
        except Exception:
            pass

    old_agent_cfg = None
    if agent_store is not None and not args.reset_agent_config and os.path.isfile(agent_store.AGENT_DB_PATH):
        try:
            c = sqlite3.connect(agent_store.AGENT_DB_PATH, timeout=5)
            c.row_factory = sqlite3.Row
            row = c.execute("SELECT * FROM agent_config WHERE id = 1").fetchone()
            if row:
                old_agent_cfg = dict(row)
            c.close()
        except Exception:
            pass

    # 2. Atomic backup of old databases
    backed_up = []
    if not args.no_backup:
        if atomic_backup(db.DB_PATH, os.path.join(backup_dir, "fabric_ledger.db")):
            backed_up.append("fabric_ledger.db")
        if agent_store is not None and atomic_backup(agent_store.AGENT_DB_PATH, os.path.join(backup_dir, "agent_data.db")):
            backed_up.append("agent_data.db")

    # 3. Wipe and re-init clean fabric_ledger.db (PROD_INIT=1 => only admin + 主库 + 4 accounts)
    remove_sqlite_files(db.DB_PATH)
    db.init_db()

    generated_pwd = ""
    conn = db.get_conn()
    try:
        if args.boss_password:
            if len(args.boss_password) < 6:
                raise SystemExit("错误：--boss-password 密码长度至少需要 6 位")
            pwd_hash = db.hash_password(args.boss_password)
        elif old_admin_hash:
            pwd_hash = old_admin_hash
        else:
            generated_pwd = generate_strong_password(12)
            pwd_hash = db.hash_password(generated_pwd)

        conn.execute(
            "UPDATE users SET username = ?, display_name = ?, password_hash = ? WHERE username = 'admin'",
            (boss_username, boss_name, pwd_hash),
        )
        conn.commit()
    finally:
        conn.close()

    # 4. Wipe test chat history in agent_data.db if agent module is installed
    if agent_store is not None:
        remove_sqlite_files(agent_store.AGENT_DB_PATH)
        agent_store.init_agent_db()
        if old_agent_cfg:
            aconn = agent_store.get_agent_conn()
            try:
                aconn.execute(
                    """
                    UPDATE agent_config
                    SET provider = ?, base_url = ?, api_key = ?, model = ?,
                        temperature = ?, max_steps = ?, timeout_sec = ?, updated_by = ?, updated_at = ?
                    WHERE id = 1
                    """,
                    (
                        old_agent_cfg.get("provider", "demo"),
                        old_agent_cfg.get("base_url", ""),
                        old_agent_cfg.get("api_key", ""),
                        old_agent_cfg.get("model", "local-demo-router"),
                        old_agent_cfg.get("temperature", 0.2),
                        old_agent_cfg.get("max_steps", 6),
                        old_agent_cfg.get("timeout_sec", 60),
                        old_agent_cfg.get("updated_by", ""),
                        old_agent_cfg.get("updated_at", db.now_str()),
                    ),
                )
                aconn.commit()
            finally:
                aconn.close()

    print("=== 生产空白账本初始化完成 ===")
    if backed_up:
        print(f"旧库已安全备份至: {backup_dir} ({', '.join(backed_up)})")
    print(f"干净账本路径: {db.DB_PATH}")
    print(f"保留基础档案: 主库、4 个默认收付款账户、唯一老板账号 {boss_username}（测试业务员与演示员工账号已清空）")
    if args.boss_password:
        print(f"老板账号 {boss_username} 密码已按参数设置完成。")
    elif old_admin_hash:
        print(f"老板账号 {boss_username} 沿用原密码（上线公网前请在左下角『改密码』改成强密码）。")
    elif generated_pwd:
        print(f"老板账号: {boss_username}")
        print(f"自动生成的随机强密码（请立即保存）: {generated_pwd}")


if __name__ == "__main__":
    main()
