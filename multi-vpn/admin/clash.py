"""Edit the dedicated Clash Verge profile and reload its running Mihomo core."""

from copy import deepcopy
import http.client
import ipaddress
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import tempfile
import time

import airports


CLASH_DIR = Path.home() / "Library/Application Support/io.github.clash-verge-rev.clash-verge-rev"
CORE_DIR = Path("/Applications/Clash Verge.app/Contents/MacOS")
WORKSPACE_PROFILE = Path(__file__).resolve().parent.parent / "host-tun.yaml"
PROFILE_NAME = "host-tun.yaml"
DEFAULT_SOCKET = "/tmp/verge/verge-mihomo.sock"
LEGACY_NAMES = {
    "easyconnect": "VPN-EasyConnect",
    "easyconnect2": "VPN-EasyConnect2",
    "atrust": "VPN-aTrust",
}


class ClashError(Exception):
    pass


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def controller(config, endpoint, method="GET", payload=None):
    address = config.get("external-controller-unix") or DEFAULT_SOCKET
    conn = UnixConnection(address, 35 if method == "PUT" else 5)
    headers = {"Content-Type": "application/json"}
    if secret := config.get("secret"):
        headers["Authorization"] = f"Bearer {secret}"
    try:
        body = json.dumps(payload) if payload is not None else None
        conn.request(method, endpoint, body, headers)
        with conn.getresponse() as response:
            data = response.read()
            if not 200 <= response.status < 300:
                raise ClashError(f"Clash 控制接口返回 HTTP {response.status}。")
            return json.loads(data) if data else None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ClashError("无法连接 Clash Verge 的本机控制接口。") from exc
    finally:
        conn.close()


