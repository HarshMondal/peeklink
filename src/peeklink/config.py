import json
import os
import tempfile
from pathlib import Path


def config_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "peeklink" / "config.json"


def default_config() -> dict:
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "artifact-preview"
    return {
        "schema_version": 1,
        "published_directory": str(data / "published"),
        "hostname": "auto",
        "port": 8443,
        "mount_path": "/artifacts",
        "default_ttl": "24h",
        "maximum_file_size_mb": 100,
        "cleanup_interval_minutes": 15,
        "verify_https": True,
    }


def load_config() -> dict:
    path = config_path()
    if not path.exists():
        raise ValueError(f"Configuration not found: {path}. Run 'peeklink init'.")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read configuration {path}: {exc}") from exc
    if not isinstance(config, dict) or config.get("schema_version") != 1:
        raise ValueError(f"Unsupported config schema in {path}; preserve it and inspect before upgrading.")
    merged = default_config()
    merged.update(config)
    validate_config(merged)
    merged["published_directory"] = str(Path(merged["published_directory"]).expanduser().resolve())
    return merged


def validate_config(config: dict) -> None:
    if not isinstance(config.get("published_directory"), str) or not config["published_directory"]:
        raise ValueError("published_directory must be a non-empty path.")
    if not isinstance(config.get("hostname"), str) or config["hostname"] != "auto":
        raise ValueError("hostname must be set to 'auto'.")
    if type(config.get("port")) is not int or not 1 <= config["port"] <= 65535:
        raise ValueError("Configuration port must be between 1 and 65535.")
    if type(config.get("maximum_file_size_mb")) is not int or config["maximum_file_size_mb"] < 1:
        raise ValueError("maximum_file_size_mb must be a positive integer.")
    if type(config.get("cleanup_interval_minutes")) is not int or config["cleanup_interval_minutes"] < 1:
        raise ValueError("cleanup_interval_minutes must be a positive integer.")
    mount_path = config.get("mount_path")
    if not isinstance(mount_path, str):
        raise ValueError("mount_path must be a string.")
    if not mount_path.startswith("/") or ".." in mount_path.split("/") or any(char in mount_path for char in "?#\\"):
        raise ValueError("Configuration mount_path must be an absolute safe path.")
    parse_ttl(config.get("default_ttl"))
    if not isinstance(config.get("verify_https"), bool):
        raise ValueError("verify_https must be true or false.")


def save_config(config: dict) -> None:
    validate_config(config)
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temp_name)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(json.dumps(config, indent=2) + "\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)


def parse_ttl(value: str) -> int:
    if not isinstance(value, str):
        raise ValueError("TTL must use a positive integer and unit: 30m, 2h, or 7d.")
    units = {"m": 60, "h": 3600, "d": 86400}
    try:
        amount, unit = int(value[:-1]), value[-1].lower()
        seconds = amount * units[unit]
    except (ValueError, KeyError, IndexError) as exc:
        raise ValueError("TTL must use a positive integer and unit: 30m, 2h, or 7d.") from exc
    if amount <= 0:
        raise ValueError("TTL must be greater than zero.")
    return seconds
