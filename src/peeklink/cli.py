import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, metadata
from .cleanup import clean as clean_items, remove
from .config import config_path, default_config, load_config, save_config
from .publisher import publish
from .tailscale import InfrastructureError, inspect, make_url


class CliError(Exception):
    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="peeklink", description="Publish local HTML artifacts as private Tailscale previews.",
                                epilog="Examples: peeklink report.html --ttl 2h; peeklink report.html --name preview.html --json; peeklink list")
    p.add_argument("--version", action="version", version=f"peeklink {__version__}")
    sub = p.add_subparsers(dest="command")
    init = sub.add_parser("init", help="Initialize configuration and validate Tailscale Serve")
    init.add_argument("--port", type=int)
    init.add_argument("--mount-path")
    init.add_argument("--directory")
    sub.add_parser("list", help="List active previews").add_argument("--verbose", action="store_true")
    # Reuse the list parser to accept --json consistently.
    sub.choices["list"].add_argument("--json", action="store_true")
    url = sub.add_parser("url", help="Print the URL for an existing preview")
    url.add_argument("id")
    rm = sub.add_parser("remove", help="Remove one preview")
    rm.add_argument("id")
    clean = sub.add_parser("clean", help="Remove expired previews")
    clean.add_argument("--dry-run", action="store_true")
    clean.add_argument("--all", action="store_true", help="Remove all managed previews, including permanent ones")
    sub.add_parser("status", help="Check Tailscale Serve and preview status")
    config = sub.add_parser("config", help="Show or update configuration")
    config_sub = config.add_subparsers(dest="config_action", required=True)
    config_sub.add_parser("show")
    set_cmd = config_sub.add_parser("set")
    set_cmd.add_argument("key")
    set_cmd.add_argument("value")
    cleanup = sub.add_parser("cleanup", help="Manage automatic systemd cleanup")
    cleanup_sub = cleanup.add_subparsers(dest="cleanup_action", required=True)
    for action in ("install", "enable", "disable", "status"):
        cleanup_sub.add_parser(action)
    p.add_argument("file", nargs="?", help="HTML artifact to publish")
    p.add_argument("--ttl", help="Expiration such as 30m, 2h, or 7d")
    p.add_argument("--keep", action="store_true", help="Keep the preview until manually removed")
    p.add_argument("--name", help="Served filename (safe .html or .htm basename)")
    output = p.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="Return machine-readable JSON")
    output.add_argument("--url-only", action="store_true", help="Print only the preview URL")
    return p


def publish_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="peeklink", description="Publish a local HTML artifact as a private Tailscale preview.")
    p.add_argument("file")
    p.add_argument("--ttl")
    p.add_argument("--keep", action="store_true")
    p.add_argument("--name")
    output = p.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--url-only", action="store_true")
    p.set_defaults(command=None)
    return p


