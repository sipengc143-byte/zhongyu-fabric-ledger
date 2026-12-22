#!/usr/bin/env bash
# 从 Mac 一键同步代码到云服务器（绝不覆盖服务器上的真实账本 *.db！）
# 用法：bash deploy/upload_to_server.sh root@你的服务器IP
set -euo pipefail

if [ $# -lt 1 ]; then
  echo "用法: bash deploy/upload_to_server.sh root@你的服务器IP [远程目录，默认 /opt/zhongyu-ledger]"
  exit 1
fi

REMOTE="$1"
REMOTE_DIR="${2:-/opt/zhongyu-ledger}"
LOCAL_DIR="$(cd "$(dirname "$0")/.." && pwd)"

echo "正在上传程序文件到 ${REMOTE}:${REMOTE_DIR} ..."
ssh "${REMOTE}" "mkdir -p '${REMOTE_DIR}'"

rsync -avz --delete \
  --exclude '.git/' \
  --exclude '.DS_Store' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude 'miniature_cafe/' \
  --exclude 'backups/' \
  --exclude 'tests/' \
  --exclude '*.db' \
  --exclude '*.db-wal' \
  --exclude '*.db-shm' \
  --exclude '*.db-journal' \
  "${LOCAL_DIR}/" "${REMOTE}:${REMOTE_DIR}/"

echo ""
echo "上传完成！（服务器上的真实数据库 *.db 未被覆盖）"
echo "如果是首次部署，请 SSH 登录服务器后执行："
echo "  方式一（有域名，自动 HTTPS，推荐）："
echo "    sudo bash ${REMOTE_DIR}/deploy/setup_server.sh --domain erp.你的域名.com --boss-password '你的强密码'"
echo "  方式二（暂无域名，先用公网 IP:8899 访问）："
echo "    sudo bash ${REMOTE_DIR}/deploy/setup_server.sh --ip-only --boss-password '你的强密码'"
echo "如果是后续更新代码，只需在服务器重启服务："
echo "    sudo systemctl restart zhongyu-ledger"
