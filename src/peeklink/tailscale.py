import json
import shutil
import subprocess
import urllib.request
from pathlib import Path
from urllib.parse import quote


class InfrastructureError(Exception):
    pass


def command_json(*args) -> dict:
    if not shutil.which("tailscale"):
        raise InfrastructureError("Tailscale CLI is not installed.")
    try:
        result = subprocess.run(["tailscale", *args], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InfrastructureError(f"Could not run tailscale {' '.join(args)}: {exc}") from exc
    if result.returncode:
        raise InfrastructureError(result.stderr.strip() or f"tailscale {' '.join(args)} failed")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise InfrastructureError(f"Unexpected JSON from tailscale {' '.join(args)}") from exc


def inspect(config: dict) -> tuple[str, str]:
    status = command_json("status", "--json")
    if status.get("BackendState") != "Running" or not status.get("Self", {}).get("Online", True):
        raise InfrastructureError("Tailscale is not connected. Run 'tailscale status' and connect this device.")
    hostname = status.get("Self", {}).get("DNSName", "").rstrip(".")
    if not hostname:
        raise InfrastructureError("Could not discover this device's Tailscale DNS hostname.")
    serve = command_json("serve", "status", "--json")
    target_dir = str(Path(config["published_directory"]).expanduser().resolve())
    mount = config["mount_path"].rstrip("/") + "/"
    matches = []
    for endpoint, entry in serve.get("Web", {}).items():
        try:
            endpoint_port = int(endpoint.rsplit(":", 1)[1])
        except (ValueError, IndexError):
            continue
        for path, handler in entry.get("Handlers", {}).items():
            if endpoint_port == config["port"] and path.rstrip("/") + "/" == mount and handler.get("Path"):
                if str(Path(handler["Path"]).expanduser().resolve()) == target_dir:
                    matches.append((endpoint, path))
    if not matches:
        raise InfrastructureError(
            "No compatible tailnet Serve route found. Configure it with:\n"
            f"sudo tailscale serve --bg --https={config['port']} --set-path={config['mount_path']} "
            f"\"{target_dir}\"\nSee TAILSCALE_SETUP.md. PeekLink did not change Tailscale configuration."
        )
    if len(matches) > 1:
        raise InfrastructureError("Multiple matching Tailscale Serve routes found. Specify a unique port, mount path, or directory with 'peeklink init'.")
    try:
        funnel_status = subprocess.run(["tailscale", "funnel", "status"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InfrastructureError(f"Could not verify Funnel status: {exc}") from exc
    if funnel_status.returncode:
        raise InfrastructureError(f"Could not verify Funnel status: {funnel_status.stderr.strip()}")
    route_line = next((line for line in funnel_status.stdout.splitlines() if f":{config['port']}" in line), "")
    if route_line and "tailnet only" not in route_line.lower():
        raise InfrastructureError("This route appears publicly exposed through Tailscale Funnel; disable Funnel before publishing.")
    return hostname, matches[0][1]


def make_url(config: dict, hostname: str, artifact: dict) -> str:
    filename = quote(artifact["filename"], safe="")
    return f"https://{hostname}:{config['port']}{config['mount_path'].rstrip('/')}/{artifact['id']}/{filename}"


def verify(url: str) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, method="GET")
    with opener.open(request, timeout=8) as response:
        if response.status < 200 or response.status >= 300:
            raise OSError(f"HTTP status {response.status}")
