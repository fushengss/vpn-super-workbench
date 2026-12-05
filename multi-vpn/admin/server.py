#!/usr/bin/env python3
"""Local management UI for Docker VPN clients and their Clash Verge routes."""

import argparse
from collections import defaultdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import threading
from urllib.parse import urlsplit

import clash
from instances import InstanceError, InstanceManager
from subscriptions import SubscriptionStore


ROOT = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).resolve().with_name("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
}
INSTANCE_PATH = re.compile(r"/api/instances/([a-z0-9][a-z0-9-]{0,63})(?:/(desktop|actions))?\Z")
SUBSCRIPTION_PATH = re.compile(r"/api/subscriptions/(local-[0-9a-f]{12})\Z")
PROTECTED = tuple(map(ipaddress.ip_network, (
    "0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "198.18.0.0/30", "224.0.0.0/3",
)))


def validated_rules(raw_rules, instances):
    if not isinstance(raw_rules, list) or len(raw_rules) > 512:
        raise ValueError("请提交分流规则列表，最多 512 条。")
    ids = {instance["id"] for instance in instances}
    protected = list(PROTECTED)
    for instance in instances:
        try:
            host = urlsplit(instance.get("gateway") or "").hostname
            address = ipaddress.ip_address(host)
        except ValueError:
            continue
        if address.version == 4:
            protected.append(ipaddress.ip_network(address))

    rules = {}
    for raw in raw_rules:
        if not isinstance(raw, dict):
            raise ValueError("分流规则需要包含目标 IP 和 VPN 实例。")
        cidr, instance = raw.get("cidr"), raw.get("instance")
        if not isinstance(instance, str) or instance not in ids:
            raise ValueError("规则指向的 VPN 实例不存在。")
        if not isinstance(cidr, str) or len(cidr) > 32:
            raise ValueError("请输入 IPv4 地址或 CIDR。")
        try:
            network = ipaddress.IPv4Network(cidr.strip(), strict=True)
        except ValueError as error:
            raise ValueError(f"{cidr} 不是有效的 IPv4 地址或 CIDR。") from error
        if any(network.overlaps(address) for address in protected):
            raise ValueError(f"{network} 包含系统保留地址或 VPN 登录网关，不能分流。")
        if network in rules:
            raise ValueError(f"{network} 已有分流规则。")
        rules[network] = instance

    ordered = sorted(rules, key=lambda network: (-network.prefixlen, int(network.network_address)))
    return [{"cidr": str(network), "instance": rules[network]} for network in ordered]


def assignments(rules):
    result = defaultdict(list)
    for rule in rules:
        result[rule["instance"]].append(rule["cidr"])
    return dict(result)


class Admin:
    def __init__(self, state_dir):
        self.instances = InstanceManager(ROOT, state_dir)
        self.subscriptions = SubscriptionStore(state_dir)
        self.lock = threading.RLock()

    def desktop(self, identity, *, embedded=False):
        result = self.instances.desktop(identity, embedded=embedded)
        if embedded:
            try:
                clash.sync_gateway_dns(self.instances.list_instances())
            except (clash.ClashError, InstanceError) as error:
                result["dnsWarning"] = str(error)
        return result

    def state(self):
        instances = self.instances.list_instances()
        subscriptions = self.subscriptions.snapshot()
        live = clash.read(instances, subscriptions)
        counts = live.pop("nodeCounts")
        public = self.subscriptions.public(subscriptions)
        for entry in public["subscriptions"]:
            entry["nodeCount"] = counts.get(entry["id"])
            entry["enabled"] = bool(entry["nodeCount"])
        return {"instances": instances, **live, **public}

    def write_rules(self, raw_rules, *, state=None, excluding=None):
        state = self.state() if state is None else state
        previous_instances = state["instances"]
        instances = [item for item in previous_instances if item["id"] != excluding]
        rules = validated_rules(raw_rules, instances)
        previous = assignments(state["rules"])
        desired = assignments(rules)
        # Close off routes before the host can redirect packets to these clients.
        interim = {
            key: sorted(set(previous.get(key, ())) | set(desired.get(key, ())))
            for key in previous.keys() | desired.keys()
        }
        self.instances.set_route_guards(interim, previous=previous)
        try:
            clash.apply(instances, rules, previous_instances=previous_instances,
                        subscriptions=self.subscriptions.snapshot())
        except clash.ClashError:
            self.instances.set_route_guards(previous, previous=interim)
            raise
        self.instances.set_route_guards(desired, previous=interim)

    def change_subscription(self, action, data):
        registry = self.subscriptions.read()
        previous = self.subscriptions.snapshot(registry)
        required = None
        if action == "add":
            updated = self.subscriptions.add(registry, data.get("name"), data.get("url"))
            required = updated["entries"][-1]["id"]
        elif action == "remove":
            updated = self.subscriptions.remove(registry, data["id"])
        else:
            updated = self.subscriptions.select(registry, data.get("id"))
            if updated["default"] != "direct":
                required = updated["default"]
        subscriptions = self.subscriptions.snapshot(updated)
        instances = self.instances.list_instances()
        rules = clash.read(instances, previous)["rules"]
        clash.apply(instances, rules, subscriptions=subscriptions, required_provider=required)
        try:
            self.subscriptions.commit(updated)
        except ValueError:
            clash.apply(instances, rules, subscriptions=previous)
            raise

    def remove(self, instance_id):
        state = self.state()
        if not any(item["id"] == instance_id for item in state["instances"]):
            raise InstanceError("找不到这个 VPN 实例。")
        rules = state["rules"]
        retained = [rule for rule in rules if rule["instance"] != instance_id]
        updated_clash = retained != rules or state["clash"]["active"]
        if updated_clash:
            self.write_rules(retained, state=state, excluding=instance_id)
        try:
            self.instances.remove(instance_id)
        except InstanceError:
            if updated_clash:
                self.write_rules(rules)
            raise


