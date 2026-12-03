"""Disk usage of the bot's data, shown in the admin panel."""
import os
import shutil
from pathlib import Path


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


def format_report(s: dict) -> str:
    lines = [
        f"💾 Данные бота: <b>{human(s['bot'])}</b> "
        f"(база {human(s['db'])}, медиа {human(s['media'])}, логи {human(s['logs'])})",
        f"🗄 Диск сервера: занято {human(s['disk_used'])} из {human(s['disk_total'])}, "
        f"свободно <b>{human(s['disk_free'])}</b>",
    ]
    if s.get("quota"):
        left = max(0, s["quota"] - s["bot"])
        pct = 100 * s["bot"] / s["quota"]
        lines.append(f"📏 Лимит тарифа: {human(s['quota'])}, использовано {pct:.0f}%, осталось <b>{human(left)}</b>")
    return "\n".join(lines)
