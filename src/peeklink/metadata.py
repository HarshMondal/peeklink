import fcntl
import json
import os
import tempfile
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z") if value else None


def metadata_path(config: dict) -> Path:
    return Path(config["published_directory"]).parent / "metadata.json"


@contextmanager
def locked(config: dict):
    path = metadata_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / "metadata.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    with os.fdopen(descriptor, "a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield path


def read(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": 1, "artifacts": {}}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if value.get("schema_version") != 1 or not isinstance(value.get("artifacts"), dict):
            raise ValueError("unsupported schema or invalid artifacts map")
        required = {"id", "filename", "source_path", "published_path", "size_bytes", "created_at", "updated_at", "expires_at", "ttl_seconds", "permanent"}
        for artifact_id, item in value["artifacts"].items():
            if not isinstance(item, dict) or not required.issubset(item) or item.get("id") != artifact_id:
                raise ValueError(f"invalid artifact record {artifact_id!r}")
            relative = Path(item["published_path"])
            if relative.is_absolute() or relative.parts != (artifact_id, item["filename"]):
                raise ValueError(f"unsafe published path in artifact {artifact_id!r}")
            if not all(isinstance(item[field], str) and item[field] for field in ("filename", "source_path", "created_at", "updated_at")):
                raise ValueError(f"invalid text field in artifact {artifact_id!r}")
            if type(item["size_bytes"]) is not int or item["size_bytes"] < 0 or type(item["permanent"]) is not bool:
                raise ValueError(f"invalid size or retention flag in artifact {artifact_id!r}")
            if item["ttl_seconds"] is not None and (type(item["ttl_seconds"]) is not int or item["ttl_seconds"] <= 0):
                raise ValueError(f"invalid TTL in artifact {artifact_id!r}")
            for field in ("created_at", "updated_at", "expires_at"):
                stamp = item[field]
                if stamp is not None:
                    parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
                        raise ValueError(f"non-UTC timestamp in artifact {artifact_id!r}")
        return value
    except (OSError, json.JSONDecodeError, AttributeError, TypeError, ValueError) as exc:
        raise ValueError(f"Metadata is malformed at {path}; it was preserved. Repair or back it up before continuing: {exc}") from exc


def write(path: Path, data: dict) -> None:
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temp_name)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())
    os.replace(temporary, path)
