"""Compose independently refreshed Mihomo node providers for the VPN profile."""

from copy import deepcopy
import hashlib
from ipaddress import ip_address, ip_network
import re
from urllib.parse import urlsplit


PREFIX = "vpn-admin-airport-"
GROUP_PREFIX = "机场 · "
DIRECT_ONLY = {"entries": [], "default": "direct"}
LOCAL_NETWORKS = ("10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16")
DOCKER_DIRECT = ["PROCESS-NAME,com.docker.backend,DIRECT", "PROCESS-NAME,vpnkit,DIRECT"]
MAINLAND_DIRECT = ("GEOSITE,CN,DIRECT", "GEOIP,CN,DIRECT")
HEALTH_URL = "https://www.gstatic.com/generate_204"
NON_PROXY_TYPES = {"direct", "reject", "pass"}
PROXY_GROUP_EXCLUSIONS = "|".join(sorted(NON_PROXY_TYPES))
# Setting an explicit filter replaces Mihomo's defaults for OS connectivity checks.
DEFAULT_FAKE_IP_FILTER = ("dns.msftnsci.com", "www.msftnsci.com", "www.msftconnecttest.com")


def provider_name(entry):
    return PREFIX + entry["id"]


def cache_path(entry):
    # A changed URL should not continue to use an older subscription's cache.
    digest = hashlib.sha256(entry["url"].encode()).hexdigest()[:12]
    return f"./proxy_providers/{provider_name(entry)}-{digest}.yaml"


def group_name(entry):
    name = re.sub(r"[,\r\n]", " ", entry["name"]).strip()[:60]
    return f"{GROUP_PREFIX}{name} [{entry['id']}]"


def selected_entry(subscriptions):
    return next((entry for entry in subscriptions["entries"] if entry["id"] == subscriptions["default"]), None)


def _gateways(instances):
    gateways = []
    for instance in instances:
        gateway = instance.get("gateway") or ""
        try:
            parsed = urlsplit(gateway if "://" in gateway else f"//{gateway}")
            host = (parsed.hostname or "").removesuffix(".")
        except ValueError:
            continue
        if not host:
            continue
        try:
            gateways.append(ip_address(host))
        except ValueError:
            try:
                host = host.encode("idna").decode("ascii").lower()
            except UnicodeError:
                continue
            if re.fullmatch(r"[\w-]+(?:\.[\w-]+)*", host, flags=re.ASCII):
                gateways.append(host)
    return list(dict.fromkeys(gateways))


def gateway_rules(instances):
    rules = []
    for host in _gateways(instances):
        if isinstance(host, str):
            rules.append(f"DOMAIN,{host},DIRECT")
            continue
        kind = "IP-CIDR" if host.version == 4 else "IP-CIDR6"
        rules.append(f"{kind},{ip_network(host)},DIRECT,no-resolve")
    rules.extend(f"IP-CIDR,{cidr},DIRECT,no-resolve" for cidr in LOCAL_NETWORKS)
    return list(dict.fromkeys(rules + DOCKER_DIRECT))


def gateway_domains(instances):
    return [host for host in _gateways(instances) if isinstance(host, str)]


def _fake_ip_whitelist_rules(config, patterns, fallback):
    """Keep Mihomo's domain wildcard matching when adding an ordered exception."""
    rules, domains = [], []
    for pattern in patterns:
        kind, _, names = pattern.partition(":")
        if kind.lower() in {"geosite", "rule-set"} and names:
            rules.extend(f"{kind.upper()},{name},fake-ip" for name in names.split(","))
        else:
            domains.append(pattern)
    # In whitelist mode Mihomo also matches fallback addresses when they can be
    # DNS labels. Other fallback transports have a port or URL in their address.
    for server in fallback:
        scheme, _, address = server.partition("://")
        if scheme == "rcode":
            domains.append(urlsplit(server).netloc)
        elif scheme == "dhcp" and re.fullmatch(r"[\w-]+", address, flags=re.ASCII) and address != "system":
            domains.append(address)
    if domains:
        providers = dict(config.get("rule-providers") or {})
        name = "vpn-admin-fake-ip-whitelist"
        while name in providers:
            name += "-"
        providers[name] = {"type": "inline", "behavior": "domain", "payload": domains}
        config["rule-providers"] = providers
        rules.append(f"RULE-SET,{name},fake-ip")
    return rules + ["MATCH,real-ip"]


