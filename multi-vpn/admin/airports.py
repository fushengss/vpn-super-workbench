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
HEALTH_URL = "https://www.gstatic.com/generate_204"
NON_PROXY_TYPES = {"direct", "reject", "pass"}
PROXY_GROUP_EXCLUSIONS = "|".join(sorted(NON_PROXY_TYPES))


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


def gateway_rules(instances):
    rules = []
    for instance in instances:
        try:
            host = urlsplit(instance.get("gateway") or "").hostname
        except ValueError:
            continue
        if not host:
            continue
        try:
            address = ip_address(host)
        except ValueError:
            if re.fullmatch(r"[\w.-]+", host, flags=re.ASCII):
                rules.append(f"DOMAIN,{host},DIRECT")
            continue
        kind = "IP-CIDR" if address.version == 4 else "IP-CIDR6"
        rules.append(f"{kind},{ip_network(address)},DIRECT,no-resolve")
    rules.extend(f"IP-CIDR,{cidr},DIRECT,no-resolve" for cidr in LOCAL_NETWORKS)
    return list(dict.fromkeys(rules + DOCKER_DIRECT))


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
