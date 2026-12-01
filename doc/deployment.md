# Linux 部署与 80 端口排障

部署对象是根目录 **Weather99** 网页与模拟采集程序，不是 `vendor/PolyWeather` 的完整上游应用。当前已部署地址：

| 服务器 | 网页 | SSH 用户 | 本机密钥 |
|---|---|---|---|
| 阿里云印尼 | <http://8.215.32.124/> | `root`（22 端口） | `D:\data\ali-yinni.pem` |
| Oracle 韩国 2 | <http://140.245.67.35/> | `ubuntu`（22 端口） | `D:\data\host\keys\140.245.67.35_ubuntu_rsa.key` |

## 热门 Buy-NO 策略更新（2026-11-30）

印尼站已切换到分支 `feat/favorite-no-paper-20261130`，网页与模拟采集统一使用 `/opt/weather99/runtime/paper-favorite/`。这是新策略的独立账本：旧的 `runtime/paper/` 账本（含连亏与回撤计数）原样保留，不篡改历史，也不会因旧风控状态永久 veto 新信号。如需回到旧账户，部署时设置 `RUN_DIR=/opt/weather99/runtime/paper` 再运行部署脚本。

## 多城市更新（2026-11-25）

印尼站公网主页和 API 已验收。10 城均可切换，首轮 20 个市场有盘口，香港展示天文台数据。原源码与账本备份在 `/var/backups/weather99/multicity-20261125T023953Z.kTLK5e10`。

韩国站网页和采集服务均已启动。首轮 10 城和风采集成功，Gamma 连接被重置，20 个市场均缺盘口。原源码与账本备份在 `/var/backups/weather99/multicity-20261125T024046Z.MEB8KPtc`。

## 印尼服务器部署记录（2026-11-18）

北京时间 **20:14** 已完成部署和外部验收：主页与 `/api/dashboard` 均正常返回，网页标题为 `Weather99 — 浦东天气监控`。系统 Ubuntu 24.04.2 / Python 3.12.3；目录 `/opt/weather99`，公网端口 **80**。5888 由现有 VPNGate 占用，未改动。

`weather99-web`、`weather99-paper`、Nginx 均运行，应用服务已设置开机自启；原有 sing-box、vpngate-runner、vpngate-web 保持运行。已配置和风签名凭据，首轮五点采集完整（5/5），今天、明天的市场评估均已完成，无模拟入场。Gamma 与 CLOB 直连探测均返回 HTTP 200。该服务器使用独立新模拟账本（初始现金 50 USD），没有迁移韩国服务器或开发机账户历史。

北京时间 **20:36** 已再次同步当前工作区源码并重启两个应用服务，公网主页标题更新为 `Weather99 — 浦东逐小时气温`，数据接口正常、`healthy=true`；和风五点采集完整，今天和明天评估完成。保留原账本与凭据；更新前备份在服务器 `/var/backups/weather99/pre-update-20261118T123532Z.tar.gz`（含源码、配置和停止写入后的模拟账本）。

印尼服务器重部署命令：

```bash
cd /opt/weather99
bash scripts/deploy-linux.sh 8.215.32.124 80
```

安装依赖时系统 `needrestart` 尝试重启阿里云 Aegis 服务但失败；日志显示它在部署前的 11 月 17 日已存在启动失败记录，残留更新进程仍在。未修改该服务配置。下文保留韩国服务器的首次部署记录和通用操作步骤，印尼服务器使用时替换 IP，root 登录无需 sudo。

## 韩国服务器部署记录（2026-11-18）

2026-11-18 首次探测为 `Connection refused`；随后已通过 SSH 登录并完成部署。**北京时间 19:19 验收：公网主页和 `/api/dashboard` 均返回 HTTP 200**，页面标题为 `Weather99 — 浦东天气监控`，使用 80 端口，无需切换 5888。

实际服务器为 Ubuntu 24.04.4 / Python 3.12.3；源码位于 `/opt/weather99`。`weather99-web`、`weather99-paper` 和 Nginx 均运行，两个应用服务已启用开机启动。原有 sing-box、frps、EasyTier 保持运行。新建独立模拟账本，没有迁移开发机的账户历史；已安全配置现有和风签名凭据。服务器直连探测中 Gamma 连接被重置、CLOB 返回 HTTP 451，故网页可达不代表盘口数据完整；数据源错误会由采集程序单独记录。

## 服务器准备

脚本面向 **Ubuntu 24.04 / Debian 12 及以上、Python 3.11+、systemd、apt**。在服务器把本仓库及子模块放到 `/opt/weather99`；以下 `YOUR_REPOSITORY_URL` 必须换成自己的仓库地址：

```bash
sudo apt-get update
sudo apt-get install -y git
sudo git clone --recurse-submodules YOUR_REPOSITORY_URL /opt/weather99
cd /opt/weather99
sudo bash scripts/deploy-linux.sh 140.245.67.35
```

若 80 被其他服务占用，可改用 **5888**：

```bash
sudo bash scripts/deploy-linux.sh 140.245.67.35 5888
```

对应访问地址为 <http://140.245.67.35:5888/>；云防火墙、主机防火墙及后续排障命令中的公网端口同步改成 5888。本机上游仍为 8765。脚本不会自动改端口或停止占用 80 的其他应用；重跑指定新端口后，同一个 Weather99 Nginx 站点会切换到新端口。

