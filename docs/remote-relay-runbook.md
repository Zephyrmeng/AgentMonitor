# Agent Monitor 远程服务器（自托管中继）完整操作手册

> **读者定位**：本手册同时面向 **人类操作者** 与 **AI Coding Agent**。每一操作均拆分为「目标 → 具体步骤（命令 / UI 路径）→ 预期反馈（Success Signal）→ 失败排查（If It Fails）」，并明确标出只读检查与写入边界。
>
> **适用版本**：`v0.11.0`（桌面端 Mac / Windows + Android 13–17 客户端 + V1 单权威只读中继）。
>
> **部署基线模板**：[deploy/relay/README.md](../deploy/relay/README.md) · [docker-compose.yml](../deploy/relay/docker-compose.yml) · [Caddyfile.example](../deploy/relay/Caddyfile.example) · [nginx-agent-monitor-relay.conf.template](../deploy/relay/nginx-agent-monitor-relay.conf.template) · [verify_remote_relay.py](../deploy/relay/verify_remote_relay.py)。

---

## 0. Agent 与操作者前置契约（必读）

### 0.1 链路拓扑

```text
[电脑端编码 Agent]  --Hook {}-->  [AgentMonitor 桌面端]  --HTTPS POST /api/v1/events (Bearer amc_*)-->  [自托管中继服务器]
                                                                                                               |
[Android 手机 App]  <--HTTPS /api/v1/snapshot + WSS /ws/v1/stream (Bearer amv_*)-------------------------------+
```

### 0.2 不可违反的 6 条硬红线（Invariants）

| 编号 | 红线 | 违反后果 |
| --- | --- | --- |
| `INV-1` | **独立 HTTPS 根域名（`/`）**，例如 `https://monitor.example.com` | Android `RelayConfig` 与 `verify_remote_relay.py` 会直接拒绝带子路径（如 `/monitor`）或非 HTTPS 的远程地址 |
| `INV-2` | **HTTPS 端点严禁 301/302 重定向** | 桌面端与 Android 均禁用自动跟随重定向（`follow_redirects=False`），防止 `Authorization` 请求头外泄 |
| `INV-3` | **中继本体仅监听 `127.0.0.1:8765`**，公网仅开放 `443`（与 ACME 用 `80`） | 防止绕过 TLS 明文暴露写接口与只读接口 |
| `INV-4` | **单进程单权威（`workers=1`）** | 多进程并发写同一 SQLite 会触发 `relay/store.py` 进程锁拒绝启动，破坏游标单调性 |
| `INV-5` | **读写凭据严格分离**：`amc_*`（写）仅给电脑，`amv_*`（只读）仅给手机 | 手机端与服务端均会直接拦截把 `amc_*` 用于只读端或把 `amv_*` 用于写入端 |
| `INV-6` | **凭据零泄漏**：不提交到 Git、不写入 shell 历史明文参数、不在 Nginx/Caddy 访问日志打印 `Authorization` | 防止凭据落盘到日志、命令历史或代码仓库 |

### 0.3 占位符变量约定

在以下全部步骤中，先确定这 5 个变量并保持一致：

| 变量占位符 | 含义 | 格式 / 要求 |
| --- | --- | --- |
| `<RELAY_DOMAIN>` | 你的专属子域名 | 例如 `monitor.example.com`（不含 `https://`，不含尾斜杠与子路径） |
| `<SERVER_HOST>` | 你的 Linux 服务器 SSH 地址 | 例如 `ubuntu@203.0.113.10` |
| `<SERVER_REPO>` | 服务器上存放本仓库的路径 | 例如 `/opt/AgentMonitor` |
| `<COLLECTOR_TOKEN>` | 电脑端写入凭据 | `amc_` 前缀 + 48 位十六进制（仅给桌面端） |
| `<VIEWER_TOKEN>` | 手机端只读查看凭据 | `amv_` 前缀 + 48 位十六进制（仅给手机端，支持多行多设备） |

### 0.4 全流程阶段检查表（Stage Gate）

> **Agent 执行提示**：每个阶段必须满足「通过判据」后再进入下一阶段；凡涉及修改服务器已有 Caddy/Nginx 正式配置或防火墙规则的步骤，在执行前需先备份原配置并向用户确认。

