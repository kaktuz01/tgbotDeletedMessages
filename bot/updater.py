"""Self-update from GitHub: download the branch, check that it starts, swap the code, restart the process.

The bot keeps running in the same container; only bot/, content/, main.py and requirements.txt are replaced.
data/ (database, media, logs) and the environment variables are not touched.
"""
import asyncio
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import quote

import aiohttp

from .version import __version__

log = logging.getLogger("bot.updater")

REPO = os.getenv("UPDATE_REPO", "kaktuz01/tgbotdeletedmessages")
BRANCH = os.getenv("UPDATE_BRANCH", "claude/telegram-message-saver-bot-htsdhr")
APP_ROOT = Path(__file__).resolve().parent.parent
PARTS = ("bot", "content", "main.py", "requirements.txt")

_dp = None
restart_requested = False


class UpdateError(Exception):
    """A reason, in Russian, why the update was not applied (the old version keeps running)."""


class DownloadError(UpdateError):
    """GitHub is not reachable right now: worth trying again later."""


_lock = asyncio.Lock()  # the button and the automatic check must not replace files at the same time


def attach(dp) -> None:
    global _dp
    _dp = dp


async def _get(url: str, binary: bool = False, timeout: int = 60):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        async with s.get(url, headers={"User-Agent": "saveik-bot-updater"}) as r:
            r.raise_for_status()
            return await (r.read() if binary else r.text())


async def remote_version() -> str | None:
    try:
        txt = await _get(f"https://raw.githubusercontent.com/{REPO}/refs/heads/{BRANCH}/bot/version.py", timeout=20)
        m = re.search(r"__version__\s*=\s*[\"']([^\"']+)", txt)
        return m.group(1) if m else None
    except Exception as e:
        log.warning("cannot read remote version: %s", e)
        return None


def is_newer(a: str | None, b: str) -> bool:
    """2026.12.24-10 is newer than 2026.12.24-9."""
    return bool(a) and [int(x) for x in re.findall(r"\d+", a)] > [int(x) for x in re.findall(r"\d+", b)]


async def remote_info() -> dict:
    """Latest version on GitHub: version string and the last commit (any field may be None)."""
    info = {"version": await remote_version(), "sha": None, "message": None, "date": None}
    try:
        data = json.loads(await _get(f"https://api.github.com/repos/{REPO}/commits/{quote(BRANCH, safe='')}", timeout=20))
        info["sha"] = data["sha"][:7]
        info["message"] = data["commit"]["message"].splitlines()[0][:120]
        info["date"] = data["commit"]["committer"]["date"]
    except Exception as e:
        log.warning("cannot read remote commit: %s", e)
    return info


# ---------------- applying an update (blocking, runs in a thread) ----------------

def _safe_extract(tar_bytes: bytes, dest: str) -> Path:
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:gz") as tf:
        try:
            tf.extractall(dest, filter="data")  # refuses absolute paths, '..', links outside
        except tarfile.FilterError as e:
            raise UpdateError(f"архив с GitHub выглядит подозрительно: {e}") from e
    roots = [p for p in Path(dest).iterdir() if p.is_dir()]
    if len(roots) != 1 or not (roots[0] / "bot" / "main.py").exists():
        raise UpdateError("в архиве с GitHub нет кода бота")
    return roots[0]


def _pip_install(requirements: Path) -> None:
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", str(requirements)],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        log.warning("pip failed: %s", r.stderr[-500:])
        raise UpdateError("не удалось установить новые библиотеки — нужна пересборка на Bothost "
                          "(вкладка «Репозиторий» → «Сохранить и пересобрать»)")


