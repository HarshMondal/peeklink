import os
import re
import shutil
import tempfile
import uuid
from datetime import timedelta
from pathlib import Path

from . import metadata
from .config import parse_ttl
from .tailscale import make_url, verify


def validate_source(source: str, config: dict) -> Path:
    path = Path(source).expanduser()
    try:
        path = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"File does not exist: {source}") from exc
    if not path.is_file() or not os.access(path, os.R_OK):
        raise ValueError(f"Not a readable regular file: {path}")
    if path.suffix.lower() not in {".html", ".htm"}:
        raise ValueError("Only .html and .htm files are supported.")
    if path.stat().st_size > config["maximum_file_size_mb"] * 1024 * 1024:
        raise ValueError(f"File exceeds the {config['maximum_file_size_mb']} MB limit.")
    return path


def _safe_name(name: str) -> str:
    if Path(name).name != name or name in {".", ".."} or any(ord(char) < 32 for char in name) or Path(name).suffix.lower() not in {".html", ".htm"}:
        raise ValueError("--name must be a safe basename ending in .html or .htm.")
    return name


def _safe_managed_path(root: Path, relative: str) -> Path:
    if root.is_symlink():
        raise ValueError("Published directory must not be a symlink.")
    candidate = Path(relative)
    if candidate.is_absolute() or ".." in candidate.parts or len(candidate.parts) != 2:
        raise ValueError("Unsafe published path in metadata; refusing filesystem operation.")
    target = root / candidate
    if target.parent.is_symlink() or target.is_symlink():
        raise ValueError("Unsafe symlink in published storage; refusing filesystem operation.")
    return target


def publish(source: str, config: dict, hostname: str, ttl: str | None, keep: bool, name: str | None) -> dict:
    original = validate_source(source, config)
    filename = _safe_name(name) if name else _safe_name(original.name)
    root = Path(config["published_directory"])
    if root.is_symlink():
        raise ValueError("Published directory must not be a symlink.")
    root.mkdir(parents=True, exist_ok=True)
    staging = root.parent / "staging"
    staging.mkdir(mode=0o700, parents=True, exist_ok=True)
    if staging.is_symlink():
        raise ValueError("Staging directory must not be a symlink.")
    os.chmod(staging, 0o700)
    size = original.stat().st_size
    now = metadata.utcnow()
    warnings = []
    try:
        html = original.read_text(encoding="utf-8", errors="ignore")
        if re.search(r"(?:src|href)\s*=\s*['\"](?!https?:|data:|#|//|mailto:)[^'\"]+['\"]", html, re.I):
            warnings.append("This HTML may reference local files that are not included in the preview.")
    except OSError:
        pass
    with metadata.locked(config) as meta_path:
        data = metadata.read(meta_path)
        for stale_id, stale in list(data["artifacts"].items()):
            if _expired(stale):
                stale_file = _safe_managed_path(root, stale["published_path"])
                stale_file.unlink(missing_ok=True)
                try:
                    stale_file.parent.rmdir()
                except OSError:
                    pass
                del data["artifacts"][stale_id]
        existing = next((item for item in data["artifacts"].values() if item.get("source_path") == str(original) and not _expired(item)), None)
        artifact_id = existing["id"] if existing else uuid.uuid4().hex[:12]
        while not existing and (artifact_id in data["artifacts"] or (root / artifact_id).exists()):
            artifact_id = uuid.uuid4().hex[:12]
        relative = f"{artifact_id}/{filename}"
        target = _safe_managed_path(root, relative)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f"{artifact_id}-", suffix=".tmp", dir=staging)
        os.close(fd)
        temp = Path(temp_name)
        fd, backup_name = tempfile.mkstemp(prefix=f"{artifact_id}-", suffix=".bak", dir=staging)
        os.close(fd)
        backup = Path(backup_name)
        if target.exists():
            shutil.copyfile(target, backup)
        else:
            backup.unlink()
        try:
            shutil.copyfile(original, temp)
            os.chmod(temp, 0o600)
            os.replace(temp, target)
        except OSError as exc:
            temp.unlink(missing_ok=True)
            raise ValueError(f"Could not publish file (check disk space and permissions): {exc}") from exc
        old_path = existing.get("published_path") if existing else None
        if existing:
            expires = None if keep else (now + timedelta(seconds=parse_ttl(ttl))) if ttl else (now + timedelta(seconds=existing["ttl_seconds"]) if existing.get("ttl_seconds") else None)
            permanent = keep or (existing.get("permanent", False) if not ttl else False)
            ttl_seconds = None if permanent else (parse_ttl(ttl) if ttl else existing.get("ttl_seconds"))
            created_at = existing["created_at"]
        else:
            ttl_seconds = None if keep else parse_ttl(ttl or config["default_ttl"])
            expires = None if keep else now + timedelta(seconds=ttl_seconds)
            permanent = keep
            created_at = metadata.iso(now)
        artifact = {
            "id": artifact_id, "filename": filename, "source_path": str(original),
            "published_path": relative, "size_bytes": size, "created_at": created_at,
            "updated_at": metadata.iso(now), "expires_at": metadata.iso(expires),
            "ttl_seconds": ttl_seconds, "permanent": permanent,
        }
        data["artifacts"][artifact_id] = artifact
        try:
            metadata.write(meta_path, data)
        except Exception:
            if backup.exists():
                os.replace(backup, target)
            else:
                target.unlink(missing_ok=True)
            raise
        backup.unlink(missing_ok=True)
        if old_path and old_path != relative:
            try:
                _safe_managed_path(root, old_path).unlink(missing_ok=True)
            except ValueError:
                pass
        url = make_url(config, hostname, artifact)
    available = True
    if config.get("verify_https", True):
        try:
            verify(url)
        except Exception as exc:
            available = False
            warnings.append(f"Published successfully, but HTTPS verification failed: {exc}")
    return {"success": True, "published": True, "id": artifact_id, "filename": filename, "url": url,
            "size_bytes": size, "expires_at": artifact["expires_at"], "permanent": permanent,
            "updated_existing": bool(existing), "availability_verified": available, "warnings": warnings}


def _expired(item: dict) -> bool:
    if item.get("permanent") or not item.get("expires_at"):
        return False
    from datetime import datetime, timezone
    try:
        return datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00")) <= datetime.now(timezone.utc)
    except (ValueError, TypeError):
        return True