| 阶段 | 角色 / 位置 | 操作性质 | 核心目标 | 通过判据（Gate） |
| --- | --- | --- | --- | --- |
| **Phase 1** | 服务器（只读预检） | 只读 | 确认 DNS、端口、`docker`/`python` 环境 | DNS 命中服务器 IP；`8765` 空闲；`80/443` 可用 |
| **Phase 2** | 服务器（部署中继） | 写入 | 生成 `amc_*`/`amv_*` 并启动单权威中继 | `http://127.0.0.1:8765/healthz` 返回 `200` + `{"status":"ok","read_only":true}` |
| **Phase 3** | 服务器（HTTPS/WSS） | 写入 | 配置 Caddy 或 Nginx 终结 TLS/WSS | `https://<RELAY_DOMAIN>/healthz` 返回 `200` 且无重定向 |
| **Phase 4** | 本机电脑（自动化验收） | 只读探针 | 运行 `verify_remote_relay.py` 全量校验 | JSON 输出 `"wss_verified": true` 且 `"read_only_verified": true` |
| **Phase 5** | 电脑桌面端（GUI） | 写入配置 | 填入中继与 `amc_*`（建议含 `amv_*`）并切至远程模式 | 状态页显示 `● 监控中` 与 `↔ 远程中继` |
| **Phase 6** | Android 手机端 | 写入配置 | 扫桌面端远程 `v=1` 二维码（或手填 / CLI 扫码）并切 5G 实测 | 脱离 Wi-Fi 后手机实时收到电脑 Agent 状态 |

---

## Phase 1：服务器与域名预检（只读）

### Step 1.1 — 验证域名 DNS 解析已指向目标服务器

**操作**（在本地电脑或服务器均可执行）：

```bash
dig +short A <RELAY_DOMAIN>
# 如服务器使用 IPv6，再查 AAAA 记录：
dig +short AAAA <RELAY_DOMAIN>
```

**预期反馈**：
- 返回你云服务器的公网 IPv4（及可选 IPv6）地址，且没有返回 CNAME 循环或空结果。

**如果失败**：
- 在域名 DNS 服务商处为 `<RELAY_DOMAIN>` 添加 `A` 记录指向服务器公网 IP，TTL 建议设 `300`，等待生效后再继续（如使用 Cloudflare 等 CDN 代理，建议先切换为「仅 DNS / 灰云」避免额外重定向或 WebSocket 超时干扰）。

---

### Step 1.2 — 检查服务器端口与运行环境

**操作**（SSH 登录到 `<SERVER_HOST>` 后执行）：

```bash
# 1. 检查 80 / 443 / 8765 监听情况
sudo ss -tlnp | grep -E ':(80|443|8765)\b' || echo "80/443/8765 当前无冲突监听"

# 2. 检查 Docker Compose（路线 A 推荐）
docker --version && docker compose version

# 3. 检查现有反代服务（判断用 Caddy 还是 Nginx）
which caddy nginx || true
```

**预期反馈**：
- `8765` 端口未被占用。
- 若计划走 **路线 A（Docker Compose）**：`docker compose version` 返回 `v2.x` 及以上。
- 若服务器上已经运行了 `nginx` 或 `caddy` 占用 `80/443`，后续在 Phase 3 直接为其新增一个独立虚拟主机/站点块（不要强杀现有站点）。
- 确认云服务商安全组 / 宿主机防火墙放行了 TCP `80` 和 `443`，**不要放行 TCP `8765`**。

---

## Phase 2：在服务器上启动单权威只读中继

先在服务器拉取代码仓库：

```bash
git clone https://github.com/Zephyrmeng/AgentMonitor.git <SERVER_REPO>
cd <SERVER_REPO>
# 如使用 v0.11.0 预览分支：
git checkout feat/desktop-lan-v0.11
```

接下来从 **路线 A（Docker Compose，推荐）** 或 **路线 B（Linux `systemd`）** 中二选一。

---

### 路线 A（推荐）：Docker Compose 部署

#### Step 2A.1 — 生成读写分离的密钥文件

**操作**（在 `<SERVER_REPO>` 目录下执行）：

```bash
mkdir -p deploy/relay/secrets
chmod 700 deploy/relay/secrets

# 生成高熵写入凭据 (amc_*) 与只读凭据 (amv_*)
umask 077
printf 'amc_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/collector_token.secret
printf 'amv_%s\n' "$(openssl rand -hex 24)" > deploy/relay/secrets/viewer_tokens.secret

# 容器以非 root UID 10001 运行，赋予 10001 独占可读权限
sudo chown 10001:10001 deploy/relay/secrets/collector_token.secret deploy/relay/secrets/viewer_tokens.secret
sudo chmod 0600 deploy/relay/secrets/collector_token.secret deploy/relay/secrets/viewer_tokens.secret
```