def _ruby(program, data):
    try:
        process = subprocess.run(
            ["/usr/bin/ruby", "-ryaml", "-rjson", "-e", program],
            input=data, capture_output=True, timeout=10, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClashError("无法处理 Clash Verge 的 YAML 配置。") from exc
    return process.stdout


def _decode(data):
    result = json.loads(_ruby("puts JSON.generate(YAML.safe_load(STDIN.read, aliases: true))", data))
    if not isinstance(result, dict):
        raise ClashError("Clash Verge 配置格式无效。")
    return result


def _encode(document):
    return _ruby("print JSON.parse(STDIN.read).to_yaml", json.dumps(document).encode())


def _profile():
    data = _decode((CLASH_DIR / "profiles.yaml").read_bytes())
    matches = [p for p in data.get("items", []) if p.get("type") == "local" and p.get("name") == PROFILE_NAME]
    selected = next((p for p in matches if p.get("uid") == data.get("current")), None)
    profile = selected or (matches[0] if matches else None)
    if profile is None:
        raise ClashError(f"Clash Verge 中找不到本地配置 {PROFILE_NAME}。")
    filename = profile.get("file")
    if not isinstance(filename, str) or filename in {"", ".", ".."} or Path(filename).name != filename:
        raise ClashError("Clash Verge 本地配置文件名无效。")
    return CLASH_DIR / "profiles" / filename, selected is not None


def _proxy_name(instance):
    return instance.get("proxyName") or LEGACY_NAMES.get(instance["id"], f"VPN-{instance['id']}")


def _cidr(value):
    try:
        return str(ipaddress.IPv4Network(value))
    except (TypeError, ValueError) as exc:
        raise ClashError(f"无效的 IPv4 地址或网段：{value}") from exc


def _rule_fields(rule):
    if not isinstance(rule, str):
        return ()
    fields = tuple(field.strip() for field in rule.split(","))
    if len(fields) >= 3 and fields[0].upper() == "IP-CIDR":
        try:
            return (_cidr(fields[1]), fields[2])
        except ClashError:
            pass
    return ()


def _extract(rules, names):
    result = []
    for rule in rules:
        fields = _rule_fields(rule)
        if fields and fields[1] in names:
            result.append({"cidr": fields[0], "instance": names[fields[1]]})
    return result


def _live_rules(config):
    data = controller(config, "/rules")
    return [f"IP-CIDR,{r['payload']},{r['proxy']}" for r in data.get("rules", []) if r.get("type") == "IPCIDR"]


def read(instances, subscriptions=None):
    """Return persistent VPN rules and the effective Clash mode and TUN state."""
    info = {"profile": PROFILE_NAME, "active": False, "mode": None, "tun": False, "detail": ""}
    result = {"clash": info, "rules": [], "nodeCounts": {}}
    subscriptions = subscriptions or airports.DIRECT_ONLY
    names = {_proxy_name(instance): instance["id"] for instance in instances}
    try:
        profile, selected = _profile()
        saved = _decode(profile.read_bytes())
        desired = _extract(saved.get("rules", []), names)
        result["rules"] = desired
        if not selected:
            info["detail"] = f"请在 Clash Verge 中选中 {PROFILE_NAME} 后修改分流。"
            return result
        config = _decode((CLASH_DIR / "clash-verge.yaml").read_bytes())
        live = controller(config, "/configs")
        info.update(active=True, mode=live.get("mode"), tun=bool(live.get("tun", {}).get("enable")))
        actual_rules = controller(config, "/rules").get("rules", [])
        effective = _extract([f"IP-CIDR,{r['payload']},{r['proxy']}" for r in actual_rules if r.get("type") == "IPCIDR"], names)
        routes = set(live.get("tun", {}).get("route-address") or [])
        selected_airport = airports.selected_entry(subscriptions)
        route_mismatch = bool(routes) if selected_airport else any(rule["cidr"] not in routes for rule in desired)
        if subscriptions["entries"]:
            result["nodeCounts"] = provider_counts(config, subscriptions)
        if info["mode"] != "rule" or not info["tun"] or not live.get("tun", {}).get("auto-route"):
            info["detail"] = "请在 Clash Verge 中启用规则模式、TUN 和自动路由。"
        elif desired != effective or route_mismatch:
            info["detail"] = "Clash 已加载的分流与保存的配置不同，可重新保存分流。"
        elif selected_airport and not any(r.get("type") == "Match" and r.get("proxy") == airports.group_name(selected_airport) for r in actual_rules):
            info["detail"] = "Clash 未应用所选机场，请重新保存分流。"
    except ClashError as exc:
        info["detail"] = str(exc)
    except (OSError, TypeError, ValueError, KeyError):
        info["detail"] = "无法读取 Clash Verge 配置或运行状态。"
    return result


def _normalize(instances, rules):
    if not isinstance(rules, list):
        raise ClashError("分流规则必须是列表。")
    ids = {instance["id"] for instance in instances}
    normalized = {}
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("instance"), str) or rule["instance"] not in ids:
            raise ClashError("每条分流规则都需要选择一个有效的 VPN 实例。")
        if not isinstance(rule.get("cidr"), str):
            raise ClashError("每条规则都需要填写 IPv4 地址或网段。")
        cidr = _cidr(rule["cidr"].strip())
        if cidr in normalized:
            raise ClashError(f"分流目标 {cidr} 重复。")
        normalized[cidr] = rule["instance"]
    return [
        {"cidr": cidr, "instance": instance}
        for cidr, instance in sorted(
            normalized.items(), key=lambda item: -ipaddress.IPv4Network(item[0]).prefixlen
        )
    ]


def _updated(document, instances, old_names, rules):
    result = deepcopy(document)
    names = {i["id"]: _proxy_name(i) for i in instances}
    managed_names = old_names | set(names.values())
    kept_rules = []
    old_routes = set()
    kept_routes = set()
    desired_routes = {rule["cidr"] for rule in rules}
    for rule in result.get("rules", []):
        fields = _rule_fields(rule)
        if fields and fields[1] in managed_names:
            old_routes.add(fields[0])
        else:
            if fields:
                kept_routes.add(fields[0])
            kept_rules.append(rule)
    if conflict := desired_routes & kept_routes:
        raise ClashError(f"Clash 配置中已存在相同网段的其他分流规则：{'、'.join(sorted(conflict))}。")
    result["rules"] = [
        f"IP-CIDR,{rule['cidr']},{names[rule['instance']]},no-resolve" for rule in rules
    ] + kept_rules
    tun = result.setdefault("tun", {})
    routes = [cidr for cidr in (tun.get("route-address") or []) if cidr not in old_routes - kept_routes]
    tun["route-address"] = list(dict.fromkeys(routes + [rule["cidr"] for rule in rules]))
    proxies = [p for p in (result.get("proxies") or []) if p.get("name") not in managed_names]
    proxies.extend(
        {"name": names[i["id"]], "type": "socks5", "server": "127.0.0.1", "port": i["socksPort"], "udp": False}
        for i in instances
    )
    result["proxies"] = proxies
    return result