def _active(item: dict) -> bool:
    if item.get("permanent") or not item.get("expires_at"):
        return True
    try:
        return datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00")) > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def _expiration_text(result: dict) -> str:
    if result["permanent"] or not result["expires_at"]:
        return "Never"
    seconds = result.get("ttl_seconds") or 0
    if seconds >= 86400 and seconds % 86400 == 0:
        amount, unit = seconds // 86400, "day"
    elif seconds >= 3600 and seconds % 3600 == 0:
        amount, unit = seconds // 3600, "hour"
    else:
        amount, unit = max(1, seconds // 60), "minute"
    return f"In {amount} {unit}{'' if amount == 1 else 's'}"


def _data(config: dict) -> dict:
    with metadata.locked(config) as path:
        return metadata.read(path)


def _load_config() -> dict:
    try:
        return load_config()
    except ValueError as exc:
        raise CliError(str(exc), 3) from exc


def _systemd(action: str, interval: int):
    if not shutil.which("systemctl"):
        raise CliError("systemctl is unavailable; manual 'peeklink clean' remains available.", 3)
    if action == "install":
        executable = shutil.which("peeklink") or str(Path(sys.argv[0]).resolve())
        unit_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        service = f"[Unit]\nDescription=Remove expired PeekLink previews\n\n[Service]\nType=oneshot\nExecStart={executable} clean\n"
        (unit_dir / "peeklink-cleanup.service").write_text(service)
        timer = f"[Unit]\nDescription=Periodically remove expired PeekLink previews\n\n[Timer]\nOnBootSec=5min\nOnUnitActiveSec={interval}min\nUnit=peeklink-cleanup.service\n\n[Install]\nWantedBy=timers.target\n"
        (unit_dir / "peeklink-cleanup.timer").write_text(timer)
        try:
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            raise CliError(f"Could not reload user systemd units: {exc}", 3) from exc
        print(f"Installed user units in {unit_dir}. Run 'peeklink cleanup enable' to enable the timer.")
        return
    cmd = {"enable": ["enable", "--now", "peeklink-cleanup.timer"],
           "disable": ["disable", "--now", "peeklink-cleanup.timer"],
           "status": ["status", "peeklink-cleanup.timer"]}[action]
    try:
        result = subprocess.run(["systemctl", "--user", *cmd], text=True, capture_output=action != "status")
    except OSError as exc:
        raise CliError(f"Could not run systemctl --user: {exc}", 3) from exc
    if result.returncode:
        raise CliError(result.stderr.strip() or "User systemd command failed.", 3)
    if action == "status":
        print(result.stdout, end="")


def run(args) -> int:
    if not args.command and not args.file:
        raise CliError("Choose a command or provide an HTML file. See 'peeklink --help'.", 2)
    if args.command == "init":
        config = default_config()
        if config_path().exists():
            config = _load_config()
        for key in ("port", "mount_path", "published_directory"):
            value = getattr(args, {"published_directory": "directory"}.get(key, key))
            if value is not None:
                config[key] = value
        config["published_directory"] = str(Path(config["published_directory"]).expanduser().resolve())
        Path(config["published_directory"]).mkdir(parents=True, exist_ok=True)
        (Path(config["published_directory"]).parent / "staging").mkdir(parents=True, exist_ok=True)
        hostname, _ = inspect(config)
        config["hostname"] = "auto"
        save_config(config)
        with metadata.locked(config) as path:
            metadata.read(path)
            if not path.exists():
                metadata.write(path, {"schema_version": 1, "artifacts": {}})
        if config.get("verify_https"):
            from .tailscale import verify
            try:
                verify(f"https://{hostname}:{config['port']}{config['mount_path'].rstrip('/')}/")
            except Exception as exc:
                raise CliError(f"Tailscale Serve route was found, but HTTPS verification failed: {exc}", 3) from exc
        print(f"PeekLink initialized. Tailscale Serve is ready at https://{hostname}:{config['port']}{config['mount_path']}.")
        return 0
    if args.command == "cleanup":
        config = _load_config()
        _systemd(args.cleanup_action, config["cleanup_interval_minutes"])
        return 0
    config = _load_config()
    if args.command == "config":
        if args.config_action == "show":
            print(json.dumps(config, indent=2))
            return 0
        allowed = set(default_config()) - {"schema_version"}
        if args.key not in allowed:
            raise CliError(f"Unknown or immutable configuration key: {args.key}", 2)
        if args.key == "hostname":
            raise CliError("hostname is discovered automatically and cannot be set.", 2)
        value = args.value
        if args.key in {"port", "maximum_file_size_mb", "cleanup_interval_minutes"}:
            try:
                value = int(value)
            except ValueError as exc:
                raise CliError(f"{args.key} must be an integer.", 2) from exc
        elif args.key == "verify_https":
            if value.lower() not in {"true", "false"}:
                raise CliError("verify_https must be true or false.", 2)
            value = value.lower() == "true"
        elif args.key == "default_ttl":
            from .config import parse_ttl
            try:
                parse_ttl(value)
            except ValueError as exc:
                raise CliError(str(exc), 2) from exc
        config[args.key] = value
        save_config(config)
        print(f"Updated {args.key}. Tailscale Serve was not changed.")
        return 0
    if args.command == "clean":
        items = clean_items(config, args.dry_run, args.all)
        verb = "Would remove" if args.dry_run else "Removed"
        print(f"{verb} {len(items)} preview(s).")
        for item in items:
            print(f"{item['id']}  {item['filename']}")
        return 0
    if args.command == "remove":
        item = remove(config, args.id)
        print(f"Removed {item['id']} ({item['filename']}).")
        return 0
    if args.command in {"list", "url", "status"}:
        hostname, _ = inspect(config)
        artifacts = [item for item in _data(config)["artifacts"].values() if _active(item)]
        if args.command == "status":
            print(f"Tailscale Serve: ready ({hostname}:{config['port']}{config['mount_path']})")
            print(f"Active previews: {len(artifacts)}")
            return 0
        if args.command == "url":
            item = next((x for x in artifacts if x["id"] == args.id), None)
            if not item:
                raise CliError(f"Unknown or expired artifact ID: {args.id}", 1)
            print(make_url(config, hostname, item))
            return 0
        artifacts.sort(key=lambda item: item["created_at"], reverse=True)
        for item in artifacts:
            item["url"] = make_url(config, hostname, item)
        if args.json:
            print(json.dumps(artifacts, indent=2))
        elif not artifacts:
            print("No active previews.")
        else:
            for item in artifacts:
                print(f"{item['id']}  {item['filename']}  {item['url']}")
                if args.verbose:
                    print(f"  Size: {item['size_bytes']} bytes; expires: {item['expires_at'] or 'never'}; source: {item['source_path']}")
        return 0
    if args.file:
        if args.keep and args.ttl:
            raise CliError("--ttl and --keep cannot be used together.", 2)
        try:
            hostname, _ = inspect(config)
            result = publish(args.file, config, hostname, args.ttl, args.keep, args.name)
        except InfrastructureError as exc:
            raise CliError(str(exc), 3) from exc
        except ValueError as exc:
            raise CliError(str(exc), 2) from exc
        if args.json:
            print(json.dumps(result, indent=2))
        elif args.url_only:
            print(result["url"])
        else:
            print("✓ Artifact published successfully" if result["availability_verified"] else "✓ Artifact published; HTTPS verification failed")
            print(f"\nFile: {result['filename']}\nID: {result['id']}\nSize: {result['size_bytes'] / 1024:.0f} KB")
            print(f"Expires: {_expiration_text(result)}\n\nPreview URL:\n{result['url']}")
            for warning in result["warnings"]:
                print(f"Warning: {warning}", file=sys.stderr)
        return 0 if result["availability_verified"] else 4
    raise CliError("Choose a command or provide an HTML file. See 'peeklink --help'.", 2)


def main() -> None:
    argv = sys.argv[1:]
    commands = {"init", "list", "url", "remove", "clean", "status", "config", "cleanup"}
    if argv and argv[0] not in commands and argv[0] not in {"--help", "-h", "--version"}:
        args = publish_parser().parse_args(argv)
    else:
        args = parser().parse_args(argv)
    try:
        code = run(args)
    except CliError as exc:
        print(f"peeklink: {exc}", file=sys.stderr)
        code = exc.code
    except InfrastructureError as exc:
        print(f"peeklink: {exc}", file=sys.stderr)
        code = 3
    except (ValueError, OSError) as exc:
        print(f"peeklink: {exc}", file=sys.stderr)
        code = 1
    raise SystemExit(code)


if __name__ == "__main__":
    main()