> **多台手机支持**：如需为多台手机签发独立可撤销的只读令牌，可在 `viewer_tokens.secret` 中每行写一个 `amv_*` 令牌（支持换行或逗号分隔）。

**预期反馈**（检查权限与格式，不直接把凭据刷进公开日志）：

```bash
sudo ls -la deploy/relay/secrets/
sudo awk '{print FILENAME, "len=" length($0), "prefix=" substr($0,1,4)}' \
  deploy/relay/secrets/collector_token.secret \
  deploy/relay/secrets/viewer_tokens.secret
```

- 权限列显示 `-rw-------` 且属主为 `10001 10001`。
- `collector_token.secret`：`len=52 prefix=amc_`。
- `viewer_tokens.secret`：`len=52 prefix=amv_`。
- 人工操作者此时可自行在私密终端查看并暂存这两个令牌（`sudo cat deploy/relay/secrets/*.secret`），供后续桌面端和手机端填入。

---

#### Step 2A.2 — 构建并启动单权威容器

**操作**：

```bash
cd <SERVER_REPO>
docker compose -f deploy/relay/docker-compose.yml up -d --build
docker compose -f deploy/relay/docker-compose.yml ps
```

**预期反馈**：
- 构建完成且 `agent-monitor-relay` 容器状态为 `Up`。
- 端口映射列明确显示 `127.0.0.1:8765->8765/tcp`（**不是** `0.0.0.0:8765`）。

**验证回环接口与日志**：

```bash
# 查看启动日志（应无 PermissionError / Traceback）
docker compose -f deploy/relay/docker-compose.yml logs --tail=30

# 验证匿名 /healthz
curl -si http://127.0.0.1:8765/healthz
```

**预期反馈**：
- HTTP 状态为 `HTTP/1.1 200 OK`。
- 响应头包含 `cache-control: no-store` 与 `vary: Authorization`。
- 响应体严格为：`{"status":"ok","read_only":true}`（不泄露 `authority_id` 或在线状态）。

**如果失败**：
- 若日志报 `PermissionError: '/run/secrets/collector_token'`：检查宿主机 `deploy/relay/secrets/` 目录是否允许 UID `10001` 穿越或改用 `sudo chown -R 10001:10001 deploy/relay/secrets`。
- 若日志报 `lock` 错误：说明宿主机或另一个容器已经占用了同一 SQLite 数据卷，确保只运行一个中继实例（`INV-4`）。

---

### 路线 B（备选）：Linux `systemd` 裸机部署

如不使用 Docker，请按以下步骤部署：

#### Step 2B.1 — 创建隔离用户、目录与 Python 虚拟环境

```bash
sudo useradd --system --no-create-home --shell /usr/sbin/nologin agentmonitor || true
sudo install -d -o root -g agentmonitor -m 0750 /etc/agent-monitor-relay
sudo install -d -o agentmonitor -g agentmonitor -m 0700 /var/lib/agent-monitor-relay
sudo install -d -o root -g root -m 0755 /opt/agent-monitor-relay

sudo cp -r <SERVER_REPO>/relay <SERVER_REPO>/shared <SERVER_REPO>/platform_adapters \
  <SERVER_REPO>/deploy/relay/requirements-relay.txt /opt/agent-monitor-relay/

sudo python3 -m venv /opt/agent-monitor-relay/.venv
sudo /opt/agent-monitor-relay/.venv/bin/pip install --upgrade pip
sudo /opt/agent-monitor-relay/.venv/bin/pip install -r /opt/agent-monitor-relay/requirements-relay.txt
```

#### Step 2B.2 — 生成 `0640` 环境文件并启动 `systemd` 服务

