"""Store dashboard subscriptions and discover existing Clash Verge subscriptions."""

from copy import deepcopy
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
from urllib.parse import urlsplit

import clash


class SubscriptionError(ValueError):
    """A subscription operation failed without exposing its URL."""


DIRECT = "direct"
LOCAL_ID = re.compile(r"local-[0-9a-f]{12}\Z")
MAX_LOCAL = 32


def _name(name):
    if not isinstance(name, str):
        raise SubscriptionError("请输入订阅名称。")
    name = name.strip()
    if not 1 <= len(name) <= 60 or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise SubscriptionError("订阅名称需要 1 至 60 个字符，且不能包含换行等控制字符。")
    return name


def _url(value, *, public_only=False):
    if not isinstance(value, str):
        raise SubscriptionError("请输入 HTTP 或 HTTPS 订阅链接。")
    value = value.strip()
    if not 1 <= len(value) <= 4096 or any(
        ch.isspace() or ord(ch) < 32 or ord(ch) == 127 or ch == "\\" for ch in value
    ):
        raise SubscriptionError("订阅链接为空、过长或含无效字符。")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        if (
            parsed.scheme not in ("http", "https")
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
            or parsed.port == 0
        ):
            raise ValueError
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
            host = hostname.encode("idna").decode("ascii").lower().rstrip(".")
            label = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\Z")
            if len(host) > 253 or not all(label.fullmatch(part) for part in host.split(".")):
                raise ValueError
    except (UnicodeError, ValueError) as exc:
        raise SubscriptionError("订阅链接需要是完整的 HTTP 或 HTTPS 地址。请勿在地址中包含登录用户名或密码。") from exc
    if public_only:
        if address is None:
            private = "." not in host or host.endswith((".localhost", ".local", ".localdomain", ".internal", ".home.arpa"))
            private = private or not any(ch.isalpha() for ch in host.split(".")[-1])
        else:
            private = not address.is_global or address.is_multicast
        if private:
            raise SubscriptionError("订阅链接需要使用公共地址。")
    return value


def _url_key(value):
    parsed = urlsplit(value)
    return (parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80),
            parsed.path or "/", parsed.query)


class SubscriptionStore:
    def __init__(self, state_dir):
        self.path = Path(state_dir) / "subscriptions.json"

    def read(self):
        try:
            raw = json.loads(self.path.read_text())
            if (
                not isinstance(raw, dict)
                or not isinstance(raw.get("entries"), list)
                or not isinstance(raw.get("default"), str)
            ):
                raise ValueError
            entries = []
            seen = set()
            for entry in raw["entries"]:
                identifier = entry["id"]
                if not LOCAL_ID.fullmatch(identifier) or identifier in seen:
                    raise ValueError
                seen.add(identifier)
                entries.append({"id": identifier, "name": _name(entry["name"]),
                                "url": _url(entry["url"], public_only=True)})
            return {"entries": entries, "default": raw["default"]}
        except FileNotFoundError:
            return {"entries": [], "default": DIRECT}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise SubscriptionError("无法读取本机订阅设置。") from exc

    def _verge(self):
        try:
            profile_path = clash.CLASH_DIR / "profiles.yaml"
            settings = clash._decode(profile_path.read_bytes())
        except FileNotFoundError:
            return []
        except (OSError, ValueError, clash.ClashError) as exc:
            raise SubscriptionError("无法读取 Clash Verge 订阅列表。") from exc

        entries = []
        if not isinstance(settings.get("items"), list):
            return entries
        for profile in settings["items"]:
            if not isinstance(profile, dict) or profile.get("type") != "remote":
                continue
            uid = profile.get("uid")
            if not isinstance(uid, str):
                continue
            try:
                name = _name(profile.get("name") or "Clash Verge 订阅")
                url = _url(profile.get("url"))
            except SubscriptionError:
                continue
            identifier = "verge-" + hashlib.sha256(uid.encode()).hexdigest()[:12]
            entry = {"id": identifier, "name": name, "source": "verge", "url": url}
            filename = profile.get("file")
            if isinstance(filename, str) and Path(filename).name == filename:
                directory = (clash.CLASH_DIR / "profiles").resolve()
                try:
                    cached = (directory / filename).resolve(strict=True)
                    if cached.parent == directory and cached.is_file() and cached.suffix.lower() in (".yaml", ".yml"):
                        entry["profilePath"] = str(cached)
                except OSError:
                    pass
            entries.append(entry)
        return entries

    def snapshot(self, registry=None):
        registry = self.read() if registry is None else registry
        # Prefer an explicitly added source if its URL was also imported into Verge later.
        local = [{**entry, "source": "local"} for entry in registry["entries"]]
        seen = {_url_key(entry["url"]) for entry in local}
        verge = []
        for entry in self._verge():
            key = _url_key(entry["url"])
            if key in seen:
                continue
            seen.add(key)
            verge.append(entry)
        entries = verge + local
        default = registry["default"]
        if default not in {DIRECT, *(entry["id"] for entry in entries)}:
            default = DIRECT
        return {"entries": entries, "default": default}

    def public(self, snapshot=None):
        snapshot = self.snapshot() if snapshot is None else snapshot
        default = snapshot["default"]
        return {
            "subscriptions": [
                {"id": entry["id"], "name": entry["name"], "source": entry["source"],
                 "enabled": True, "default": entry["id"] == default}
                for entry in snapshot["entries"]
            ],
            "defaultSubscription": default,
        }

    def add(self, registry, name, url):
        name = _name(name)
        url = _url(url, public_only=True)
        if len(registry["entries"]) >= MAX_LOCAL:
            raise SubscriptionError(f"最多可在后台添加 {MAX_LOCAL} 个订阅。")
        for entry in self.snapshot(registry)["entries"]:
            if _url_key(url) == _url_key(entry["url"]):
                raise SubscriptionError("这个订阅链接已添加。")
        revised = deepcopy(registry)
        revised["entries"].append({"id": "local-" + secrets.token_hex(6), "name": name, "url": url})
        return revised

    def remove(self, registry, identifier):
        if not isinstance(identifier, str) or not LOCAL_ID.fullmatch(identifier):
            raise SubscriptionError("只能在后台移除从此页面添加的订阅。")
        revised = deepcopy(registry)
        revised["entries"] = [entry for entry in revised["entries"] if entry["id"] != identifier]
        if len(revised["entries"]) == len(registry["entries"]):
            raise SubscriptionError("找不到这个订阅。")
        if revised["default"] == identifier:
            revised["default"] = DIRECT
        return revised

    def select(self, registry, identifier):
        if not isinstance(identifier, str) or (
            identifier != DIRECT and not any(entry["id"] == identifier for entry in self.snapshot(registry)["entries"])
        ):
            raise SubscriptionError("选择的订阅不存在。")
        return {**deepcopy(registry), "default": identifier}

    def commit(self, registry):
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    json.dump(registry, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.replace(temporary, self.path)
                finally:
                    temporary.unlink(missing_ok=True)
        except OSError as exc:
            raise SubscriptionError("无法保存本机订阅设置。") from exc
