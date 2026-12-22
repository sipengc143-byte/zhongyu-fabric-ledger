#!/usr/bin/env bash
# Ubuntu 22.04 / 24.04 一键部署脚本：安装常驻服务 + 自动备份 + 可选 Caddy 自动 HTTPS
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DOMAIN=""
IP_ONLY="0"
BOSS_USERNAME="admin"
BOSS_PASSWORD=""
RESET_DB="0"
PORT="8899"

while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --ip-only) IP_ONLY="1"; shift ;;
    --boss-username) BOSS_USERNAME="$2"; shift 2 ;;
    --boss-password) BOSS_PASSWORD="$2"; shift 2 ;;
    --reset-db) RESET_DB="1"; shift ;;
    --port) PORT="$2"; shift 2 ;;
    *) echo "未知参数: $1"; exit 1 ;;
  esac
done

if [ -z "${DOMAIN}" ] && [ "${IP_ONLY}" != "1" ]; then
  echo "请指定部署方式："
  echo "  有域名（自动 HTTPS）: sudo bash deploy/setup_server.sh --domain erp.你的域名.com --boss-username 你的账号 --boss-password '你的强密码'"
  echo "  暂用公网 IP 访问:     sudo bash deploy/setup_server.sh --ip-only --boss-username 你的账号 --boss-password '你的强密码'"
  exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "正在安装 python3..."
  apt-get update -y && apt-get install -y python3
fi

chmod +x "${APP_DIR}/deploy/backup_db.sh" "${APP_DIR}/deploy/init_clean_db.py"

# 1. 初始化干净的生产数据库（仅首次部署，或显式传入 --reset-db 时执行）
if [ ! -f "${APP_DIR}/fabric_ledger.db" ] || [ "${RESET_DB}" = "1" ]; then
  echo "正在初始化干净的生产数据库..."
  if [ -n "${BOSS_PASSWORD}" ]; then
    python3 "${APP_DIR}/deploy/init_clean_db.py" --boss-username "${BOSS_USERNAME}" --boss-password "${BOSS_PASSWORD}"
  else
    python3 "${APP_DIR}/deploy/init_clean_db.py" --boss-username "${BOSS_USERNAME}"
  fi
else
  echo "检测到已有生产数据库 ${APP_DIR}/fabric_ledger.db，保持原数据不动。"
fi

# 2. 写入并启动 systemd 常驻服务
if [ "${IP_ONLY}" = "1" ]; then
  BIND_HOST="0.0.0.0"
  COOKIE_SEC="0"
else
  BIND_HOST="127.0.0.1"
  COOKIE_SEC="1"
fi

cat >/etc/systemd/system/zhongyu-ledger.service <<EOF
[Unit]
Description=Zhongyu Fabric Ledger Web System
After=network.target

[Service]
Type=simple
WorkingDirectory=${APP_DIR}
Environment=HOST=${BIND_HOST}
Environment=PORT=${PORT}
Environment=COOKIE_SECURE=${COOKIE_SEC}
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 ${APP_DIR}/server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable zhongyu-ledger
systemctl restart zhongyu-ledger
sleep 1

# 3. 健康检查
if python3 -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:${PORT}/api/health', timeout=5).read().decode())"; then
  echo "[OK] 账务系统后台服务启动成功！"
else
  echo "[ERROR] 服务启动失败，请查看日志: journalctl -u zhongyu-ledger -n 50"
  exit 1
fi

# 4. 配置每天凌晨 03:00 自动备份数据库（保留 30 天）
CRON_FILE="/etc/cron.d/zhongyu-ledger-backup"
cat >"${CRON_FILE}" <<EOF
SHELL=/bin/bash
0 3 * * * root APP_DIR=${APP_DIR} ${APP_DIR}/deploy/backup_db.sh >> /var/log/zhongyu-backup.log 2>&1
EOF
chmod 644 "${CRON_FILE}"
echo "[OK] 已配置每天凌晨 03:00 自动压缩备份数据库（保留 30 天，目录：${APP_DIR}/backups）"

# 5. 若配置了域名，则安装并启动 Caddy（自动申请免费 HTTPS 证书）
if [ -n "${DOMAIN}" ]; then
  if ! command -v caddy >/dev/null 2>&1; then
    echo "正在安装 Caddy（用于自动配置免费 HTTPS 证书）..."
    apt-get update -y
    apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl gnupg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -y && apt-get install -y caddy
  fi
  cat >/etc/caddy/Caddyfile <<EOF
${DOMAIN} {
    encode gzip
    reverse_proxy 127.0.0.1:${PORT}
}
EOF
  systemctl enable caddy
  systemctl restart caddy
  echo ""
  echo "============================================================"
  echo "上线完成！请确认云服务器防火墙已放行 80 和 443 端口。"
  echo "员工访问地址: https://${DOMAIN}"
  echo "老板登录账号: ${BOSS_USERNAME}"
  echo "============================================================"
else
  echo ""
  echo "============================================================"
  echo "上线完成！请确认云服务器防火墙已放行 ${PORT} 端口。"
  echo "员工访问地址: http://<你的服务器公网IP>:${PORT}"
  echo "老板登录账号: ${BOSS_USERNAME}"
  echo "（后续域名备案好后，再运行 --domain 即可无缝升级为 HTTPS）"
  echo "============================================================"
fi