```bash
sudo sh -c 'umask 027; printf "AGENT_MONITOR_COLLECTOR_TOKEN=amc_%s\nAGENT_MONITOR_VIEWER_TOKENS=amv_%s\n" \
  "$(openssl rand -hex 24)" "$(openssl rand -hex 24)" > /etc/agent-monitor-relay/relay.env'
sudo chown root:agentmonitor /etc/agent-monitor-relay/relay.env
sudo chmod 0640 /etc/agent-monitor-relay/relay.env

sudo cp <SERVER_REPO>/deploy/relay/agent-monitor-relay.service.template \
  /etc/systemd/system/agent-monitor-relay.service
sudo systemctl daemon-reload
sudo systemctl enable --now agent-monitor-relay.service
sudo systemctl status agent-monitor-relay.service --no-pager
```

**预期反馈**：
- `systemctl status` 显示 `Active: active (running)`。
- `curl -si http://127.0.0.1:8765/healthz` 返回 `HTTP/1.1 200 OK` 与 `{"status":"ok","read_only":true}`。

---

## Phase 3：配置 HTTPS / WSS 反向代理

根据服务器上使用的反代软件，从 **方案 3A（Caddy）** 或 **方案 3B（Nginx）** 二选一。

---

### 方案 3A（推荐）：Caddy（自动申请并续期 Let's Encrypt 证书）

1. 如尚未安装 Caddy，按官方源安装（Ubuntu/Debian 示例）：
   ```bash
   sudo apt-get update && sudo apt-get install -y caddy
   ```
2. 备份现有 `/etc/caddy/Caddyfile`（如有），然后追加基于 [Caddyfile.example](../deploy/relay/Caddyfile.example) 的站点块（替换 `<RELAY_DOMAIN>`）：
   ```caddyfile
   <RELAY_DOMAIN> {
   	request_body {
   		max_size 2MB
   	}

   	header {
   		Strict-Transport-Security "max-age=31536000; includeSubDomains"
   		X-Content-Type-Options "nosniff"
   		Referrer-Policy "no-referrer"
   		-Server
   	}

   	reverse_proxy 127.0.0.1:8765 {
   		flush_interval -1
   	}
   }
   ```
   > Caddy 默认原生支持 WebSocket 升级（`/ws/v1/stream`），`flush_interval -1` 确保实时推送不被缓冲延迟。
3. 校验语法并重载：
   ```bash
   sudo caddy validate --config /etc/caddy/Caddyfile
   sudo systemctl reload caddy
   ```

**预期反馈**：
- `caddy validate` 输出 `Valid configuration`。
- 等待 5–15 秒证书签发完成后，执行：
  ```bash
  curl -si https://<RELAY_DOMAIN>/healthz
  ```
- 返回 `HTTP/2 200`（无 `301`/`302` 跳转），响应体为 `{"status":"ok","read_only":true}`。

---

### 方案 3B：Nginx + Certbot

1. 先备份现有配置，再将 [nginx-agent-monitor-relay.conf.template](../deploy/relay/nginx-agent-monitor-relay.conf.template) 复制到 `/etc/nginx/sites-available/agent-monitor-relay.conf`（或 `/etc/nginx/conf.d/`）。
2. 修改模板中的 4 处适配项：
   - 将全部 `monitor.example.com` 替换为 `<RELAY_DOMAIN>`。
   - **Nginx 版本检查**（`nginx -v`）：若版本 `>= 1.25.1`，把 `listen 443 ssl http2;` 拆写为：
     ```nginx
     listen 443 ssl;
     http2 on;
     ```
   - **IPv6 检查**：如果服务器没有公网 IPv6，注释掉 `listen [::]:80;` 和 `listen [::]:443 ...;` 两行。
   - **证书路径**：先用 Certbot 签发证书（如 `sudo certbot certonly --webroot -w /var/www/certbot -d <RELAY_DOMAIN>`）再启用 443 块，或替换为已有有效证书路径。
   - **日志脱敏**：确认你的 Nginx `log_format` 没有记录 `$http_authorization`。
3. 启用站点、校验并重载：
   ```bash
   sudo ln -sf /etc/nginx/sites-available/agent-monitor-relay.conf /etc/nginx/sites-enabled/
   sudo nginx -t
   sudo systemctl reload nginx
   ```

**预期反馈**：
- `nginx -t` 输出 `syntax is ok` 且 `test is successful`。
- `curl -si https://<RELAY_DOMAIN>/healthz` 返回 `200` 且响应体为 `{"status":"ok","read_only":true}`，**无 301/302 重定向**。

---

## Phase 4：在电脑端运行自动化端到端验收（必过门禁）