class Handler(BaseHTTPRequestHandler):
    server_version = "MultiVPNAdmin"

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *_args):
        # Paths and bodies may refer to local services or authentication state.
        pass

    def reply(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; frame-src http://127.0.0.1:*; "
            "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
        )
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json_reply(self, status, data):
        self.reply(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if self.headers.get("Content-Type", "").split(";", 1)[0] != "application/json" or not 0 < length <= 65536:
            raise ValueError("请求需要包含 JSON 数据。")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise ValueError("请求数据格式不正确。")
        return data

    def dispatch(self):
        host = self.headers.get("Host", "")
        port = self.server.server_port
        if host not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            self.json_reply(HTTPStatus.FORBIDDEN, {"error": "请使用本机管理地址。"})
            return
        path = urlsplit(self.path).path
        method = self.command
        if method in {"GET", "HEAD"} and path in ASSETS:
            name, content_type = ASSETS[path]
            self.reply(HTTPStatus.OK, (STATIC / name).read_bytes(), content_type)
            return
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{host}":
            self.json_reply(HTTPStatus.FORBIDDEN, {"error": "已拒绝跨站请求。"})
            return
        if (method != "GET" or path.endswith("/desktop")) and self.headers.get("X-VPN-Admin") != "1":
            self.json_reply(HTTPStatus.FORBIDDEN, {"error": "请在管理页面执行此操作。"})
            return

        admin = self.server.admin
        match = INSTANCE_PATH.fullmatch(path)
        subscription_match = SUBSCRIPTION_PATH.fullmatch(path)
        with admin.lock:
            if method == "GET" and path == "/api/state":
                result = admin.state()
            elif method == "POST" and path == "/api/instances":
                data = self.read_json()
                fields = [data.get(key) for key in ("name", "kind", "gateway")]
                if not all(isinstance(field, str) for field in fields):
                    raise ValueError("请输入实例名称、客户端和登录网关。")
                admin.instances.add(*fields)
                result = admin.state()
            elif method == "PUT" and path == "/api/rules":
                admin.write_rules(self.read_json().get("rules"))
                result = admin.state()
            elif method == "POST" and path == "/api/subscriptions":
                admin.change_subscription("add", self.read_json())
                result = admin.state()
            elif method == "PUT" and path == "/api/subscriptions/default":
                admin.change_subscription("select", self.read_json())
                result = admin.state()
            elif method == "DELETE" and subscription_match:
                admin.change_subscription("remove", {"id": subscription_match[1]})
                result = admin.state()
            elif method in {"GET", "POST"} and match and match[2] == "desktop":
                result = admin.desktop(match[1], embedded=method == "POST")
            elif method == "POST" and match and match[2] == "actions":
                action = self.read_json().get("action")
                if action not in ("start", "stop", "desktop", "slim", "headless", "browser"):
                    raise ValueError("操作无效。")
                admin.instances.action(match[1], action)
                result = admin.state()
            elif method == "DELETE" and match and match[2] is None:
                admin.remove(match[1])
                result = admin.state()
            else:
                self.json_reply(HTTPStatus.NOT_FOUND, {"error": "此操作不存在。"})
                return
        self.json_reply(HTTPStatus.OK, result)

    def handle_request(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except clash.ClashError as error:
            self.json_reply(HTTPStatus.CONFLICT, {"error": str(error)})
        except (ValueError, InstanceError) as error:
            self.json_reply(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except Exception as error:
            print(f"VPN Admin request failed: {error!r}", file=sys.stderr, flush=True)
            self.json_reply(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "操作失败，请查看本机后台日志。"})

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = handle_request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18100)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / "Library/Application Support/Multi VPN Admin")
    args = parser.parse_args()
    os.umask(0o077)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.admin = Admin(args.state_dir)
        print(f"VPN Admin http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