def _mihomo():
    settings = _decode((CLASH_DIR / "verge.yaml").read_bytes())
    name = settings.get("clash_core") or "verge-mihomo"
    if name not in {"verge-mihomo", "verge-mihomo-alpha"} or not (CORE_DIR / name).is_file():
        raise ClashError("无法找到 Clash Verge 当前使用的 Mihomo 程序。")
    return CORE_DIR / name


def _temp_file(path, data, mode):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", suffix=".yaml", delete=False) as file:
            temp = Path(file.name)
            os.fchmod(file.fileno(), mode)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
    except OSError:
        if temp is not None:
            temp.unlink(missing_ok=True)
        raise
    return temp


def _check(core, path):
    try:
        subprocess.run([str(core), "-t", "-d", str(CLASH_DIR), "-f", str(path)],
                       check=True, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ClashError(f"Mihomo 未通过配置校验（{path.name}）。") from exc


def provider_counts(config, subscriptions):
    providers = controller(config, "/providers/proxies").get("providers", {})
    return {entry["id"]: sum(node.get("type", "").lower() not in airports.NON_PROXY_TYPES
                             for node in providers[airports.provider_name(entry)].get("proxies") or ())
            for entry in subscriptions["entries"] if airports.provider_name(entry) in providers}


def _seed_airports(subscriptions):
    for entry in subscriptions["entries"]:
        source = entry.get("profilePath")
        if not source:
            continue
        path = CLASH_DIR / airports.cache_path(entry)
        if path.exists():
            continue
        proxies = _decode(Path(source).read_bytes()).get("proxies") or []
        if not proxies:
            continue
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        snapshot = _temp_file(path, json.dumps({"proxies": proxies}, ensure_ascii=False).encode(), 0o600)
        try:
            os.replace(snapshot, path)
        finally:
            snapshot.unlink(missing_ok=True)


def _verify(config, instances, rules, subscriptions, required_provider):
    names = {_proxy_name(i): i["id"] for i in instances}
    if _extract(_live_rules(config), names) != rules:
        raise ClashError("Clash 已加载的分流规则与保存结果不一致。")
    live = controller(config, "/configs")
    tun = live.get("tun", {})
    routes = set(tun.get("route-address") or [])
    selection = airports.selected_entry(subscriptions)
    if selection and routes:
        raise ClashError("Clash 仍只接管 VPN 网段，当前机场出口没有生效。")
    if not selection and any(rule["cidr"] not in routes for rule in rules):
        raise ClashError("Clash 未加载所有目标网段的 TUN 路由。")
    live_proxies = controller(config, "/proxies").get("proxies", {})
    if any(live_proxies.get(name, {}).get("type") != "Socks5" for name in names):
        raise ClashError("Clash 未加载所有 VPN 代理节点。")
    if selection:
        active_rules = controller(config, "/rules").get("rules", [])
        if not any(r.get("type") == "Match" and r.get("proxy") == airports.group_name(selection) for r in active_rules):
            raise ClashError("Clash 未应用普通流量的机场出口。")
    if subscriptions["entries"]:
        expected = {entry["id"] for entry in subscriptions["entries"]}
        counts = provider_counts(config, subscriptions)
        if set(counts) != expected:
            raise ClashError("Clash 未加载全部订阅来源。")
        if required_provider:
            for _ in range(12):
                if counts.get(required_provider, 0):
                    break
                time.sleep(0.5)
                counts = provider_counts(config, subscriptions)
            else:
                raise ClashError("订阅没有返回可导入的节点。请检查链接是否有效，以及链接能否直连访问。")


def apply(instances, rules, previous_instances=None, *, subscriptions=None, required_provider=None):
    """Validate, persist and reload a complete VPN routing table, restoring on failure."""
    rules = _normalize(instances, rules)
    subscriptions = subscriptions or airports.DIRECT_ONLY
    old_names = {_proxy_name(i) for i in (previous_instances or instances)}
    try:
        profile, selected = _profile()
    except (OSError, TypeError, ValueError) as exc:
        raise ClashError("无法读取 Clash Verge 配置。") from exc
    if not selected:
        raise ClashError(f"请先在 Clash Verge 中选中 {PROFILE_NAME}。")
    domains = airports.gateway_domains(instances)

    def update(document):
        document = _updated(document, instances, old_names, rules)
        document = airports.overlay(document, subscriptions, instances)
        return airports.add_gateway_dns_exceptions(document, domains)

    def verify(config):
        _verify(config, instances, rules, subscriptions, required_provider)

    _write_configs(profile, update, subscriptions=subscriptions, verify=verify)
    return rules


def sync_gateway_dns(instances):
    domains = airports.gateway_domains(instances)
    if not domains:
        return
    try:
        profile, selected = _profile()
    except (FileNotFoundError, ClashError):
        return
    except OSError as exc:
        raise ClashError("无法读取 Clash Verge 配置。") from exc
    if selected:
        _write_configs(profile, lambda document: airports.add_gateway_dns_exceptions(document, domains))


def _write_configs(profile, update, *, subscriptions=None, verify=None):
    runtime = CLASH_DIR / "clash-verge.yaml"
    # The active generated file keeps Verge's merged preferences; the profile
    # supplies the same routes when the application regenerates that file.
    paths = [profile, runtime]
    if WORKSPACE_PROFILE.is_file():
        paths.append(WORKSPACE_PROFILE)
    before = {}
    after = {}
    tempfiles = {}
    replaced = []
    reload_attempted = False
    core = None
    try:
        if subscriptions is not None:
            _seed_airports(subscriptions)
        for path in paths:
            data = path.read_bytes()
            mode = stat.S_IMODE(path.stat().st_mode)
            before[path] = data, mode
            document = _decode(data)
            updated = update(document)
            if verify is None and updated == document:
                continue
            if core is None:
                core = _mihomo()
            after[path] = _encode(updated)
            if subscriptions and subscriptions["entries"]:
                mode &= 0o700
            tempfiles[path] = _temp_file(path, after[path], mode)
            _check(core, tempfiles[path])
        if not tempfiles:
            return
        config = _decode(before[runtime][0])
        controller(config, "/configs")
        if _profile() != (profile, True) or any(path.read_bytes() != before[path][0] for path in paths):
            raise ClashError("Clash 配置在保存期间发生了变化，请刷新页面后重试。")
        for path, temporary in tempfiles.items():
            os.replace(temporary, path)
            replaced.append(path)
        if runtime in replaced:
            reload_attempted = True
            controller(config, "/configs?force=true", "PUT", {"path": str(runtime)})
        if verify is not None:
            verify(config)
    except (OSError, TypeError, ValueError, ClashError) as exc:
        rollback_failed = False
        for path in reversed(replaced):
            try:
                if path.read_bytes() == after[path]:
                    restore = _temp_file(path, *before[path])
                    try:
                        os.replace(restore, path)
                    finally:
                        restore.unlink(missing_ok=True)
                else:
                    rollback_failed = True
            except OSError:
                rollback_failed = True
        if reload_attempted and not rollback_failed:
            try:
                controller(config, "/configs?force=true", "PUT", {"path": str(runtime)})
            except ClashError:
                rollback_failed = True
        if rollback_failed:
            raise ClashError("分流保存失败，部分配置未能恢复。请在 Clash Verge 中检查当前配置。") from exc
        if isinstance(exc, ClashError):
            raise
        raise ClashError("无法写入 Clash Verge 配置。") from exc
    finally:
        for temp in tempfiles.values():
            temp.unlink(missing_ok=True)