在把桌面端和手机端接上去之前，**必须先在你的 Mac/本地电脑上运行仓库自带的只读验收脚本**，一次验证 HTTPS、WSS、鉴权与只读红线。

### Step 4.1 — 安全暂存只读凭据（无 shell 历史泄漏）

**操作**（在本地电脑终端执行）：

```zsh
# 交互输入 <VIEWER_TOKEN> (amv_*)，不回显、不进命令历史
read -rs "AMV_TOK?输入只读查看凭据 (amv_*): " && echo
(umask 077 && printf '%s\n' "$AMV_TOK" > /tmp/am_verify_viewer.secret)
unset AMV_TOK
```

### Step 4.2 — 运行 `verify_remote_relay.py`

**操作**（使用含 `httpx` 与 `websockets` 的 Python 环境，例如 `.venv/bin/python`）：

```zsh
python3 deploy/relay/verify_remote_relay.py https://<RELAY_DOMAIN> \
  --token-file /tmp/am_verify_viewer.secret
```

该脚本会自动执行 **7 项严格检查**：
1. 匿名 `GET /healthz` 返回 `200`、精确最小体 `{"status":"ok","read_only":true}`、`Cache-Control: no-store`、`Vary: Authorization`。
2. 鉴权 `GET /healthz` 返回 `200` 及一致的 `authority_id`。
3. 无凭据 `GET /api/v1/snapshot` 返回 `401`。
4. 携带 `amv_*` 的 `GET /api/v1/snapshot` 返回 `200`（零重定向）、`read_only=true`、`protocol_version=1`、`Vary: X-Agent-Monitor-Features`。
5. `POST /api/v1/commands` 被强制拒绝，返回 `403` + `{"error":"READ_ONLY_V1"}`。
6. 用只读凭据 `amv_*` 向 `POST /api/v1/events` 写入被强制拒绝，返回 `403`。
7. 建立 `wss://<RELAY_DOMAIN>/ws/v1/stream` 实时流连接并收到首帧 `type="snapshot"` 且 `authority_id` 一致。

**预期反馈（退出码 `0`）**：

```json
{
  "origin": "https://<RELAY_DOMAIN>",
  "authority_id": "<uuid>",
  "snapshot_version": 0,
  "link_health": "unsynced",
  "total_runs": 0,
  "ws_verified": true,
  "tls_verified": true,
  "wss_verified": true,
  "read_only_verified": true
}
```

> 关键判定：必须同时满足 `"wss_verified": true`、`"tls_verified": true` 与 `"read_only_verified": true`（初次部署尚未连接桌面端时 `link_health` 为 `"unsynced"`、`total_runs` 为 `0` 属正常现象）。

**常见 `FAIL:` 反馈与修复对照**：

| 报错关键词 | 根因 | 修复方式 |
| --- | --- | --- |
| `expected 200, got 301` / `302` | HTTPS 站点配置了重定向（如根域跳 `www`）或套了跳转规则 | 移除 HTTPS 侧重定向，确保根域名直接反代 `127.0.0.1:8765` |
| `expected 200, got 401` | 填入的 `amv_*` 与服务器 `viewer_tokens.secret` 不一致，或 Nginx 吞掉了 `Authorization` 头 | 核对令牌无多余空格；检查反代未覆盖 `Authorization` |
| `Viewer POST /api/v1/events expected 403, got 422` | 误把写入凭据 `amc_*` 当成了只读凭据传给 `--token-file` | 换回 `amv_*` 只读凭据 |
| `verify_wss` 超时或 `400/426/502` | 反代未正确配置 `/ws/v1/stream` 的 `Upgrade` / `Connection` 头 | 核对 Nginx `location = /ws/v1/stream` 或 Caddy `reverse_proxy` 配置 |
| `CERTIFICATE_VERIFY_FAILED` | TLS 证书链不完整或自签名证书 | 换用完整链的 Let's Encrypt / 受信 CA 证书 |

---

## Phase 5：在 Mac / Windows 桌面端接入并切换至「远程中继」

### Step 5.1 — 保存、更新或管理远程配置

