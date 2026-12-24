"""Self-update: applying a GitHub archive safely, and the admin buttons.

Run:  python tests/test_updater.py
"""
import asyncio
import datetime
import itertools
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
TMP = tempfile.mkdtemp()
os.environ.update(MEDIA_DIR=TMP + "/media", ADMIN_IDS="99", OFFER_URL="")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.enums import ParseMode  # noqa: E402
from aiogram.types import Chat, File, FSInputFile, Message, Update, User  # noqa: E402

import bot.main as M  # noqa: E402
from bot.db import DB  # noqa: E402
from bot.ui import register_middlewares  # noqa: E402
from bot.ui import router as ui_router  # noqa: E402

CALLS = []
MID = itertools.count(1000)


class FakeSession(BaseSession):
    async def close(self):
        pass

    async def stream_content(self, *a, **k):
        yield b"jpegdata"

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        d = method.model_dump(exclude_none=True)
        CALLS.append((name, d))
        if name == "GetFile":
            return File(file_id=d["file_id"], file_unique_id="u", file_size=10, file_path="photos/x.jpg")
        if name == "GetMe":
            return User(id=1, is_bot=True, first_name="Bot", username="TestBot")
        if name.startswith("Send") or name.startswith("Edit"):
            cid = d.get("chat_id") if isinstance(d.get("chat_id"), int) else 1
            return Message(message_id=next(MID), date=datetime.datetime.now(), chat=Chat(id=cid, type="private"))
        return True


ADMIN = {"id": 99, "is_bot": False, "first_name": "Admin"}
USER = {"id": 10, "is_bot": False, "first_name": "User"}


def cbq(data, frm=ADMIN):
    return {"callback_query": {"id": "q", "from": frm, "chat_instance": "x", "data": data,
                               "message": {"message_id": 3, "date": 1, "chat": {"id": frm["id"], "type": "private"}, "text": "m"}}}


def make_app(dst):
    import shutil
    from pathlib import Path
    dst = Path(dst)
    for part in ("bot", "content"):
        shutil.copytree(os.path.join(ROOT, part), dst / part, ignore=shutil.ignore_patterns("__pycache__"))
    for f in ("main.py", "requirements.txt"):
        shutil.copy2(os.path.join(ROOT, f), dst / f)
    (dst / "data").mkdir()
    (dst / "data" / "bot.db").write_text("keep me")
    return dst


def make_tar(version="9999.1", broken=False, extra_req=None, evil=False):
    import io, tarfile, tempfile, shutil
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        root = make_app(Path(d) / "tgbotdeletedmessages-branch")
        shutil.rmtree(root / "data")
        (root / "bot" / "version.py").write_text(f'__version__ = "{version}"\n' + ("def broken(:\n" if broken else ""))
        if extra_req:
            (root / "requirements.txt").write_text((root / "requirements.txt").read_text() + extra_req + "\n")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            tf.add(root, arcname=root.name)
            if evil:
                data = b"pwned"
                info = tarfile.TarInfo("../evil.txt")
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()


