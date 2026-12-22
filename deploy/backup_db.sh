#!/usr/bin/env bash
# 每日 SQLite 在线安全备份脚本（支持 WAL 模式，零依赖，自动压缩并保留最近 30 天）
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/zhongyu-ledger}"
BACKUP_DIR="${BACKUP_DIR:-${APP_DIR}/backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
TS="$(date +%Y%m%d_%H%M%S)"

mkdir -p "${BACKUP_DIR}"

python3 - "${APP_DIR}" "${BACKUP_DIR}" "${TS}" <<'PY'
import gzip
import os
import shutil
import sqlite3
import sys

app_dir, backup_dir, ts = sys.argv[1], sys.argv[2], sys.argv[3]

for name in ("fabric_ledger.db", "agent_data.db"):
    src_path = os.path.join(app_dir, name)
    if not os.path.isfile(src_path):
        continue
    raw_dst = os.path.join(backup_dir, f"{name[:-3]}_{ts}.db")
    gz_dst = raw_dst + ".gz"
    src = sqlite3.connect(src_path, timeout=15)
    dst = sqlite3.connect(raw_dst)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    with open(raw_dst, "rb") as f_in, gzip.open(gz_dst, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)
    os.remove(raw_dst)
    print(f"[OK] Backed up {name} -> {gz_dst}")
PY

find "${BACKUP_DIR}" -type f -name "*.db.gz" -mtime +"${KEEP_DAYS}" -delete