**操作**（在 **AgentMonitor** 桌面应用内）：
1. 点击顶部胶囊导航栏 **「设置」**。
2. 向下滚动到 **「远程自托管 · 进阶配置」** 卡片，填写：
   - **服务地址**：`https://<RELAY_DOMAIN>`（只需填根域名，程序会自动补齐 `/api/v1/events`；已有远程配置时会自动回显已保存的域名）。
   - **写入凭据**：粘贴 `<COLLECTOR_TOKEN>`（`amc_*`）。
   - **查看凭据（选填，强烈推荐）**：粘贴 `<VIEWER_TOKEN>`（`amv_*`）——填写后不仅会在保存时同时校验读写双通道，还可以直接在桌面端 **「手机与连接」** 一键生成远程 `v=1` 二维码供手机扫码（无需运行终端 CLI）。
3. 点击 **「测试连接并保存」**。

> **按域名原位更新与删除**：对同一个 `https://<RELAY_DOMAIN>` 再次保存会自动更新该域名的凭据与显示名称（默认以域名展示为 `远程中继 · <RELAY_DOMAIN>`），不会产生重复的匿名远程配置。如需移除不再使用的远程配置，可在该卡片点击 **「删除此远程配置」** 并确认；若删除的是当前激活的远程配置，桌面端会先停止远程投递并安全切回局域网。

**内部机制（零副作用探针）**：桌面端 `probe_remote()` 会用 `amc_*` 向 `/api/v1/events` 发送一个空数组 `{"events": []}`——服务端先校验凭据有效再因空批次返回 `422`，从而在**不写入任何假事件**的前提下确认写通路有效；若填写了 `amv_*`，同时会流式校验 `/api/v1/snapshot` 返回 `200`。

**预期反馈**：
- 按钮下方显示保存成功提示，并出现快捷按钮 **「立即切换为远程中继」**。
- 凭据输入框会自动清空（凭据已加密/私有保存，绝不明文滞留或回显）。

**如果失败**：
- 卡片下方会直接显示具体中文原因（如写入凭据被拒、查看凭据被拒或 HTTPS 地址不可达）；确认没有把 `amc_*` 和 `amv_*` 填反，确认服务地址以 `https://` 开头且无多余子路径。
- 如需查看详细脱敏诊断信息，可展开同页 **「维护与诊断 → 诊断信息 / Diagnostics」**。

---

### Step 5.2 — 将监控模式切换为「远程中继」

> **重要提醒（模式互斥）**：电脑端的 **「局域网」** 与 **「远程中继」** 是**二选一互斥投递目标**。离开家准备用 4G/5G 监控前，务必先将电脑端切换为 **「远程中继」**，否则电脑端事件仍只会留在本地局域网，不会发往中继服务器。

**操作**：
1. 在 Step 5.1 保存成功后直接点击 **「立即切换为远程中继」**；或切到顶部 **「手机与连接」**，在底部 **「连接方式 → 监控模式」** 下拉框中将「局域网」切换为 **`远程中继 · <RELAY_DOMAIN>`**。
   > 局域网与远程中继各自使用独立的 `profiles/<id>/outbox.sqlite` 队列；切换过程会自动排空在途批次并关闭局域网内嵌监听，不会串投事件。
2. 顶部切回 **「状态」** 页：
   - 若当前为 **「○ 已停止监控」**，点击 **「开启监控」**。
   - 若原本已开启监控，会自动在远程模式下继续运行。

**预期反馈**：
- 「状态」页顶部状态胶囊显示：**`● 监控中`** 与 **`↔ 远程中继`**。
- 顶部「Agent」页中已启用的 Agent（如 Antigravity / Codex / Claude Code）保持接入状态。
- 约 10–30 秒内，桌面端发送首次心跳后，重新执行一次 Phase 4 的 `verify_remote_relay.py`，`link_health` 会从 `"unsynced"` 变为 **`"online"`**。

---

## Phase 6：在 Android 手机端连接远程中继并完成 5G 外网验收

远程中继（`v=1`）提供 **三种** 连接方式，任选其一即可（均支持保留原有的局域网配置，随时来回切换）：

### 方式 A（推荐，最简单）：在桌面端「手机与连接」直接生成远程 `v=1` 二维码，手机离线相机一扫直连

无需在手机上手动输入长串 Token，也无需运行任何 Python CLI 命令（前提：Step 5.1 已填写只读查看凭据 `amv_*`，且桌面端已切到 **「远程中继」** 模式）。

**操作**：
1. 在电脑端打开 **「手机与连接」** 页面，顶部卡片会自动切换为 **「扫码连接远程中继」**（标签：`长期只读凭据`）。
   - 如果尚未保存只读查看凭据 `amv_*`，卡片会给出提示与 **「前往设置补充查看凭据」** 按钮，补齐保存后再回到此页即可。
