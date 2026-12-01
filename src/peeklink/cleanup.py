from datetime import datetime, timezone
from pathlib import Path

from . import metadata
from .publisher import _safe_managed_path


def expired(item: dict) -> bool:
    if item.get("permanent") or not item.get("expires_at"):
        return False
    try:
        return datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00")) <= datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return True


def clean(config: dict, dry_run: bool = False, all_items: bool = False) -> list[dict]:
    root = Path(config["published_directory"])
    with metadata.locked(config) as path:
        data = metadata.read(path)
        removed = []
        for artifact_id, item in list(data["artifacts"].items()):
            if not all_items and not expired(item):
                continue
            removed.append(item)
            if not dry_run:
                target = _safe_managed_path(root, item["published_path"])
                target.unlink(missing_ok=True)
                try:
                    target.parent.rmdir()
                except OSError:
                    pass
                del data["artifacts"][artifact_id]
        if removed and not dry_run:
            metadata.write(path, data)
    return removed


def remove(config: dict, artifact_id: str) -> dict:
    root = Path(config["published_directory"])
    with metadata.locked(config) as path:
        data = metadata.read(path)
        item = data["artifacts"].get(artifact_id)
        if not item:
            raise ValueError(f"Unknown artifact ID: {artifact_id}")
        target = _safe_managed_path(root, item["published_path"])
        target.unlink(missing_ok=True)
        try:
            target.parent.rmdir()
        except OSError:
            pass
        del data["artifacts"][artifact_id]
        metadata.write(path, data)
        return item