async def main():
    import json
    import tempfile
    from pathlib import Path

    import bot.updater as Up

    # ---- applying archives ----
    app = make_app(Path(tempfile.mkdtemp()) / "app")
    v = await asyncio.to_thread(Up.apply_update_sync, make_tar("9999.1"), app)
    assert v == "9999.1" and "9999.1" in (app / "bot" / "version.py").read_text()
    assert (app / "data" / "bot.db").read_text() == "keep me", "data/ is untouched"
    assert not list(app.glob(".*.old")), "no leftovers"
    print("updater: archive installed, version reported, data kept, no leftovers: ok")

    def tar_with(line):  # valid Python that fails only when it is started
        import io, tarfile
        src = tarfile.open(fileobj=io.BytesIO(make_tar("9999.5")), mode="r:gz")
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for m in src.getmembers():
                data = src.extractfile(m).read() if m.isfile() else None
                if m.name.endswith("bot/db.py"):
                    data += line.encode()
                    m.size = len(data)
                tf.addfile(m, io.BytesIO(data) if data is not None else None)
        return buf.getvalue()

    for kind, tar, needle in (
        ("bad database schema", tar_with('\nSCHEMA += "CREATE TABEL oops (x);"\n'), "не запускается"),
        ("broken code", make_tar("9999.2", broken=True), "не запускается"),
        ("unsafe archive", make_tar("9999.3", evil=True), "подозрительно"),
        ("new library that can't be installed", make_tar("9999.4", extra_req="no-such-package-saveik-xyz==1.0"), "пересборка"),
    ):
        try:
            await asyncio.to_thread(Up.apply_update_sync, tar, app)
            raise AssertionError(kind + ": should fail")
        except Up.UpdateError as e:
            assert needle in str(e), (kind, str(e))
        assert "9999.1" in (app / "bot" / "version.py").read_text(), kind + ": old version must stay"
        assert not (app.parent / "evil.txt").exists()
    print("updater: broken code / unsafe archive / failing new library -> nothing changes: ok")

    old = sys.argv[:]
    sys.argv = ["/app/bot/__main__.py"]
    assert Up.restart_argv() == [sys.executable, "-m", "bot"]
    sys.argv = ["main.py"]
    assert Up.restart_argv() == [sys.executable, "main.py"]
    sys.argv = old
    print("updater: restart command for 'python main.py' and 'python -m bot': ok")

    # ---- admin buttons ----
    real_apply = Up.download_and_apply
    remote = {"version": "9999.9", "sha": "abc1234", "message": "New feature", "date": "2026-12-22"}

    async def fake_remote():
        return dict(remote)

    applied, restarted = [], []

    async def fake_apply(app_root=None):
        if applied == ["fail"]:
            raise Up.UpdateError("новая версия не запускается: SyntaxError")
        applied.append("ok")
        return "9999.9"

    async def fake_restart():
        restarted.append(True)

    Up.remote_info, Up.download_and_apply, Up.request_restart = fake_remote, fake_apply, fake_restart
    db = DB(TMP + "/bot.db")
    await db.open()
    bot = Bot("123:ABC", session=FakeSession(), default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(db=db)
    dp.include_router(M.router)
    dp.include_router(ui_router)
    register_middlewares(dp)
    n = itertools.count(1)

    async def feed(**kw):
        CALLS.clear()
        await dp.feed_update(bot, Update.model_validate({"update_id": next(n), **kw}))
        return list(CALLS)

    def sent(c, kind, chat=None):
        return [d for k, d in c if k == kind and (chat is None or d.get("chat_id") == chat)]

    c = await feed(**cbq("adm"))
    assert "upd" in str(sent(c, "EditMessageText")[0]["reply_markup"])
    c = await feed(**cbq("upd", USER))
    assert not sent(c, "EditMessageText") and any("Недостаточно" in str(d) for k, d in c if k == "AnswerCallbackQuery")
    c = await feed(**cbq("upd"))
    t = str(sent(c, "EditMessageText")[0]["rich_message"])
    from bot.version import __version__ as cur
    assert cur in t and "9999.9" in t and "abc1234" in t and "Есть обновление" in t and "updy" in str(sent(c, "EditMessageText")[0]["reply_markup"]), t
    c = await feed(**cbq("updy", USER))
    assert not applied and not restarted
    c = await feed(**cbq("updy"))
    assert applied == ["ok"] and restarted == [True] and any("Код обновлён" in d["text"] for d in sent(c, "SendMessage", 99)), c
    assert json.loads(await db.kv_get("update_pending")) == {"admin": 99, "version": "9999.9"}
    applied[:] = ["fail"]
    restarted.clear()
    c = await feed(**cbq("updy"))
    assert not restarted and any("не применено" in d["text"] and "старой версии" in d["text"] for d in sent(c, "SendMessage", 99)), c
    print("updater: admin screen with versions, admin-only, update + restart, failure keeps old version: ok")

    # ---- automatic updates ----
    assert Up.is_newer("2026.12.24-10", "2026.12.24-9") and Up.is_newer("2027.1.2-1", "2026.12.24-9")
    assert not Up.is_newer(cur, cur) and not Up.is_newer("2025.1.1-1", cur) and not Up.is_newer(None, cur)

    async def fake_version():
        return remote["version"]

    Up.remote_version = fake_version
    installs, outcome = [], {"result": "9999.9"}

    async def auto_apply(app_root=None):
        installs.append(1)
        if isinstance(outcome["result"], Exception):
            raise outcome["result"]
        return outcome["result"]

    Up.download_and_apply = auto_apply

    async def tick():
        CALLS.clear()
        restarted.clear()
        installs.clear()
        return await Up.auto_tick(bot, db, {99, 98}), len(installs), len(restarted), len(sent(CALLS, "SendMessage"))

    c = await feed(**cbq("upd"))
    assert "'включено'" in str(sent(c, "EditMessageText")[0]) and "upa" in str(sent(c, "EditMessageText")[0]["reply_markup"])
    c = await feed(**cbq("upa", USER))
    assert await Up.auto_enabled(db), "a stranger can't switch it"
    c = await feed(**cbq("upa"))
    assert "'выключено'" in str(sent(c, "EditMessageText")[0]) and not await Up.auto_enabled(db)
    assert await tick() == (False, 0, 0, 0), "switched off"
    await feed(**cbq("upa"))
    for version in (cur, "2020.1.1-1", None):
        remote["version"] = version
        assert await tick() == (False, 0, 0, 0), "same, older or unknown version: nothing to do"
    remote["version"] = "9999.9"
    outcome["result"] = Up.DownloadError("timeout")
    assert await tick() == (False, 1, 0, 0) and await tick() == (False, 1, 0, 0), "no network: silent, tried again"
    outcome["result"] = cur
    assert await tick() == (False, 1, 0, 0), "the archive is still old: no restart loop"
    outcome["result"] = Up.UpdateError("новая версия не запускается: <oops>")
    assert await tick() == (False, 1, 0, 2) and "&lt;oops&gt;" in str(CALLS), "every admin is told"
    assert await tick() == (False, 0, 0, 0), "a broken version is tried once"
    remote["version"], outcome["result"] = "9999.10", "9999.10"
    assert await tick() == (True, 1, 1, 0), "the fixed one is installed"
    pending = json.loads(await db.kv_get("update_pending"))
    assert pending["version"] == "9999.10" and pending["admins"] == [98, 99] and pending["auto"]
    await db.kv_set("update_pending", json.dumps({**pending, "version": cur}))
    CALLS.clear()
    await Up.after_start(bot, db, {98, 99})
    assert [d["chat_id"] for d in sent(CALLS, "SendMessage")] == [98, 99] and "сам обновился" in str(CALLS), CALLS
    Up.download_and_apply = real_apply
    print("updater: automatic: only newer, broken once, no loops, switch, all admins told: ok")

    # ---- after the restart, automatic updates off ----
    remote["version"] = "9999.9"
    await db.kv_set("auto_update", "0")
    await db.kv_set("update_pending", json.dumps({"admin": 99, "version": cur}))
    CALLS.clear()
    await Up.after_start(bot, db, {99})
    assert any("Бот перезапущен" in d["text"] and cur in d["text"] for d in sent(CALLS, "SendMessage", 99))
    assert any("новая версия бота" in d["text"] for d in sent(CALLS, "SendMessage", 99)), "newer version announced"
    CALLS.clear()
    await Up.after_start(bot, db, {99})
    assert not sent(CALLS, "SendMessage", 99), "confirmation and announcement only once"
    await db.close()
    print("updater: confirmation after restart, newer version announced once: ok")
    print("ALL OK")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception:
        import traceback

        traceback.print_exc()
        os._exit(1)  # don't hang on the open database thread