2. 点击 **「生成远程配对二维码」**，弹出包含 `v=1` 只读配对信息的二维码窗口。
   > 安全提示：与局域网 5 分钟一次性配对码不同，此远程二维码包含**长期只读凭据（`amv_*`）**，请勿截图外传；用完即关。
3. 在 Android 手机打开 **Agent Monitor**，点击 **「连接电脑」** → **「打开相机扫码」**，对准电脑屏幕二维码扫描。
   > 说明：远程 `v=1` 二维码无需经过 Android 17 的「第 1 步局域网系统选择器」，扫码后确认卡片会自动亮起。
4. 在手机端 **「核对连接目标」** 卡片中确认目标域名与模式为 **`远程中继`**，点击 **「确认连接」**（或 **「停止当前监控并连接」**）；连接完成后关闭电脑端二维码弹窗即可。

---

### 方式 B：在手机 App「设置」中手动填写中继地址与只读 Token

如果不方便扫码，也可以直接在手机 App 内手动填写：

**操作**：
1. 在手机上打开 **Agent Monitor**。
2. 切到底部 **「设置」** → 点 **「进阶」** 里的 **「远程中继」**（或在首页点 **「连接电脑」** → 最底部 **「连接远程中继（高级）」**）。
3. 在 **「中继地址与只读凭据」** 卡片中输入（即使当前正在运行局域网监控也可直接编辑，无需先手工停止）：
   - **中继地址**：`https://<RELAY_DOMAIN>`
   - **只读 Token**：粘贴 `<VIEWER_TOKEN>`（`amv_*`，切勿粘贴 `amc_*`）
4. 先点击 **「测试连接」**。
   - **预期反馈**：下方提示 **`连接通过 · 快照版本 <数字>`**。
5. 点击 **「保存并开启监控」**（若当前正在运行其他模式，按钮会显示 **「切换并连接远程中继」**，点击后会自动停止当前监控、保存已校验的远程配置并直接开始远程监控，无需重复确认）。

---

### 方式 C（无 GUI 环境）：在电脑终端用 `collector.pairing` 生成只读二维码

仅当你运行无桌面界面的 headless 采集器，或希望在终端中直接打印二维码时使用：

**操作**（在本地电脑仓库目录执行，使用 Step 4.1 暂存的 `/tmp/am_verify_viewer.secret`）：

```zsh
# 1. 先做脱敏检查（只打印脱敏摘要，不打印明文 token）
python3 -m collector.pairing \
  --endpoint https://<RELAY_DOMAIN> \
  --token-file /tmp/am_verify_viewer.secret \
  --label "My Mac" \
  --no-qr

# 2. 打印终端二维码
python3 -m collector.pairing \
  --endpoint https://<RELAY_DOMAIN> \
  --token-file /tmp/am_verify_viewer.secret \
  --label "My Mac"
```

3. 在手机 App 点 **「连接电脑」** → **「打开相机扫码」**，对准终端二维码扫描。
   > 说明：远程 `v=1` 二维码无需经过 Android 17 的「第 1 步局域网系统选择器」，扫码后确认卡片会自动亮起。
4. 在 **「核对连接目标」** 卡片核对域名无误后，点击 **「确认连接」**（或 **「停止当前监控并连接」**）。

---

### Step 6.3 — 闭环外网真机验收与清理临时文件

**操作**：
1. **关闭手机 Wi-Fi**，确保手机仅使用 **4G / 5G 蜂窝网络**。
2. 观察手机总览页顶部连接胶囊，应显示当前电脑名称与 `远程中继` 在线状态（不再提示「已离开局域网」）。
3. 在电脑上用已接入的 Agent（Antigravity / Codex / Claude Code）发起一轮对话或工具调用。
4. 验收完成，如曾执行 Phase 4 / 方式 C，请删除本机临时只读令牌文件：
   ```zsh
   rm -f /tmp/am_verify_viewer.secret
   ```

**预期反馈**：
- 手机在纯 5G 环境下实时刷新运行状态，通知栏 / HyperOS 超级岛与桌面小组件同步更新；审批或回合结束按提醒分级正常弹出。

---

## Phase 7：日常切换、运维、凭据轮换与故障排查

### 7.1 在「局域网」与「远程中继」之间切换

