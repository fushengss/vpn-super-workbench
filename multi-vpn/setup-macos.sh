#!/bin/sh
set -eu

usage() {
    cat <<'TEXT'
用法：./multi-vpn/setup-macos.sh [--check]

在 macOS 当前用户下启动三个 VPN 客户端和本机管理后台。
--check  仅检查依赖、Docker 和本机部署状态。
TEXT
}

case "${1:-}" in
    -h|--help) usage; exit 0 ;;
    ''|--check) [ "$#" -le 1 ] || { usage >&2; exit 2; } ;;
    *) usage >&2; exit 2 ;;
esac

fail() { printf '%s\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = Darwin ] || fail '这个安装脚本需要 macOS。'
[ "$(id -u)" -ne 0 ] || fail '请在当前 macOS 用户的终端执行，无需 sudo。'

task_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
repo_dir=$(CDPATH= cd -- "$task_dir/.." && pwd -P)
cd "$repo_dir"
export PATH="$PATH:$HOME/.docker/bin:/Applications/Docker.app/Contents/Resources/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

python=$(command -v python3) || fail '请先安装 Python 3.9 或更新版本。'
"$python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' || fail '请先安装 Python 3.9 或更新版本。'
/usr/bin/ruby -ryaml -rjson -e 'JSON.generate(YAML.safe_load("ready: true", aliases: true))' >/dev/null 2>&1 || fail 'macOS 的 Ruby YAML/JSON 组件不可用。'
[ -x '/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo' ] ||
    [ -x '/Applications/Clash Verge.app/Contents/MacOS/verge-mihomo-alpha' ] ||
    fail '请先将 Clash Verge 安装到 /Applications，并打开一次。'

command -v docker >/dev/null || fail '找不到 Docker CLI。请先安装并启动 Docker Desktop。'
docker compose version >/dev/null 2>&1 || fail '找不到 Docker Compose 插件。请检查 Docker Desktop 安装。'
docker info >/dev/null 2>&1 || fail 'Docker 没有运行。请启动 Docker Desktop 后重试。'
docker_context=$(docker context show)
docker_endpoint=$(docker context inspect "$docker_context" --format '{{.Endpoints.docker.Host}}')
docker_host_override=
if [ -z "${DOCKER_CONTEXT:-}" ] && [ -n "${DOCKER_HOST:-}" ]; then
    docker_endpoint=$DOCKER_HOST
    docker_host_override=$DOCKER_HOST
fi
case "$docker_endpoint" in
    unix:///*) ;;
    *) fail '本机管理后台需要 Docker 的本地 Unix Socket。请先切换到本机的 Docker context。' ;;
esac

for service in easyconnect atrust easyconnect2; do
    container=multi-vpn-$service-1
    if docker container inspect "$container" >/dev/null 2>&1; then
        owner=$(docker container inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$container")
        [ "$owner" = "$repo_dir" ] || fail "容器 $container 已归另一套部署管理。请在原部署目录执行，或先处理旧部署。"
    fi
done

launch_agent() {
    "$python" - "$1" "$repo_dir" "$docker_context" "$docker_host_override" <<'PY'
import os
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

phase, repo_dir, docker_context, docker_host_override = sys.argv[1:]
repo = Path(repo_dir)
server = repo / "multi-vpn/admin/server.py"
label = "local.multi-vpn.admin"
domain = f"gui/{os.getuid()}"
service = f"{domain}/{label}"
home = Path.home()
plist = home / "Library/LaunchAgents" / f"{label}.plist"
logs = home / "Library/Logs/Multi VPN Admin"
port = 18100
address = f"http://127.0.0.1:{port}/"


def launch(*arguments):
    return subprocess.run(["/bin/launchctl", *arguments], capture_output=True, text=True)


if launch("print", domain).returncode != 0:
    sys.exit("请在登录 macOS 桌面后，从当前用户的终端运行安装脚本。")

installed = plist.exists()
running_job = launch("print", service).returncode == 0
if installed:
    try:
        with plist.open("rb") as handle:
            existing = plistlib.load(handle)
        args = existing["ProgramArguments"]
        same_install = existing["Label"] == label and len(args) >= 2 and Path(args[1]).resolve() == server
    except (KeyError, OSError, ValueError, TypeError, plistlib.InvalidFileException):
        same_install = False
    if not same_install:
        sys.exit("已存在另一套管理后台。请在原部署目录执行，或先处理旧的 LaunchAgent。")
elif running_job:
    sys.exit("已有同名后台在运行，但找不到它的 LaunchAgent 文件。")

if not running_job:
    try:
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", port))
    except OSError:
        sys.exit(f"本机管理端口 {port} 已被占用。请先关闭占用它的服务。")

if phase == "check":
    print("installed" if installed else "new")
    sys.exit(0)

if not installed:
    environment = {"PATH": os.environ["PATH"], "PYTHONDONTWRITEBYTECODE": "1"}
    if docker_host_override:
        environment["DOCKER_HOST"] = docker_host_override
    else:
        environment["DOCKER_CONTEXT"] = docker_context
    settings = {
        "Label": label,
        "ProgramArguments": [sys.executable, str(server), "--port", str(port)],
        "WorkingDirectory": repo_dir,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "EnvironmentVariables": environment,
        "StandardOutPath": str(logs / "server.log"),
        "StandardErrorPath": str(logs / "error.log"),
    }
    os.umask(0o077)
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    plist.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with plist.open("xb") as handle:
        plistlib.dump(settings, handle)

if not running_job:
    result = launch("bootstrap", domain, str(plist))
    if result.returncode:
        sys.exit(f"启动管理后台失败：{result.stderr.strip()}")

http = build_opener(ProxyHandler({}))
for _ in range(20):
    try:
        with http.open(address, timeout=1) as response:
            if response.status == 200:
                break
    except (URLError, TimeoutError):
        time.sleep(0.5)
else:
    sys.exit(f"管理后台启动后没有响应，请查看 {logs / 'error.log'}。")
PY
}

install_state=$(launch_agent check)
if [ "${1:-}" = --check ]; then
    printf '%s\n' '部署预检通过。'
    exit 0
fi

"$task_dir/vpn.sh" init
if [ "$install_state" = new ]; then
    "$task_dir/vpn.sh" up-clients
fi
launch_agent install

printf '\n管理后台：%s\n' 'http://127.0.0.1:18100/'
printf '在 Clash Verge 导入并选中：%s\n' "$task_dir/host-tun.yaml"
printf '%s\n' '在后台填写并保存所需 IP 分流，然后在 Clash Verge 开启 TUN。'
