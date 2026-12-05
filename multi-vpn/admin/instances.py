"""Manage the existing Compose VPNs and additional isolated VPN containers."""

from concurrent.futures import ThreadPoolExecutor
from ipaddress import ip_network
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
from urllib.parse import urlsplit


class InstanceError(ValueError):
    """An operation failed in a way the dashboard can explain."""


BUILTINS = {
    "easyconnect": ("EasyConnect", "easyconnect", 0, "ec-net"),
    "atrust": ("aTrust", "atrust", 1, "atrust-net"),
    "easyconnect2": ("EasyConnect2", "easyconnect", 2, "ec2-net"),
}
IMAGES = {
    "easyconnect": "local/easyconnect-browser:multi-vpn",
    "atrust": "local/atrust-browser:multi-vpn",
}
PORTS = {"socks": (1080, 1080), "http": (8888, 8888), "vnc": (5901, 5901), "desktop": (18080, 8080)}
ADMIN_LABEL = "io.local.multi-vpn.instance"
GUARD_PATH = "/usr/local/bin/vpn-guard.sh"

# Exclude routes installed by the local tunnel address and aTrust's synthetic DNS pool.
SYNTHETIC_DNS = ip_network("198.18.0.0/15")


def _ports(slot):
    return {kind: base + slot for kind, (base, _) in PORTS.items()}


def _dashboard_guard(ranges):
    rules = "".join(f"-A VPN_ADMIN_GUARD -d {network} ! -o $VPN_TUN -j REJECT\n" for network in ranges)
    return f'''

# Managed by the local VPN dashboard. Restore only our chain, leaving VPN rules intact.
mkdir -p /run/multi-vpn-ui
(
    flock -x 8
    ECHACK_NOWARN=1 iptables-restore --noflush <<VPN_ADMIN_RULES
*filter
:VPN_ADMIN_GUARD - [0:0]
{rules}COMMIT
VPN_ADMIN_RULES
    if ! iptables -C OUTPUT -j VPN_ADMIN_GUARD 2>/dev/null; then
        iptables -I OUTPUT 1 -j VPN_ADMIN_GUARD
    fi
) 8>/run/multi-vpn-ui/guard.lock
'''