def _check(new_root: Path) -> str:
    """Import the new code in a separate Python process and let it check itself: errors are caught before switching."""
    code = ("import asyncio, bot.main as m, bot.version as v; "
            "asyncio.run(m.selfcheck()) if hasattr(m, 'selfcheck') else None; print(v.__version__)")
    try:
        r = subprocess.run([sys.executable, "-c", code], cwd=new_root, capture_output=True, text=True, timeout=120,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except subprocess.TimeoutExpired as e:
        raise UpdateError("новая версия не запускается: проверка зависла") from e
    if r.returncode != 0:
        last = (r.stderr.strip().splitlines() or ["неизвестная ошибка"])[-1]
        log.warning("new version failed to import: %s", r.stderr[-1500:])
        raise UpdateError(f"новая версия не запускается: {last[:300]}")
    return r.stdout.strip().splitlines()[-1]


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _swap(new_root: Path, app_root: Path) -> None:
    backups = []
    try:
        for part in PARTS:
            src, dst = new_root / part, app_root / part
            if not src.exists():
                continue
            old = app_root / f".{part}.old"
            _remove(old)
            if dst.exists():
                dst.rename(old)
                backups.append((dst, old))
            if src.is_dir():
                shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(src, dst)
    except Exception as e:
        for dst, old in reversed(backups):  # put the old code back
            _remove(dst)
            old.rename(dst)
        if isinstance(e, PermissionError):
            raise UpdateError("нет прав на запись файлов бота — нужна пересборка на Bothost") from e
        raise
    for _, old in backups:
        _remove(old)


def apply_update_sync(tar_bytes: bytes, app_root: Path = APP_ROOT) -> str:
    """Install a downloaded branch archive. Returns the new version; raises UpdateError and changes nothing on failure."""
    with tempfile.TemporaryDirectory() as d:
        new_root = _safe_extract(tar_bytes, d)
        old_req = (app_root / "requirements.txt").read_text() if (app_root / "requirements.txt").exists() else ""
        new_req = (new_root / "requirements.txt").read_text() if (new_root / "requirements.txt").exists() else ""
        if new_req.split() != old_req.split():
            _pip_install(new_root / "requirements.txt")
        version = _check(new_root)
        _swap(new_root, app_root)
        return version


async def download_and_apply(app_root: Path = APP_ROOT) -> str:
    try:
        data = await _get(f"https://codeload.github.com/{REPO}/tar.gz/refs/heads/{BRANCH}", binary=True, timeout=120)
    except Exception as e:
        raise DownloadError(f"не удалось скачать код с GitHub: {e}") from e
    async with _lock:
        return await asyncio.to_thread(apply_update_sync, data, app_root)


# ---------------- automatic updates ----------------

AUTO_EVERY = 600


async def auto_enabled(db) -> bool:
    return await db.kv_get("auto_update", "1") == "1"


async def auto_tick(bot, db, admins) -> bool:
    """Install a newer version from GitHub, if there is one. True: installed, the process is about to restart."""
    from html import escape

    from .safe import safe

    if restart_requested or not await auto_enabled(db):
        return False
    remote = await remote_version()
    if not is_newer(remote, __version__) or await db.kv_get("update_failed") == remote:
        return False
    try:
        version = await download_and_apply()
    except DownloadError as e:
        log.warning("auto-update: %s", e)  # quietly try again in 10 minutes
        return False
    except Exception as e:
        log.exception("auto-update to %s failed", remote)
        await db.kv_set("update_failed", remote)  # do not try this version again and again
        for admin in admins:
            await safe(bot.send_message, admin,
                       f"⚠️ Автообновление до <b>{escape(remote)}</b> не применено: {escape(str(e))[:300]}\n"
                       f"Бот работает на прежней версии {__version__}. Эту версию он больше сам ставить не будет.")
        return False
    if not is_newer(version, __version__):
        return False  # the archive on GitHub lags behind for a moment: the next check will get it
    await db.kv_set("update_pending", json.dumps({"admin": min(admins, default=0), "admins": sorted(admins),
                                                  "version": version, "auto": True}))
    log.info("auto-update %s -> %s, restarting", __version__, version)
    await request_restart()
    return True


async def auto_loop(bot, db, admins) -> None:
    await asyncio.sleep(120)
    while True:
        try:
            if await auto_tick(bot, db, admins):
                return
        except Exception:
            log.exception("auto-update check failed")
        await asyncio.sleep(AUTO_EVERY)


# ---------------- restart ----------------

def restart_argv() -> list[str]:
    if sys.argv and sys.argv[0].endswith("__main__.py"):  # started as "python -m bot"
        return [sys.executable, "-m", "bot"]
    return [sys.executable] + sys.argv


async def request_restart() -> None:
    """Stop polling; main() then closes the database and calls exec_restart()."""
    global restart_requested
    restart_requested = True
    if _dp is not None:
        await _dp.stop_polling()


def exec_restart() -> None:
    log.info("restarting the process with the new code: %s", restart_argv())
    for h in logging.getLogger().handlers:
        h.flush()
    os.execv(sys.executable, restart_argv())


# ---------------- after a restart ----------------

async def after_start(bot, db, admins) -> None:
    """Confirm a finished update; tell admins once when GitHub has a newer version."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from .safe import safe

    pending = await db.kv_get("update_pending")
    if pending:
        await db.kv_set("update_pending", "")
        try:
            p = json.loads(pending)
            text = (f"✅ Бот {'сам обновился' if p.get('auto') else 'перезапущен'}, версия <b>{__version__}</b>."
                    if p.get("version") == __version__
                    else f"⚠️ Бот перезапущен, но версия <b>{__version__}</b> вместо {p.get('version')}.")
            for admin in p.get("admins") or [p["admin"]]:
                await safe(bot.send_message, admin, text, disable_notification=bool(p.get("auto")))
        except Exception:
            log.exception("bad update_pending value")
    if await auto_enabled(db):
        return  # auto_loop installs the new version by itself
    remote = await remote_version()
    if is_newer(remote, __version__) and await db.kv_get("update_notified") != remote:
        await db.kv_set("update_notified", remote)
        kb = InlineKeyboardBuilder()
        kb.button(text="🔄 Обновить бота", callback_data="upd", style="success")
        for admin in admins:
            await safe(bot.send_message, admin,
                       f"🆕 На GitHub новая версия бота: <b>{remote}</b> (сейчас {__version__}).",
                       reply_markup=kb.as_markup())
