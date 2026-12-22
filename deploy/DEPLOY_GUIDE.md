# 众裕纺织财务系统 · 云服务器上线指南

本系统采用 **纯 Python 3 标准库 + SQLite（零第三方依赖）**，2 核 2G 轻量应用服务器（Ubuntu 22.04 / 24.04）即可长期稳定运行。

---

## 一、首次上线（只需 3 步）

### 第 1 步：准备服务器与端口
1. 在阿里云 / 腾讯云购买 **轻量应用服务器（Ubuntu 22.04 或 24.04，2 核 2G）**：
   - 国内节点（广州/上海）：访问最快，绑正式域名需先做免费 ICP 备案（备案前可先用 IP 访问）；
   - 中国香港节点：免备案，当天买域名解析当天可用。
2. 在云服务器控制台 → **防火墙 / 安全组** 中放行端口：
   - 使用域名 + HTTPS（推荐）：放行 **`80`** 和 **`443`**（TCP）；
   - 暂用公网 IP 访问：放行 **`8899`**（TCP）。
3. 若使用域名，先在域名控制台添加一条 **A 记录**，把域名（如 `erp.你的域名.com`）指向服务器公网 IP。

### 第 2 步：从你的 Mac 上传代码到服务器
在 Mac 终端运行（把 `你的服务器IP` 换成真实 IP）：
```bash
cd /Users/4pppp/Antigravity-everything/小前端
bash deploy/upload_to_server.sh root@你的服务器IP
```
> 上传脚本会自动排除本地测试数据库 `*.db`、旧备份和无关视频文件，安全又快。

### 第 3 步：登录服务器执行一键安装
SSH 登录服务器后运行下面**任意一条**命令（请把密码换成 8 位以上强密码）：

- **方式 A：正式域名 + 自动免费 HTTPS（强烈推荐）**
  ```bash
  sudo bash /opt/zhongyu-ledger/deploy/setup_server.sh \
    --domain erp.你的域名.com \
    --boss-username zhongyu_boss \
    --boss-password '换成你的强密码'
  ```
- **方式 B：先用公网 IP 访问（以后有了域名再执行方式 A 即可）**
  ```bash
  sudo bash /opt/zhongyu-ledger/deploy/setup_server.sh \
    --ip-only \
    --boss-username zhongyu_boss \
    --boss-password '换成你的强密码'
  ```

安装脚本会自动完成：
1. 生成一套 **100% 干净无测试数据** 的正式账本（仅保留 `主库`、4 个默认收付款账户、唯一老板账号 `admin`）；
2. 配置 `systemd` 开机自启 & 异常自动重启；
3. 配置每天凌晨 **03:00 自动在线安全备份**（压缩存放在 `/opt/zhongyu-ledger/backups/`，自动保留 30 天）；
4. 若填了域名，自动安装 Caddy 并免费签发 HTTPS 证书。

---

## 二、上线后给员工建账号
1. 老板用 `admin` 登录后，进入左侧 **系统设置 → 账号与权限**；
2. 按岗位为员工创建独立账号并设置强密码：
   - **业务员**：可开销售单、配缸发货、查看客户应收与自己业绩，不可删账/下载全库；
   - **仓管**：可做采购入库、投坯、染厂/后整、调拨与库存管理，不可看客户销售与利润。

---

## 三、日常运维速查

### 1. 后续改了功能怎么更新上线？（不丢真实账本）
```bash
# 在你的 Mac 终端上传最新代码（脚本已排除 *.db，不会覆盖服务器账本）
cd /Users/4pppp/Antigravity-everything/小前端
bash deploy/upload_to_server.sh root@你的服务器IP

# 重启服务器生效
ssh root@你的服务器IP "sudo systemctl restart zhongyu-ledger"
```

### 2. 如何下载账本备份到本地电脑？
- **网页一键下载（最方便）**：老板登录后点右上角 **··· → 备份数据库**，或在 **系统设置** 右上角点 **下载账本备份 (.db)**。
- **拉取服务器每日定时备份**：
  ```bash
  scp -r root@你的服务器IP:/opt/zhongyu-ledger/backups/ ~/Desktop/zhongyu-backups/
  ```

### 3. 查看运行状态 / 日志
```bash
sudo systemctl status zhongyu-ledger
sudo journalctl -u zhongyu-ledger -n 50
```