def add_gateway_dns_exceptions(config, domains):
    if not domains:
        return config
    current = config.get("dns") or {}
    if current.get("enhanced-mode") not in (None, "fake-ip"):
        return config
    mode = current.get("fake-ip-filter-mode", "blacklist")
    filters = current.get("fake-ip-filter", DEFAULT_FAKE_IP_FILTER if mode != "rule" else ()) or ()
    result = dict(config)
    if mode == "blacklist":
        existing = {entry.lower().rstrip(".") for entry in filters}
        updated = list(filters) + [domain for domain in domains if domain not in existing]
    elif mode in {"rule", "whitelist"}:
        rules = filters
        if mode == "whitelist":
            fallback = current.get("fallback") or ()
            if not filters and not fallback:
                return config
            rules = _fake_ip_whitelist_rules(result, filters, fallback)
        exceptions = [f"DOMAIN,{domain},real-ip" for domain in domains]
        updated = exceptions + [rule for rule in rules if rule not in exceptions]
    else:
        return config
    result["dns"] = {**current, "fake-ip-filter": updated}
    if mode == "whitelist":
        result["dns"]["fake-ip-filter-mode"] = "rule"
    return result


def overlay(document, subscriptions, instances):
    """Preserve unrelated settings while replacing the dashboard's owned providers."""
    config = deepcopy(document)
    providers = dict(config.get("proxy-providers") or {})
    old_providers = {name for name in providers if name.startswith(PREFIX)}
    for name in old_providers:
        del providers[name]
    groups = list(config.get("proxy-groups") or [])
    old_groups = {group["name"] for group in groups if set(group.get("use") or ()) & old_providers}
    groups = [group for group in groups if group.get("name") not in old_groups]
    for entry in subscriptions["entries"]:
        provider = provider_name(entry)
        group = group_name(entry)
        providers[provider] = {
            "type": "http",
            "url": entry["url"],
            "path": cache_path(entry),
            "interval": 3600,
            "proxy": "DIRECT",
            "size-limit": 5 * 1024 * 1024,
            "header": {"User-Agent": ["Clash.Meta/1.19.25"]},
            "health-check": {"enable": True, "url": HEALTH_URL, "interval": 600, "lazy": True,
                             "expected-status": 204},
            "override": {"additional-prefix": f"[{entry['id']}] {entry['name']} · "},
        }
        automatic = f"{group} · 自动"
        groups.extend([
            {"name": automatic, "type": "url-test", "use": [provider], "empty-fallback": "REJECT",
             "exclude-type": PROXY_GROUP_EXCLUSIONS, "url": HEALTH_URL, "interval": 600, "lazy": True,
             "hidden": True},
            {"name": group, "type": "select", "use": [provider], "proxies": [automatic],
             "exclude-type": PROXY_GROUP_EXCLUSIONS, "default-selected": automatic, "empty-fallback": "REJECT"},
        ])
    if providers or "proxy-providers" in config:
        config["proxy-providers"] = providers
    if groups or "proxy-groups" in config:
        config["proxy-groups"] = groups

    selected = selected_entry(subscriptions)
    selected_rule = f"MATCH,{group_name(selected)}" if selected else None
    previous_matches = {f"MATCH,{name}" for name in old_groups}
    previous_selected = any(rule in previous_matches for rule in config.get("rules", []))
    bypass = gateway_rules(instances)
    if selected:
        bypass.extend(MAINLAND_DIRECT)
    kept = [rule for rule in config.get("rules", []) if rule not in bypass and rule not in previous_matches]
    match = next((index for index, rule in enumerate(kept) if isinstance(rule, str) and rule.upper().startswith("MATCH,")), len(kept))
    if selected:
        config["rules"] = kept[:match] + bypass + [selected_rule]
        if match < len(kept):
            config["rules"].extend(kept[match + 1:])
        # TUN's empty allowlist captures ordinary applications as well as VPN traffic.
        config.setdefault("tun", {}).pop("route-address", None)
    elif previous_selected and match == len(kept):
        config["rules"] = kept + ["MATCH,DIRECT"]
    else:
        config["rules"] = kept
    return config