class InstanceManager:
    def __init__(self, repo_root, state_dir):
        self.root = Path(repo_root).resolve()
        self.helper = self.root / "multi-vpn"
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.registry = self.state_dir / "instances.json"
        self.guards = self.state_dir / "guards.json"

    @staticmethod
    def _read(path, default):
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return default
        except (OSError, ValueError) as exc:
            raise InstanceError(f"无法读取 VPN 状态文件 {path.name}") from exc

    def _write(self, path, value):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.state_dir, delete=False) as handle:
            temp = Path(handle.name)
            try:
                json.dump(value, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
                os.replace(temp, path)
            finally:
                temp.unlink(missing_ok=True)

    def _records(self):
        gateways = {}
        try:
            for line in (self.helper / "login-servers.txt").read_text().splitlines():
                name, _, address = line.partition(":")
                if name in {"EasyConnect", "EasyConnect2", "aTrust"}:
                    gateways[name] = address.strip()
        except FileNotFoundError:
            pass
        defaults = {
            identity: {"id": identity, "name": name, "kind": kind, "gateway": gateways.get(name, ""),
                       "container": f"multi-vpn-{identity}-1", "ports": _ports(slot),
                       "service": identity, "network": f"multi-vpn_{network}"}
            for identity, (name, kind, slot, network) in BUILTINS.items()
        }
        return self._read(self.registry, defaults)

    def _get(self, identity):
        record = self._records().get(identity)
        if record is None:
            raise InstanceError("找不到该 VPN 实例")
        return record

    def _docker(self, *args, timeout=20, env=None, check=True):
        try:
            proc = subprocess.run(["docker", *args], cwd=self.root, text=True, env=env,
                                  capture_output=True, timeout=timeout)
        except FileNotFoundError as exc:
            raise InstanceError("找不到 Docker CLI") from exc
        except subprocess.TimeoutExpired as exc:
            raise InstanceError("Docker 操作超时，请刷新状态后重试") from exc
        if check and proc.returncode:
            err = (proc.stderr or proc.stdout).strip()
            if env is not None and env.get("PASSWORD"):
                err = err.replace(env["PASSWORD"], "[已隐藏]")
            raise InstanceError(f"Docker 操作失败：{err[-800:] or proc.returncode}")
        return proc

    def _inspect(self, record):
        result = self._docker("container", "inspect", record["container"], check=False)
        if result.returncode:
            if "No such" in result.stderr:
                return None
            raise InstanceError(f"无法读取 Docker 实例：{result.stderr.strip()[-500:]}")
        info = json.loads(result.stdout)[0]
        labels = info["Config"].get("Labels") or {}
        expected_service = record.get("service")
        if expected_service:
            valid = (labels.get("com.docker.compose.project") == "multi-vpn"
                     and labels.get("com.docker.compose.service") == expected_service
                     and labels.get("com.docker.compose.project.working_dir") == str(self.root))
        else:
            valid = labels.get(ADMIN_LABEL) == record["id"]
        if not valid:
            raise InstanceError(f"容器 {record['container']} 不属于此管理后台")
        return info

    @staticmethod
    def _desktop_url(record, page="vnc.html"):
        return f"http://127.0.0.1:{record['ports']['desktop']}/{page}?autoconnect=true&resize=scale"

    def _recent_gateway(self, setting_line, fallback):
        try:
            value = json.loads(setting_line.partition(":")[2].strip().rstrip(","))
            if isinstance(value, str) and value.startswith('"'):
                value = json.loads(value)
            return self._gateway(value) or fallback
        except ValueError:
            return fallback

    def _snapshot(self, record):
        info = self._inspect(record)
        result = {key: record[key] for key in ("id", "name", "kind", "gateway")}
        result.update(desktopUrl=self._desktop_url(record), socksPort=record["ports"]["socks"],
                      status="absent" if info is None else "stopped", loginStatus="unknown",
                      hasDesktop=False, managed=not bool(record.get("service")))
        if not info or not info["State"].get("Running") or info["State"].get("Paused"):
            return result

        result["status"] = "running"
        device = "tun0" if record["kind"] == "easyconnect" else "utun7"
        proc = self._docker(
            "exec", record["container"], "sh", "-c",
            'if pgrep -x Xtigervnc >/dev/null; then echo desktop; else echo background; fi\n'
            'if [ "$1" = tun0 ] && [ -r /root/conf/setting_root.json ]; then\n'
            '    sed -n \'/^[[:space:]]*"lastVPNURL"[[:space:]]*:/p\' /root/conf/setting_root.json | head -n 1 | tr -d "\\n"\n'
            'fi\n'
            'echo\n'
            'if ip -o -4 addr show dev "$1" 2>/dev/null | grep -q " inet "; then\n'
            '    ip -j -4 route show table all dev "$1"\n'
            'else echo "[]"; fi', "vpn-status", device, timeout=6, check=False,
        )
        if proc.returncode:
            return result
        try:
            desktop, setting_line, routes_json = proc.stdout.split("\n", 2)
            routes = json.loads(routes_json)
            result["hasDesktop"] = desktop == "desktop"
            if setting_line:
                result["gateway"] = self._recent_gateway(setting_line, result["gateway"])
            routes = [ip_network(route.get("dst", "0.0.0.0/0").replace("default", "0.0.0.0/0"), strict=False)
                      for route in routes if route.get("protocol") != "kernel" and route.get("table") != "local"]
            result["loginStatus"] = ("connected" if any(not route.subnet_of(SYNTHETIC_DNS) for route in routes)
                                     else "disconnected")
        except (ValueError, TypeError):
            pass
        return result

    def list_instances(self):
        records = list(self._records().values())
        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(self._snapshot, records))

    @staticmethod
    def _gateway(value):
        if not isinstance(value, str) or len(value) > 512:
            raise InstanceError("请输入有效的 VPN 登录服务器地址")
        value = value.strip()
        if not value:
            return ""
        if "://" not in value:
            value = "https://" + value
        try:
            parsed = urlsplit(value)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None
                    or parsed.password is not None or parsed.port == 0
                    or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in value)):
                raise ValueError
        except ValueError as exc:
            raise InstanceError("登录服务器应是 http:// 或 https:// 地址，且不能包含凭据") from exc
        return value

    @staticmethod
    def _pick_ports(records):
        registered = {port for record in records.values() for port in record["ports"].values()}
        for slot in range(3, 128):
            ports = _ports(slot)
            if registered.intersection(ports.values()):
                continue
            listeners = []
            try:
                for port in ports.values():
                    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    listeners.append(listener)
                    listener.bind(("127.0.0.1", port))
                return ports
            except OSError:
                continue
            finally:
                for listener in listeners:
                    listener.close()
        raise InstanceError("没有可用的本机端口")

    def _compose(self, *args):
        return self._docker("compose", "--env-file", str(self.helper / ".env"),
                            "-f", str(self.root / "compose.multi-vpn.yml"), *args, timeout=45)

    def _create(self, record):
        if record.get("service"):
            self._compose("create", "--no-recreate", record["service"])
            return
        identity = record["id"]
        network = record["network"]
        existing = self._docker("network", "ls", "--filter", f"name=^{network}$", "--format", "{{.Name}}")
        if network not in existing.stdout.splitlines():
            self._docker("network", "create", "--label", f"{ADMIN_LABEL}={identity}", network)
        else:
            metadata = self._docker("network", "inspect", network)
            if (json.loads(metadata.stdout)[0].get("Labels") or {}).get(ADMIN_LABEL) != identity:
                raise InstanceError("新增实例的 Docker 网络名称已被占用")
        cmd = ["create", "--pull", "never", "--name", record["container"],
               "--label", f"{ADMIN_LABEL}={identity}", "--network", network,
               "--restart", "unless-stopped", "--device", "/dev/net/tun", "--cap-add", "NET_ADMIN",
               "--shm-size", "512m", "--memory", "1536m", "--cpus", "2",
               "--mount", f"type=volume,source={record['volume']},target=/root",
               "--env", "PASSWORD", "--env", "USE_NOVNC=1", "--env", "URLWIN=1", "--env", "CHROMIUM="]
        for kind, port in record["ports"].items():
            cmd += ["--publish", f"127.0.0.1:{port}:{PORTS[kind][1]}"]
        if record["kind"] == "easyconnect":
            cmd += ["--env", "DISABLE_PKG_VERSION_XML=1"]
        else:
            cmd += ["--sysctl", "net.ipv4.conf.default.route_localnet=1"]
        self._docker(*cmd, IMAGES[record["kind"]], env={**os.environ, "PASSWORD": record["password"]})

    def add(self, name, kind, gateway):
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 60:
            raise InstanceError("实例名称需要 1 至 60 个字符")
        if not isinstance(kind, str) or kind not in IMAGES:
            raise InstanceError("请选择 EasyConnect 或 aTrust")
        gateway = self._gateway(gateway)
        records = self._records()
        name = name.strip()
        if any(record["name"].casefold() == name.casefold() for record in records.values()):
            raise InstanceError("已有同名实例")
        self._docker("image", "inspect", IMAGES[kind])
        identity = "vpn-" + secrets.token_hex(5)
        record = {"id": identity, "name": name, "kind": kind, "gateway": gateway,
                  "container": f"multi-vpn-admin-{identity}", "network": f"multi-vpn-admin-{identity}",
                  "volume": f"multi-vpn-admin-{identity}", "ports": self._pick_ports(records),
                  "password": secrets.token_hex(4)}
        records[identity] = record
        self._write(self.registry, records)
        try:
            self.action(identity, "start")
        except InstanceError as exc:
            # Keep failed additions visible so the user can retry or explicitly remove them.
            raise InstanceError(f"已保存实例“{name}”，启动失败。{exc}") from exc
        return self._snapshot(record)

    def action(self, identity, action):
        record = self._get(identity)
        if action not in ("start", "stop", "desktop", "slim", "headless", "browser"):
            raise InstanceError("未知的 VPN 操作")
        info = self._inspect(record)
        running = info is not None and info["State"].get("Running")
        container = record["container"]
        if action == "start":
            if not running:
                if info is None:
                    self._create(record)
                    info = self._inspect(record)
                ranges = self._read(self.guards, {}).get(identity, [])
                if ranges:
                    self._validate_attached_networks(info, ranges)
                    self._install_guard(record, info, ranges)
                self._docker("start", container, timeout=35)
            return
        if action == "stop":
            if running:
                self._docker("stop", container, timeout=40)
            return
        if not running:
            raise InstanceError("请先启动该实例")
        if action == "slim":
            self._docker("exec", container, "sh", "-c", 'pkill -TERM -x chromium || [ "$?" -eq 1 ]')
            return
        if action == "headless" and self._snapshot(record)["loginStatus"] != "connected":
            raise InstanceError("尚未检测到业务隧道路由，请先在桌面登录")
        self._docker("cp", str(self.helper / "vpn-ui.sh"), f"{container}:/usr/local/bin/vpn-ui.sh")
        self._docker("exec", container, "bash", "/usr/local/bin/vpn-ui.sh", "off" if action == "headless" else "on")
        if action == "browser":
            gateway = self._snapshot(record)["gateway"]
            self._docker("exec", "-d", "-e", "DISPLAY=:1", container, "chromium", "--no-sandbox",
                         "--new-window", gateway or "about:blank")

    def remove(self, identity):
        record = self._get(identity)
        info = self._inspect(record)
        if info:
            if info["State"].get("Running"):
                self._docker("stop", record["container"], timeout=40)
            self._docker("rm", record["container"])
        if not record.get("service"):
            network = self._docker("network", "inspect", record["network"], check=False)
            if not network.returncode and (json.loads(network.stdout)[0].get("Labels") or {}).get(ADMIN_LABEL) == identity:
                self._docker("network", "rm", record["network"], check=False)
        records = self._records()
        del records[identity]
        self._write(self.registry, records)
        ranges = self._read(self.guards, {})
        if identity in ranges:
            del ranges[identity]
            self._write(self.guards, ranges)

    def desktop(self, identity, *, embedded=False):
        record = self._get(identity)
        if not self._snapshot(record)["hasDesktop"]:
            raise InstanceError("登录桌面尚未就绪，请先启动或恢复桌面")
        info = self._inspect(record)
        if not info:
            raise InstanceError("登录桌面已停止")
        password = next((entry.partition("=")[2] for entry in info["Config"]["Env"]
                         if entry.startswith("PASSWORD=")), "")
        result = {"url": self._desktop_url(record), "password": password}
        if embedded and self._prepare_embedded_desktop(info["Id"]):
            result["frameUrl"] = self._desktop_url(record, "workbench-vnc.html")
        return result

    def _prepare_embedded_desktop(self, container):
        paste_script = (self.helper / "admin/desktop-paste.js").read_text(encoding="utf-8")
        # Publish a separate entry point so existing containers keep their original noVNC page.
        installed = self._docker("exec", container, "sh", "-ec", r'''
cd /usr/local/share/novnc
test -f app/ui.js
grep -q '</head>' vnc.html
if [ -f app/workbench-paste.js ] && [ vnc.html -ot workbench-vnc.html ] &&
   [ "$(cat app/workbench-paste.js)" = "$1" ]; then
    exit 0
fi
asset=$(mktemp ./app/.workbench-paste.XXXXXX)
trap 'rm -f "$asset" "${page:-}"' EXIT
page=$(mktemp ./.workbench-vnc.XXXXXX)
printf '%s\n' "$1" > "$asset"
sed 's@</head>@<script type="module" src="./app/workbench-paste.js"></script></head>@' vnc.html > "$page"
chmod 644 "$asset" "$page"
mv -f "$asset" app/workbench-paste.js
mv -f "$page" workbench-vnc.html
''', "workbench-paste", paste_script.rstrip("\n"), check=False, timeout=8)
        return installed.returncode == 0

    def _validate_attached_networks(self, info, ranges):
        if info is None or not ranges:
            return
        attached = (info.get("NetworkSettings") or {}).get("Networks") or {}
        if not attached:
            return
        networks = self._docker("network", "inspect", *attached)
        for net in json.loads(networks.stdout):
            for config in net["IPAM"].get("Config") or []:
                if not config.get("Subnet"):
                    continue
                subnet = ip_network(config["Subnet"])
                for destination in ranges:
                    if ip_network(destination).overlaps(subnet):
                        raise InstanceError(f"目标 {destination} 与 VPN 容器的 Docker 网络 {subnet} 重叠")

    def _install_guard(self, record, info, ranges):
        if info is None:
            return
        container = record["container"]
        baseline = (self.helper / "vpn-guard.sh").read_text()
        with tempfile.TemporaryDirectory(dir=self.state_dir) as tempdir:
            script = Path(tempdir) / "vpn-guard.sh"
            script.write_text(baseline + _dashboard_guard(ranges))
            script.chmod(0o755)
            self._docker("cp", str(script), f"{container}:{GUARD_PATH}")
        if info["State"].get("Running"):
            self._docker("exec", container, "bash", GUARD_PATH)

    def set_route_guards(self, assignments, previous=None):
        """Install the requested IPv4 fail-closed ranges and retain original env guards."""
        records = self._records()
        saved = self._read(self.guards, {})
        previous = saved if previous is None else previous
        try:
            requested = {identity: sorted({str(ip_network(addr, strict=False)) for addr in ranges})
                         for identity, ranges in assignments.items() if ranges and identity in records}
            if any(ip_network(cidr).version != 4 for ranges in requested.values() for cidr in ranges):
                raise ValueError
        except ValueError as exc:
            raise InstanceError("VPN 出口保护只支持有效的 IPv4 网段") from exc
        targets = [identity for identity in records if identity in requested or identity in saved or identity in previous]
        snapshots = {identity: self._inspect(records[identity]) for identity in targets}
        for identity, info in snapshots.items():
            self._validate_attached_networks(info, requested.get(identity, []))
        applied = []
        try:
            for identity, info in snapshots.items():
                applied.append(identity)
                self._install_guard(records[identity], info, requested.get(identity, []))
            self._write(self.guards, requested)
        except (InstanceError, OSError) as exc:
            rollback_errors = []
            for identity in reversed(applied):
                try:
                    self._install_guard(records[identity], snapshots[identity], saved.get(identity, previous.get(identity, [])))
                except (InstanceError, OSError) as rollback_error:
                    rollback_errors.append(str(rollback_error))
            if rollback_errors:
                raise InstanceError(f"VPN 出口保护更新失败，部分实例恢复失败：{'；'.join(rollback_errors)}") from exc
            raise
