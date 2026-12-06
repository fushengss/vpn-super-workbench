# 多 VPN 使用方式

每个 VPN 使用独立容器、网络和数据卷。Mihomo 统一接收本机代理请求，按业务域名或目标网段选择对应 VPN。原来的 `docker-compose.yml` 仍是单 EasyConnect 示例；本方案使用独立的 `compose.multi-vpn.yml`。

## 部署到另一台 Mac

安装并启动 Docker Desktop，把 Clash Verge Rev 放到 `/Applications` 并启动一次。终端需要能运行 Python 3.9 或更新版本。部署目录会作为后台的工作目录，可以选一个固定位置，比如 `~/Projects/multi-vpn-macos`。

```sh
cd ~/Projects/multi-vpn-macos
bash multi-vpn/setup-macos.sh
```

脚本会为新机器生成远程桌面密码，构建并启动三个 VPN 容器，再把后台注册为当前用户的登录启动项。第一次构建需要下载镜像和容器里的 Chromium。安装完成后打开 [VPN 控制台](http://127.0.0.1:18100/)。

1. 在 Clash Verge 的订阅页导入 `multi-vpn/host-tun.yaml` 为本地配置，选中它，切到规则模式。保留名称 `host-tun.yaml`。
2. 在后台打开各实例的登录桌面，填写网关并登录。到 **IP 分流** 添加你的业务 IP 或网段，选实例并保存，再到 Clash Verge 开启 TUN。首次开启可能需要安装服务并授权。
3. 在后台 **订阅** 导入机场链接，选择并应用默认出口。后台也会识别这台 Mac 已有的 Clash Verge 订阅。

部署包使用空白分流模板，可以在新机器上按需设置。原机的 `.env`、登录数据卷、订阅链接和令牌不会随包迁移。每台机器都运行自己的 Docker 实例和后台。公司 VPN 是否允许同一账号同时登录多台设备，取决于网关策略。

安装和配置入口：[Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/)、[Clash Verge Rev](https://www.clashverge.dev/install.html)。

## 本机管理后台

后台运行在 `http://127.0.0.1:18100/`，需要 Docker 和 Clash Verge。手动启动可执行 `python3 multi-vpn/admin/server.py`。

- **实例**列表接入已有的 `easyconnect`、`atrust` 和 `easyconnect2`。新增实例会复用已安装的镜像，分配独立的本机端口、网络和数据卷。删除实例会移除对应分流规则并保留登录数据卷。
- **登录桌面**可以打开实例的 noVNC、查看桌面密码，以及在客户端中登录或退出。选中 `host-tun.yaml` 后，打开登录桌面或保存分流配置时，后台会把已登记的登录网关域名加入 Fake-IP 例外，避免 VPN 客户端连接网关时绕回自身隧道。页面根据已下发的隧道路由显示连接状态，业务可达性取决于 VPN 授权和目标端口。
- **IP 分流**接受 IPv4 地址和 CIDR，单个 IP 按 `/32` 保存。保存后会更新专用 `host-tun.yaml` 和运行中的 Clash，保持规则模式和 TUN。编辑时请在 Clash Verge 选中 `host-tun.yaml`。
- **机场订阅**读取 Clash Verge 已有订阅，也可粘贴新的 HTTP/HTTPS 节点订阅链接。每个来源拥有自己的节点组，节点前缀按来源区分，Mihomo 定期刷新。后台汇总节点并统一决定分流。已有订阅的原始配置仍可在 Clash Verge 中单独选用。
- **默认出口**决定没有命中 VPN IP 规则的流量走向。选直连时仅由 TUN 接管配置的 VPN 网段。选机场后，VPN IP 规则优先，中国大陆域名与 IP、本地网段和 VPN 登录网关直连，其他流量走已选机场。可在 Clash Verge 的代理页为各机场选择节点。

VPN 账号、密码和验证码仅在对应客户端输入。后台状态保存在 `~/Library/Application Support/Multi VPN Admin`。如果在后台以外重建了已有容器，请重新保存分流规则，让后台把当前网段的出口保护写入新容器。

## 启动与登录

在项目根目录执行：

```sh
./multi-vpn/vpn.sh init
./multi-vpn/vpn.sh up
./multi-vpn/vpn.sh status
```

`init` 只创建缺失的配置，不覆盖已有设置。首次启动会下载镜像，并给 VPN 容器安装 Chromium。VNC 密码由本机随机生成，保存在 `multi-vpn/.env`，每个 8 位；这是远程桌面密码，与 VPN 账号密码无关。该文件和实际分流配置已被 Git 忽略。

| 用途 | EasyConnect | aTrust | EasyConnect2 |
| --- | --- | --- | --- |
| 浏览器远程桌面 | http://127.0.0.1:18080 | http://127.0.0.1:18081 | http://127.0.0.1:18082 |
| VNC | 127.0.0.1:5901 | 127.0.0.1:5902 | 127.0.0.1:5903 |
| 独立 SOCKS5 | 127.0.0.1:1080 | 127.0.0.1:1081 | 127.0.0.1:1082 |
| 独立 HTTP 代理 | 127.0.0.1:8888 | 127.0.0.1:8889 | 127.0.0.1:8890 |

在各自远程桌面里填写对应 VPN 服务器并登录。当前机器的服务器地址记录在本地 `multi-vpn/login-servers.txt`（不进入 Git）。验证码、账号密码在界面内输入。

aTrust 的 SSO 网页应在其远程桌面内的 Chromium 打开。这样 `127.0.0.1:54631` 回调属于该容器，不会与宿主机的原生 aTrust 竞争。若客户端弹出登录链接，将它复制到同一远程桌面的 Chromium；`atrust://` 唤起也必须发生在容器内。具体服务端的登录、设备认证和客户端版本兼容性仍须实际登录验证。

EasyConnect 的网页登录同样使用其远程桌面内的 Chromium；需要时先在该浏览器访问 `https://127.0.0.1:54530` 并处理客户端的自签证书，再访问 VPN 登录服务器。回调端口不映射到宿主机。镜像默认 7.6.7；如果服务端要求其他版本，需要更换对应镜像。

## 第二个 EasyConnect 实例

`easyconnect2` 复用 EasyConnect 镜像，但使用独立网络、数据卷和端口。已有部署先执行 `init`，仅补充缺失的 `EC2_VNC_PASSWORD`，保留原密码。

```sh
./multi-vpn/vpn.sh init
./multi-vpn/vpn.sh up-client easyconnect2  # 单独启动，不重建其他 VPN；复用已有镜像
./multi-vpn/vpn.sh browser easyconnect2   # 仅在需要网页登录时运行
./multi-vpn/vpn.sh slim easyconnect2
./multi-vpn/vpn.sh headless easyconnect2  # 确认认证及内网访问成功后运行
```

桌面密码在本机 `.env` 的 `EC2_VNC_PASSWORD`。`browser`、`slim`、`headless`、`desktop`、`ui-status` 均支持 `easyconnect2`；不指定实例的批量命令包含它。尚未登录的新实例应先完成认证，再执行批量 `headless`。新增目标需要同时写入 Clash 的 `tun.route-address`、`rules` 和 `.env` 的 `EC2_VPN_SUBNETS`。

## 配置自动分流

编辑 `multi-vpn/config.yaml` 的 `rules`，将真实业务规则放到默认规则之前：

```yaml
rules:
  - DOMAIN-SUFFIX,ec-business.example,EasyConnect
  - DOMAIN-SUFFIX,atrust-business.example,aTrust
  - IP-CIDR,10.20.0.0/16,EasyConnect,no-resolve
  - IP-CIDR,10.30.0.0/16,aTrust,no-resolve
  # 保留模板中的其余默认规则
```

以上只是格式示例，不能当作真实规则。VPN 登录网关域名与内部业务域名是两回事。没有业务规则时，统一入口只会让普通互联网请求直连，未分配的私网 IP 会被拒绝；此时可使用各 VPN 的独立代理入口。

```sh
./multi-vpn/vpn.sh reload
```

命令先检查配置，通过后重启分流容器；VPN 容器保持运行。域名规则在 IP 规则之前匹配，SOCKS5 转发会把域名交给选中的 VPN 代理解析。使用命令行工具时用 `socks5h://`，避免先在本机解析内网域名。仅有 IP 规则时，应用提前解析出的地址才能按该网段匹配；私有 DNS 名称优先补充域名规则。

规则齐备后，macOS 系统设置 → 网络 → 当前网络 → 详细信息 → 代理，将 HTTP 和 HTTPS 代理都设为 `127.0.0.1:17890`，即可固定使用一个入口。终端程序通常需要自己设置：

```sh
export http_proxy=http://127.0.0.1:17890
export https_proxy=http://127.0.0.1:17890
export ALL_PROXY=socks5h://127.0.0.1:17890
```

本方案是应用代理，不是整个 macOS 的透明 VPN；不使用代理的程序、ICMP/ping 和 UDP 不会因此自动分流。如果两个 VPN 内有相同 IP，仅凭 IP 无法判断目标，需用不同业务域名，或为相应应用指定独立代理。若本机原来有代理配置，先记录原值；关闭本方案前恢复原值，避免应用继续指向已停止的代理。

## 降载（CPU/内存）

### macOS TUN：SSH 等应用免配代理

本机的 `multi-vpn/host-tun.yaml` 是供 macOS 上的 Clash Verge / Mihomo 使用的独立配置，不用于 Docker 内的 router。它只把指定业务网段路由到 Mac 的 TUN，再分别交给各 VPN 的本机 SOCKS5 入口。SSH、SCP、Git 和其他 TCP 应用无需配置代理。

```sh
./multi-vpn/vpn.sh up-clients
```

此命令只启动三个 VPN 容器。完成 VPN 认证后，在 Clash Verge 中导入并选中本地 `host-tun.yaml`。如果使用新生成的空白模板，先在后台填好业务网段，再开启 TUN。首次启用服务模式可能需要 macOS 管理员授权。此模式不需要系统 HTTP/HTTPS 代理，也不需要 Docker 的 router。如果旧 router 仍在运行，可用 `docker compose --env-file multi-vpn/.env -f compose.multi-vpn.yml stop router` 停止它。

本机曾验证原有 VPN 的 TUN 连接；新增实例仍需登录后验证实际业务访问。它是独立配置，不包含你其他 Clash 订阅的节点与规则；若要同时保留既有代理用途，应将 VPN 节点及网段规则合并进现有配置，保留原有 TUN/DNS 设置，而不是直接切换此配置。

这条链路目前仅按 TCP 使用，不提供 VPN 内网的 ICMP/ping 或 UDP 转发。直接连内网 IP 不依赖 DNS；内网域名另需配置 DNS。目标网段若与本地 LAN 重叠，需先处理路由冲突。停止容器前先关闭对应 TUN 配置，恢复业务网段路由。

### 登录后的后台模式

确认要处理的实例已经认证且内网可访问后执行：

```sh
./multi-vpn/vpn.sh headless              # 关闭所有实例的客户端前端、VNC/noVNC 和 Chromium
./multi-vpn/vpn.sh headless easyconnect  # 或只处理其中一边
./multi-vpn/vpn.sh ui-status             # 查看 background / desktop
```

VPN 后台、隧道及 SOCKS5/HTTP 代理继续运行，Clash TUN 不需要修改。后台模式下远程桌面的网页端口会关闭，这是预期行为。命令可以重复执行。

需要查看状态或重新认证时恢复界面，不重启容器。**EasyConnect 恢复界面会重新启动登录流程，可能需要重新认证；请先结束重要会话。aTrust 恢复界面保留后台进程。**

```sh
./multi-vpn/vpn.sh desktop
./multi-vpn/vpn.sh desktop atrust
./multi-vpn/vpn.sh browser atrust       # 必要时自动恢复桌面，然后打开浏览器
```

实现先暂停原来的前端监督进程，避免它在前端退出后清理 VPN 后台；随后仅终止前端和远程桌面相关进程。aTrust 恢复时单独启动前端；EasyConnect 测试中无法可靠地把新前端接回旧后台，因此恢复其原始监督循环，重新走正常登录流程。后台模式暂停了原脚本的自动重连逻辑；遇到认证到期、网络切换或后台故障，需要恢复桌面处理，必要时重启对应容器重新登录。无法保证跨网络切换或服务端强制认证仍保持连接。

每次容器重新启动仍先显示登录界面，不自动猜测登录是否完成（aTrust 未认证也可能已创建虚拟网卡）。确认登录成功后再执行 `headless`。首次切换命令可直接给正在运行的容器安装控制脚本，无需构建或中断现有 VPN 会话；Dockerfile 同样包含该脚本，后续重建不会丢失。

宿主机使用 TUN 时，`.env` 中的 `EC_VPN_SUBNETS`、`ATRUST_VPN_SUBNETS`、`EC2_VPN_SUBNETS` 应分别填写对应内网 CIDR，多个网段用空格分隔。启动时为这些目标添加出口保护，只允许从相应 VPN 隧道发出；隧道掉线则立即拒绝，防止流量绕回 Mac 的 TUN 并再次进入代理，形成连接循环和内存上涨。当前机器已配置这些变量；扩展其他网段时需同步更新，重建容器后生效。

### 仅关闭浏览器

默认只启动 VPN 客户端、远程桌面和代理，Chromium 保留安装但不自动启动。需要 SSO 时，只打开对应容器的浏览器，无需重启 VPN：

```sh
./multi-vpn/vpn.sh browser atrust
./multi-vpn/vpn.sh browser easyconnect
# 也可以提供登录链接：
./multi-vpn/vpn.sh browser atrust 'https://your-vpn.example/'
```

浏览器窗口显示在对应的远程桌面里。通过客户端调用的 HTTP/HTTPS 链接也会按需启动浏览器。认证完成且不再需要登录页后，可以直接关闭浏览器，或执行：

```sh
./multi-vpn/vpn.sh slim          # 关闭所有实例的 Chromium
./multi-vpn/vpn.sh slim atrust   # 只关闭 aTrust 的 Chromium
```

这些命令保留 VPN 客户端和代理进程；再次认证时使用 `browser` 命令。需要持续保留网页的认证流程，应保留对应浏览器。实际节省多少资源取决于登录页和客户端状态，目前没有登录后的前后对比数据。

镜像内的 Chromium 已有减少渲染进程等参数。Compose 保留每个 VPN 的 1536 MB 内存、2 CPU 上限，router 内存上限为 256 MB。上限用于限制峰值，不能代替减少后台工作；内存上限过低可能导致进程被 OOM 终止，因此先不继续压低。

配置修改后执行 `./multi-vpn/vpn.sh up` 生效；已有容器可能被重建，需重新登录。查看实际用量可执行 `docker stats --no-stream`。登录后不用远程桌面时，关闭本机的 noVNC 网页标签页，也能减少画面传输和渲染工作。仅安装的 Chromium 镜像文件占磁盘，未运行时不消耗浏览器进程的 CPU/内存。

## 维护与扩展

```sh
./multi-vpn/vpn.sh logs router
./multi-vpn/vpn.sh logs atrust
./multi-vpn/vpn.sh down
```

`down` 保留登录数据卷。以后增加 VPN：在 Compose 中增加一个客户端服务、独立网络和数据卷，分配不冲突的本机端口；把 router 接入新网络，在 `proxies` 加入该服务的 SOCKS5 地址，然后增加对应业务规则。容器启动不代表 VPN 已登录，验证内网连通性要等认证完成。

参考：[项目用法](https://github.com/docker-easyconnect/docker-easyconnect/blob/master/doc/usage.md)、[Mihomo SOCKS 配置](https://wiki.metacubex.one/en/config/proxies/socks/)、[Mihomo 分流规则](https://wiki.metacubex.one/en/config/rules/)。