也可上传源码到这个目录，但必须包含 `.git` 及可访问的子模块来源，脚本会执行 `git submodule update --init --recursive`。不要把 Windows 的 `.venv`、本机代理配置或凭据直接打包上传。初次部署不需要迁移 `runtime/`；如果需要保留已有模拟账户，先停止两端采集，再单独备份并迁移整个 `runtime/paper/`，避免复制正在写入的 SQLite 数据库。

脚本安装 Python 虚拟环境、项目依赖和 Nginx，创建专用 `weather99` 用户，配置两个开机自启服务：

- `weather99-web`：监听 `127.0.0.1:8765` 的只读网页。
- `weather99-paper`：持续模拟采集，状态与 SQLite 数据保留在 `/opt/weather99/runtime/paper-favorite/`（旧账本 `runtime/paper/` 保留不删）。

Nginx 在 80 端口接收指定 IP/域名的请求，转发到本机 8765，并把上游 Host 设为 `127.0.0.1:8765`，满足应用现有校验。无需开放公网 8765。网页成功返回不代表天气、盘口采集完整，须进一步查看网页中的数据时间与错误。

脚本会写入 `/etc/nginx/sites-available/weather99`、同名启用链接和两个 `weather99-*.service`，并重启 Nginx 及这两个服务；已有同名文件会被覆盖。已有 Nginx 站点保留，若另一个站点也配置相同 `server_name`，部署前先解决冲突。服务器源码及 `.venv` 必须允许 `weather99` 用户读取、目录遍历；`runtime/` 会递归移交给该用户。不要同时运行另一个采集进程使用相同账本。

## 凭据与网络

脚本只在 `/etc/weather99.env` 不存在时创建模板，权限为 `0600`；重跑保留已填凭据。修改方式：

```bash
sudoedit /etc/weather99.env
# 按需填写，实际内容不要加 export：
# QWEATHER_API_HOST=你的专属域名.qweatherapi.com
# QWEATHER_API_KEY=你的APIKey
# WEATHER99_PROXY_URL=http://服务器上可用的代理地址:端口
sudo systemctl restart weather99-paper
```

不需要代理时保留 `WEATHER99_PROXY_URL=`，明确直连，覆盖可能迁移来的 `runtime/network.json`。开发机的 `127.0.0.1:20808` 在远端代表服务器自身，不能直接复用。需要 JWT 时可在环境文件中设置 `QWEATHER_JWT`（勿同时设置 API Key），也可按 README 配置本地私钥自动签名；脚本已安装签名依赖。不要把凭据写进 Git。

## 放行端口与验收

在云控制台安全列表/安全组中允许入站 **TCP 80**。若主机使用 UFW，先确认 SSH 已被允许，再按现有防火墙策略添加 `sudo ufw allow 80/tcp`；脚本不修改防火墙。其他主机防火墙同样需放行。

服务器上检查：

```bash
sudo systemctl status weather99-web weather99-paper nginx --no-pager
sudo ss -lntp '( sport = :80 or sport = :8765 )'
curl --noproxy '*' -fsS http://127.0.0.1:8765/api/dashboard
curl --noproxy '*' -fsS -H 'Host: 140.245.67.35' http://127.0.0.1/api/dashboard
sudo -u weather99 /opt/weather99/.venv/bin/python -m weather99 paper status --human --run-dir /opt/weather99/runtime/paper
```

在另一台机器（例如本机 PowerShell）检查公网：

```powershell
curl.exe --noproxy "*" -v --connect-timeout 10 --max-time 20 http://140.245.67.35/
curl.exe --noproxy "*" -f http://140.245.67.35/api/dashboard
```

预期主页与 JSON 接口均返回 HTTP 200。脚本末尾只检查服务器本机的 Nginx 转发，公网可达性须由上述外部命令单独验收。

| 现象 | 优先检查 |
|---|---|
| 连接被拒绝 | `ss` 是否有 80 监听、Nginx 状态、IP 是否指向当前服务器、防火墙是否主动拒绝 |
| 连接超时 | 云安全组/安全列表、主机防火墙、路由 |
| Nginx 默认页面 | 请求 Host 是否与 `server_name` 一致、是否存在同名虚拟主机冲突 |
| HTTP 502 | `weather99-web` 是否运行、8765 是否可在本机访问 |
| HTTP 403 | 上游 Host 是否被设置成 `127.0.0.1:8765` |
| 页面打开但数据离线 | `weather99-paper` 日志、网络代理、和风配置及各数据源错误 |

```bash
sudo nginx -t
sudo journalctl -u weather99-web -u weather99-paper -n 100 --no-pager
sudo tail -n 80 /var/log/nginx/error.log
```

当前配置为 HTTP、无登录验证，访问者可读取网页展示的模拟账户与持仓。若这些数据不适合公开，应在云防火墙限制来源 IP；需要域名 HTTPS 或认证时再配置相应 Nginx 入口。

## 更新、停止和数据保留

更新前备份 `runtime/`、`/etc/weather99.env` 及相关服务/Nginx 配置。更新源码不会清空账本；不要删除 `runtime/` 来重置账户。

```bash
cd /opt/weather99
sudo systemctl stop weather99-paper weather99-web
# 在此备份 runtime/，再更新源码；这里沿用首次 sudo clone 的仓库所有者。
sudo git pull --ff-only
sudo bash scripts/deploy-linux.sh 140.245.67.35
```

仅停止并取消应用开机启动：`sudo systemctl disable --now weather99-paper weather99-web`。如需撤下 HTTP 入口，移除 `/etc/nginx/sites-enabled/weather99` 后先执行 `sudo nginx -t`，通过再 `sudo systemctl reload nginx`。保留源码、凭据与 `runtime/` 即可后续恢复。
