"""Disk usage of the bot's data, shown in the admin panel."""
import asyncio
import logging
import os
import re
import shutil
import time
from pathlib import Path

log = logging.getLogger("bot.storage")
MEDIA_RETENTION_DAYS = int(os.getenv("MEDIA_RETENTION_DAYS", "30") or 0)  # 0 = keep forever


def connection_dir(media_dir, cid: str | None) -> Path:
    """Per-connection folder: two users chatting with the same person must not overwrite each other's files."""
    return Path(media_dir) / re.sub(r"[^A-Za-z0-9_-]", "_", cid or "unknown")[:64]


def remove_user_files(paths: list[str], folders: list[Path]) -> int:
    """Files of a user who deletes their data, including ones the database does not know about."""
    removed = 0
    files = [Path(p) for p in paths] + [f for d in folders if d.is_dir() for f in d.rglob("*") if f.is_file()]
    for f in files:
        try:
            f.unlink()
            removed += 1
        except OSError:
            pass
    for d in folders:
        shutil.rmtree(d, ignore_errors=True)
    return removed


def _dir_size(path: Path) -> int:
    total = 0
    if path.is_file():
        return path.stat().st_size
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += (Path(root) / f).stat().st_size
            except OSError:
                pass
    return total


def human(n: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024 or unit == "ТБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ТБ"


def disk_report(db_path: str, media_dir: str, log_dir: str) -> dict:
    """Sizes of the bot's own data and of the disk it lives on (blocking: run in a thread)."""
    db = Path(db_path)
    sizes = {
        "db": sum(_dir_size(p) for p in db.parent.glob(db.name + "*") if p.is_file()),  # incl. -wal/-journal
        "media": _dir_size(Path(media_dir)) if Path(media_dir).exists() else 0,
        "logs": _dir_size(Path(log_dir)) if Path(log_dir).exists() else 0,
    }
    sizes["bot"] = sizes["db"] + sizes["media"] + sizes["logs"]
    du = shutil.disk_usage(db.parent if db.parent.exists() else Path("."))
    sizes.update(disk_total=du.total, disk_used=du.used, disk_free=du.free)
    quota_mb = int(os.getenv("DISK_QUOTA_MB", "0") or 0)  # limit of the hosting plan, if known
    if quota_mb:
        sizes["quota"] = quota_mb * 1024 * 1024
    return sizes


MB = 1024 * 1024


def disk_level(s: dict) -> tuple[int, int]:
    """(level, bytes left); level: 0 fine, 1 running out, 2 almost nothing left."""
    left, level = s["disk_free"], 0
    if left < 300 * MB:
        level = 2
    elif left < 1024 * MB:
        level = 1
    if s.get("quota"):  # the plan's limit is usually much smaller than the server's disk
        quota_left = max(0, s["quota"] - s["bot"])
        level = max(level, 2 if quota_left < s["quota"] * 0.03 else 1 if quota_left < s["quota"] * 0.10 else 0)
        left = min(left, quota_left)
    return level, left


def format_report(s: dict) -> str:
    lines = [
        f"💾 Данные бота: <b>{human(s['bot'])}</b> "
        f"(база {human(s['db'])}, медиа {human(s['media'])}, логи {human(s['logs'])})",
        f"🗄 Диск сервера: занято {human(s['disk_used'])} из {human(s['disk_total'])}, "
        f"свободно <b>{human(s['disk_free'])}</b>",
    ]
    if MEDIA_RETENTION_DAYS > 0:
        lines.append(f"🧹 Фото и видео хранятся {MEDIA_RETENTION_DAYS} дн., старше — удаляются автоматически")
    if s.get("quota"):
        left = max(0, s["quota"] - s["bot"])
        pct = 100 * s["bot"] / s["quota"]
        lines.append(f"📏 Лимит тарифа: {human(s['quota'])}, использовано {pct:.0f}%, осталось <b>{human(left)}</b>")
    return "\n".join(lines)


def _remove_old_files(paths: list[str], media_dir: str, cutoff: int) -> tuple[int, int]:
    """Delete the listed files plus any file in media_dir older than cutoff (orphans). Returns (files, bytes)."""
    removed = freed = 0
    for p in paths:
        try:
            size = os.path.getsize(p)
            os.remove(p)
            removed += 1
            freed += size
        except OSError:
            pass
    root = Path(media_dir)
    if root.exists():
        for dirpath, _, files in os.walk(root, topdown=False):
            for f in files:
                fp = Path(dirpath) / f
                try:
                    st = fp.stat()
                    if st.st_mtime < cutoff:
                        fp.unlink()
                        removed += 1
                        freed += st.st_size
                except OSError:
                    pass
            if Path(dirpath) != root:
                try:
                    os.rmdir(dirpath)  # only succeeds for empty folders
                except OSError:
                    pass
    return removed, freed


async def cleanup_media(db, media_dir: str | None = None, days: int | None = None, now: int | None = None):
    """Remove photos/videos older than the retention period. Message texts are kept."""
    days = MEDIA_RETENTION_DAYS if days is None else days
    if days <= 0:
        return 0, 0
    media_dir = media_dir or os.getenv("MEDIA_DIR", "data/media")
    cutoff = (now or int(time.time())) - days * 86400
    total_files = total_bytes = 0
    while True:
        rows = await db.old_media(cutoff)
        removed, freed = await asyncio.to_thread(
            _remove_old_files, [r["media_path"] for r in rows], media_dir, cutoff
        )
        total_files += removed
        total_bytes += freed
        if rows:
            await db.clear_media_paths(rows)
        if len(rows) < 5000:
            break
    if total_files:
        log.info("media cleanup: removed %s files, freed %s (older than %s days)", total_files, human(total_bytes), days)
    return total_files, total_bytes
