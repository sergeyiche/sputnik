"""Filesystem JSON trace cache for CMP-7.

A trace is one JSON file per assistant answer. The file is the source of truth;
``index.jsonl`` is a derived index that can be rebuilt with ``reindex``.

Layout::

    <root>/tenants/<tenant-slug>/<session-id>/<message-id>.json
    <root>/tenants/<tenant-slug>/<session-id>/<message-id>.audit.json
    <root>/index.jsonl
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

_SLUG = re.compile(r"^[a-z0-9-]+$")
_SESSION = re.compile(r"^[A-Za-z0-9-]+$")
_TRACE_SUFFIX = ".json"
_AUDIT_SUFFIX = ".audit.json"
INDEX_NAME = "index.jsonl"


class TraceCacheError(Exception):
    """Base error for the trace cache."""


class TraceCacheConflict(TraceCacheError):
    """A different trace already exists for the same message id."""


class TraceTooLarge(TraceCacheError):
    """Trace exceeds the emergency payload limit."""


@dataclass(frozen=True)
class TraceFile:
    path: Path
    relative_path: str
    sha256: str
    bytes: int
    created_at: str


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def enabled() -> bool:
    return _env_bool("ANSWER_TRACE_ENABLED", True) and _env_bool(
        "ANSWER_TRACE_CACHE_ENABLED", True
    )


def root() -> Path:
    raw = os.getenv("ANSWER_TRACE_CACHE_DIR", "./data/trace_cache").strip()
    return Path(raw).expanduser().resolve()


def max_bytes() -> int:
    try:
        return int(os.getenv("ANSWER_TRACE_MAX_BYTES", str(4 * 1024 * 1024)))
    except ValueError:
        return 4 * 1024 * 1024


def _check_slug(value: str) -> str:
    if not _SLUG.fullmatch(value or ""):
        raise TraceCacheError(f"Некорректный tenant slug: {value!r}")
    return value


def _check_session(value: str) -> str:
    if not _SESSION.fullmatch(value or "") or not 8 <= len(value) <= 64:
        raise TraceCacheError(f"Некорректный session id: {value!r}")
    return value


def _check_message_id(value: int) -> int:
    if not isinstance(value, int) or value <= 0:
        raise TraceCacheError(f"Некорректный message id: {value!r}")
    return value


def path_for(tenant_slug: str, session_id: str, message_id: int, *, audit: bool = False) -> Path:
    tenant = _check_slug(tenant_slug)
    session = _check_session(session_id)
    message = _check_message_id(int(message_id))
    base = (root() / "tenants" / tenant / session).resolve()
    if not base.is_relative_to(root()):
        raise TraceCacheError("Путь трейса вышел за пределы каталога кэша")
    name = f"{message}{_AUDIT_SUFFIX if audit else _TRACE_SUFFIX}"
    return base / name


def _json_bytes(payload: dict) -> bytes:
    return (
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _owner() -> tuple[int, int] | None:
    """Optional host uid/gid for local read-only agent access."""
    raw_uid = os.getenv("ANSWER_TRACE_CACHE_UID", "").strip()
    raw_gid = os.getenv("ANSWER_TRACE_CACHE_GID", "").strip()
    if not raw_uid or not raw_gid:
        return None
    try:
        return int(raw_uid), int(raw_gid)
    except ValueError:
        return None


def _chown(path: Path) -> None:
    owner = _owner()
    if owner is None:
        return
    try:
        os.chown(path, owner[0], owner[1])
    except OSError:
        pass


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    temp = Path(temp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _chown(path)
    finally:
        if temp.exists():
            temp.unlink(missing_ok=True)


def _index_path() -> Path:
    return root() / INDEX_NAME


def _index_lock() -> Path:
    return root() / ".index.lock"


def _trace_relative(path: Path) -> str:
    return path.resolve().relative_to(root()).as_posix()


def _read_trace(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise TraceCacheError(f"Трейс не является JSON-объектом: {path}")
    return data


def _index_line(trace: dict, path: Path, digest: str, size: int) -> dict:
    session = trace.get("session") or {}
    tenant = trace.get("tenant") or {}
    result = trace.get("result") or {}
    return {
        "schema_version": 1,
        "kind": "answer_trace_index",
        "trace_id": trace.get("trace_id"),
        "tenant": tenant.get("slug"),
        "tenant_id": tenant.get("id"),
        "session_id": session.get("id"),
        "message_id": session.get("message_id"),
        "created_at": trace.get("created_at"),
        "status": result.get("status"),
        "llm_called": result.get("llm_called"),
        "path": _trace_relative(path),
        "sha256": digest,
        "bytes": size,
    }


def _append_index(line: dict) -> None:
    payload = (json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    path = _index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = _index_lock()
    with lock.open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        with path.open("ab") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _chown(path)
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def write(trace: dict) -> TraceFile:
    """Write one trace atomically and append its index line.

    Raises:
        TraceTooLarge: payload is bigger than ANSWER_TRACE_MAX_BYTES.
        TraceCacheConflict: a different file already exists for this message.
    """
    if not enabled():
        raise TraceCacheError("Трассировка выключена")
    session = trace.get("session") or {}
    tenant = trace.get("tenant") or {}
    message_id = int(session.get("message_id") or 0)
    path = path_for(str(tenant.get("slug") or "legacy"), str(session.get("id") or ""), message_id)
    data = _json_bytes(trace)
    size = len(data)
    if size > max_bytes():
        raise TraceTooLarge(f"Трейс больше лимита: {size} > {max_bytes()}")
    digest = _digest(data)
    created = str(trace.get("created_at") or "")
    if path.exists():
        existing = path.read_bytes()
        if _digest(existing) == digest:
            return TraceFile(path, _trace_relative(path), digest, len(existing), created)
        raise TraceCacheConflict(f"Трейс уже существует с другим содержимым: {path}")
    _write_atomic(path, data)
    for directory in (root(), root() / "tenants", path.parent.parent, path.parent):
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        _chown(directory)
    _append_index(_index_line(trace, path, digest, size))
    return TraceFile(path, _trace_relative(path), digest, size, created)


def _resolve_message_file(message_id: int, *, audit: bool = False) -> Path | None:
    """Find a trace file by message id using index.jsonl, then a scan."""
    message = _check_message_id(int(message_id))
    suffix = _AUDIT_SUFFIX if audit else _TRACE_SUFFIX
    index = _index_path()
    if index.exists():
        try:
            with index.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if int(item.get("message_id") or 0) != message:
                        continue
                    rel = item.get("path")
                    if rel:
                        candidate = (root() / rel).resolve()
                        if candidate.is_relative_to(root()) and candidate.exists():
                            return candidate
        except OSError:
            pass
    for path in _iter_trace_files(audit=audit):
        if path.name == f"{message}{suffix}":
            return path
    return None


def _iter_trace_files(*, audit: bool = False) -> Iterable[Path]:
    tenants = root() / "tenants"
    if not tenants.exists():
        return []
    suffix = _AUDIT_SUFFIX if audit else _TRACE_SUFFIX
    paths = []
    for path in tenants.rglob(f"*{suffix}"):
        if not path.is_file():
            continue
        if not audit and path.name.endswith(_AUDIT_SUFFIX):
            continue
        if audit and not path.name.endswith(_AUDIT_SUFFIX):
            continue
        paths.append(path)
    return sorted(paths)


def get(
    tenant_slug: str | None = None,
    session_id: str | None = None,
    message_id: int | None = None,
) -> dict | None:
    if tenant_slug and session_id and message_id is not None:
        path = path_for(tenant_slug, session_id, int(message_id))
    elif message_id is not None:
        path = _resolve_message_file(int(message_id))
    else:
        raise TraceCacheError("Нужен message_id или tenant+session+message_id")
    if path is None or not path.exists():
        return None
    return _read_trace(path)


def info(message_id: int) -> TraceFile | None:
    path = _resolve_message_file(int(message_id))
    if path is None or not path.exists():
        return None
    data = path.read_bytes()
    trace = _read_trace(path)
    return TraceFile(
        path=path,
        relative_path=_trace_relative(path),
        sha256=_digest(data),
        bytes=len(data),
        created_at=str(trace.get("created_at") or ""),
    )


def available_ids(tenant_slug: str, session_id: str) -> set[int]:
    directory = root() / "tenants" / _check_slug(tenant_slug) / _check_session(session_id)
    if not directory.is_dir():
        return set()
    result: set[int] = set()
    for path in directory.iterdir():
        if not path.is_file() or not path.name.endswith(_TRACE_SUFFIX):
            continue
        if path.name.endswith(_AUDIT_SUFFIX):
            continue
        stem = path.name[: -len(_TRACE_SUFFIX)]
        if stem.isdigit():
            result.add(int(stem))
    return result


def verify(message_id: int) -> dict:
    path = _resolve_message_file(int(message_id))
    if path is None or not path.exists():
        raise TraceCacheError(f"Трейс не найден: message_id={message_id}")
    data = path.read_bytes()
    trace = json.loads(data.decode("utf-8"))
    required = {"schema_version", "kind", "trace_id", "session", "request", "result"}
    missing = sorted(required - set(trace))
    if missing:
        raise TraceCacheError(f"В трейсе нет обязательных полей: {missing}")
    if trace.get("kind") != "answer_trace":
        raise TraceCacheError(f"Неверный kind: {trace.get('kind')!r}")
    try:
        from jsonschema import validate

        schema_path = Path(__file__).with_name("trace_schema.json")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validate(trace, schema)
    except ImportError:
        pass
    except Exception as exc:
        raise TraceCacheError(f"Трейс не проходит JSON Schema: {exc}") from exc
    return {
        "ok": True,
        "message_id": message_id,
        "path": _trace_relative(path),
        "sha256": _digest(data),
        "bytes": len(data),
        "created_at": trace.get("created_at"),
        "status": (trace.get("result") or {}).get("status"),
    }


def _line_from_file(path: Path) -> dict | None:
    try:
        trace = _read_trace(path)
    except (OSError, ValueError, TraceCacheError):
        return None
    data = path.read_bytes()
    return _index_line(trace, path, _digest(data), len(data))


def reindex() -> int:
    """Rebuild index.jsonl from files. Returns the number of traces indexed."""
    root().mkdir(parents=True, exist_ok=True)
    lines: list[dict] = []
    for path in _iter_trace_files():
        line = _line_from_file(path)
        if line is not None:
            lines.append(line)
    lines.sort(key=lambda item: (item.get("created_at") or "", item.get("message_id") or 0))
    payload = "".join(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n" for item in lines)
    _write_atomic(_index_path(), payload.encode("utf-8"))
    return len(lines)


def list_traces(
    *,
    tenant: str | None = None,
    since: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[dict]:
    index = _index_path()
    items: list[dict] = []
    if index.exists():
        try:
            with index.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    items.append(item)
        except OSError:
            items = []
    if not items:
        items = [line for path in _iter_trace_files() if (line := _line_from_file(path))]
    if tenant:
        items = [item for item in items if item.get("tenant") == tenant]
    if since:
        items = [item for item in items if str(item.get("created_at") or "") >= since]
    if status:
        items = [item for item in items if item.get("status") == status]
    items.sort(key=lambda item: (item.get("created_at") or "", item.get("message_id") or 0), reverse=True)
    return items[: max(0, int(limit))]


def _parse_created_at(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def purge(days: int = 30, *, dry_run: bool = False) -> dict:
    """Delete traces older than ``days`` days, their audit sidecars and index lines."""
    cutoff = datetime.now(UTC) - timedelta(days=max(0, int(days)))
    result = {
        "cutoff": cutoff.isoformat(),
        "scanned": 0,
        "deleted_traces": 0,
        "deleted_sidecars": 0,
        "kept": 0,
        "errors": 0,
        "dry_run": bool(dry_run),
    }
    for path in list(_iter_trace_files()):
        result["scanned"] += 1
        try:
            trace = _read_trace(path)
            created = _parse_created_at(str(trace.get("created_at") or ""))
        except Exception:
            created = None
        if created is None:
            try:
                created = datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
            except OSError:
                result["errors"] += 1
                continue
        if created >= cutoff:
            result["kept"] += 1
            continue
        audit = path.with_name(path.name[: -len(_TRACE_SUFFIX)] + _AUDIT_SUFFIX)
        if not dry_run:
            try:
                path.unlink(missing_ok=True)
                result["deleted_traces"] += 1
            except OSError:
                result["errors"] += 1
            if audit.exists():
                try:
                    audit.unlink()
                    result["deleted_sidecars"] += 1
                except OSError:
                    result["errors"] += 1
        else:
            result["deleted_traces"] += 1
            if audit.exists():
                result["deleted_sidecars"] += 1
    # Orphan audit sidecars: remove only when their trace is gone and they are old.
    wanted = {path.with_name(path.name[: -len(_TRACE_SUFFIX)] + _AUDIT_SUFFIX) for path in _iter_trace_files()}
    for audit in _iter_trace_files(audit=True):
        if audit in wanted:
            continue
        try:
            mtime = datetime.fromtimestamp(audit.stat().st_mtime, tz=UTC)
        except OSError:
            result["errors"] += 1
            continue
        if mtime >= cutoff:
            continue
        if not dry_run:
            try:
                audit.unlink()
                result["deleted_sidecars"] += 1
            except OSError:
                result["errors"] += 1
        else:
            result["deleted_sidecars"] += 1
    if not dry_run:
        reindex()
    return result


def repair(message_id: int) -> dict:
    path = _resolve_message_file(int(message_id))
    if path is None or not path.exists():
        raise TraceCacheError(f"Трейс не найден: message_id={message_id}")
    trace = _read_trace(path)
    data = _json_bytes(trace)
    _write_atomic(path, data)
    reindex()
    return {"ok": True, "message_id": message_id, "path": _trace_relative(path), "bytes": len(data)}


def _print_json(value: Any) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="trace_cache", description="JSON trace cache (CMP-7)")
    sub = parser.add_subparsers(dest="command", required=True)

    get_p = sub.add_parser("get", help="прочитать трейс")
    get_p.add_argument("--message-id", type=int, required=True)
    get_p.add_argument("--tenant")
    get_p.add_argument("--session")
    get_p.add_argument("--pretty", action="store_true")

    info_p = sub.add_parser("info", help="метаданные файла")
    info_p.add_argument("--message-id", type=int, required=True)

    list_p = sub.add_parser("list", help="список трейсов")
    list_p.add_argument("--tenant")
    list_p.add_argument("--since")
    list_p.add_argument("--status")
    list_p.add_argument("--limit", type=int, default=50)

    verify_p = sub.add_parser("verify", help="проверить JSON и hash")
    verify_p.add_argument("--message-id", type=int, required=True)

    repair_p = sub.add_parser("repair", help="перезаписать файл канонически")
    repair_p.add_argument("--message-id", type=int, required=True)

    reindex_p = sub.add_parser("reindex", help="пересобрать index.jsonl")

    purge_p = sub.add_parser("purge", help="удалить старые трейсы")
    purge_p.add_argument("--days", type=int, default=30)
    purge_p.add_argument("--dry-run", action="store_true")

    args = parser.parse_args(argv)
    try:
        if args.command == "get":
            trace = get(args.tenant, args.session, args.message_id)
            if trace is None:
                print("Трейс не найден", file=sys.stderr)
                return 1
            _print_json(trace)
            return 0
        if args.command == "info":
            item = info(args.message_id)
            if item is None:
                print("Трейс не найден", file=sys.stderr)
                return 1
            _print_json(
                {
                    "message_id": args.message_id,
                    "path": item.relative_path,
                    "sha256": item.sha256,
                    "bytes": item.bytes,
                    "created_at": item.created_at,
                }
            )
            return 0
        if args.command == "list":
            _print_json(
                list_traces(
                    tenant=args.tenant,
                    since=args.since,
                    status=args.status,
                    limit=args.limit,
                )
            )
            return 0
        if args.command == "verify":
            _print_json(verify(args.message_id))
            return 0
        if args.command == "repair":
            _print_json(repair(args.message_id))
            return 0
        if args.command == "reindex":
            count = reindex()
            _print_json({"ok": True, "indexed": count, "path": str(_index_path())})
            return 0
        if args.command == "purge":
            _print_json(purge(args.days, dry_run=args.dry_run))
            return 0
    except TraceCacheError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