- **电脑桌面端（二选一互斥投递）**：打开 **「手机与连接 → 连接方式 → 监控模式」**，直接在「局域网」与 `远程中继 · <RELAY_DOMAIN>` 之间切换。**外出使用 4G/5G 监控前，请务必先把电脑端切到「远程中继」**；回到家再用局域网时切回「局域网」即可。如需修改或删除远程配置，前往 **「设置 → 远程自托管」** 按域名原位更新或点击 **「删除此远程配置」**。
- **Android 手机端**：
  - **5G 外出快捷切换**：当手机离开局域网且已保存过远程配置时，总览页连接卡片会直接提供 **「切换到远程中继」** 一键切换按钮（未保存远程配置时提供 **「配置远程中继」** 快捷跳转）。
  - **全部配置管理**：打开 **「设置 → 电脑连接」**，已保存的局域网配置与远程配置都会列在卡片中，点击目标配置即可切换（无需重新扫码或重填 Token），并可删除不再使用的非激活历史配置。

### 7.2 轮换或撤销某台手机的只读凭据

1. 在服务器上编辑 `deploy/relay/secrets/viewer_tokens.secret`（或 `systemd` 的 `/etc/agent-monitor-relay/relay.env`）：移除要撤销的 `amv_*` 行，或新增一行新的 `amv_*`。
2. 重启单权威中继使新令牌生效（SQLite 数据卷中的历史快照不受影响）：
   ```bash
   # Docker Compose
   docker compose -f deploy/relay/docker-compose.yml restart relay
   # 或 systemd
   sudo systemctl restart agent-monitor-relay.service
   ```
3. 被撤销的手机会立即断开并返回 `401`，其他仍在列表中的手机保持正常。

### 7.3 轮换电脑端写入凭据（`amc_*`）

1. 在服务器上生成新 `amc_*` 写入 `collector_token.secret`（或 `relay.env`）并重启中继。
2. 在桌面端 **「设置 → 远程自托管」** 保持同一 `https://<RELAY_DOMAIN>` 并填入新 `amc_*`（如有轮换 `amv_*` 也一并更新），点击 **「测试连接并保存」**——桌面端会按域名**原位更新**该远程配置而不会生成重复项；点击 **「立即切换为远程中继」**（或确认当前已处于远程模式）即可生效。

### 7.4 常见故障排查速查表

| 现象 | 可能原因 | 排查命令 / 位置 | 修复动作 |
| --- | --- | --- | --- |
| 桌面端显示 `● 监控中 · 远程中继`，但手机始终显示无活动或 `unsynced` | 电脑网络代理拦截、防火墙拦外出 443，或旧版手工 `collector.sender` 冲突 | 在桌面端 **「设置 → 维护与诊断」** 展开 **「诊断信息 / Diagnostics」**；服务端跑 `docker compose logs --tail=50` | 核对诊断中报错；确保桌面端已接入目标 Agent（在「Agent」页点「检查接入」） |
| 手机在 Wi-Fi 下正常，切 5G 后连不上远程中继 | 域名只在内网 DNS 解析，或公网 443 被云安全组拦截 | 手机浏览器或蜂窝热点电脑测 `curl -si https://<RELAY_DOMAIN>/healthz` | 在公网 DNS 解析域名并在云服务器安全组放行 TCP 443 |
| 手机提示「中继地址必须使用 HTTPS」或「仅允许根域名」 | 填了 `http://`、挂了 `/subpath`，或末尾带了查询参数 | 检查输入框文本 | 严格填写 `https://<RELAY_DOMAIN>` |
| 手机提示「不允许在只读配对码中使用采集器写密钥（amc_*）」 | 把给电脑的写凭据填到了手机端 | 核对令牌前缀 | 改填服务器 `viewer_tokens.secret` 里的 `amv_*` |
| 手机长连经常每 60 秒断连重连 | Nginx 未对 `/ws/v1/stream` 单独调大 `proxy_read_timeout` | 检查 Nginx 配置 | 按模板设置 `proxy_read_timeout 3600s;` 并 `nginx -t && systemctl reload nginx` |
| 服务器重启后中继起不来 | 多个容器/进程争抢同一 SQLite 锁文件，或挂载目录属主非 `10001` | `docker compose logs relay` / `journalctl -u agent-monitor-relay -n 50` | 保持唯一实例；修复挂载目录与密钥文件权限后重启 |
