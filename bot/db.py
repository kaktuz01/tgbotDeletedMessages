import logging

import aiosqlite

log = logging.getLogger("bot.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS connections (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    user_chat_id INTEGER NOT NULL,
    is_enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS messages (
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    chat_name TEXT,
    from_id INTEGER,
    from_name TEXT,
    date INTEGER NOT NULL,
    text TEXT,
    media_kind TEXT,
    media_path TEXT,
    media_file_id TEXT,
    edited INTEGER NOT NULL DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (connection_id, chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_msg_chat ON messages (connection_id, chat_id, date);
CREATE TABLE IF NOT EXISTS edits (
    connection_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    old_text TEXT,
    edited_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    user_id INTEGER PRIMARY KEY,
    notify_deleted INTEGER NOT NULL DEFAULT 1,
    notify_edited INTEGER NOT NULL DEFAULT 1,
    notify_own INTEGER NOT NULL DEFAULT 0,
    backup_daily INTEGER NOT NULL DEFAULT 0,
    last_backup INTEGER NOT NULL DEFAULT 0,
    notify_unknown INTEGER NOT NULL DEFAULT 0,
    rich_view INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS ignored (
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    chat_name TEXT,
    PRIMARY KEY (user_id, chat_id)
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS access (
    user_id INTEGER PRIMARY KEY,
    trial_until INTEGER NOT NULL DEFAULT 0,
    paid_until INTEGER NOT NULL DEFAULT 0,
    last_nudge INTEGER NOT NULL DEFAULT 0,
    free INTEGER NOT NULL DEFAULT 0,
    name TEXT
);
CREATE TABLE IF NOT EXISTS payments (
    charge_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    stars INTEGER NOT NULL,
    ts INTEGER NOT NULL
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    name TEXT,
    last_seen INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_users_username ON users (username);
CREATE TABLE IF NOT EXISTS pending_free (username TEXT PRIMARY KEY);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS support_map (
    admin_chat_id INTEGER NOT NULL,
    admin_msg_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    ts INTEGER NOT NULL,
    PRIMARY KEY (admin_chat_id, admin_msg_id)
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS support_tickets (
    user_id INTEGER PRIMARY KEY,
    is_open INTEGER NOT NULL DEFAULT 0,
    thread_id INTEGER,
    prompt_msg_id INTEGER,
    notified INTEGER NOT NULL DEFAULT 0,
    was_closed INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tickets_thread ON support_tickets (thread_id);
CREATE TABLE IF NOT EXISTS support_ratings (
    user_id INTEGER NOT NULL,
    rating INTEGER NOT NULL,
    ts INTEGER NOT NULL
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS referrals (
    user_id INTEGER PRIMARY KEY,       -- the invited user
    referrer_id INTEGER NOT NULL,
    created INTEGER NOT NULL,
    rewarded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals (referrer_id);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS channel_posts (
    post_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,          -- published | skipped | expired
    at INTEGER NOT NULL,
    message_id INTEGER
);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS user_achievements (
    user_id INTEGER NOT NULL,
    ach_id TEXT NOT NULL,
    tier INTEGER NOT NULL,
    unlocked_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, ach_id)
);
CREATE TABLE IF NOT EXISTS user_events (
    user_id INTEGER NOT NULL,
    event TEXT NOT NULL,
    ts INTEGER NOT NULL,
    PRIMARY KEY (user_id, event)
);
CREATE TABLE IF NOT EXISTS top_nicks (
    user_id INTEGER PRIMARY KEY,
    nick TEXT NOT NULL,
    joined_at INTEGER NOT NULL,
    nick_key TEXT NOT NULL             -- casefolded nick: SQLite NOCASE folds only ASCII, not Cyrillic
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_top_nick_key ON top_nicks (nick_key);
"""

SCHEMA += """
CREATE TABLE IF NOT EXISTS star_subs (
    payload TEXT PRIMARY KEY,          -- identifies the subscription in Telegram's updates
    user_id INTEGER NOT NULL,
    stars INTEGER NOT NULL,
    first_charge TEXT NOT NULL,
    last_charge TEXT NOT NULL,
    expires INTEGER NOT NULL,          -- when Telegram charges next
    state TEXT NOT NULL,               -- active | canceled | failed
    reminded INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_star_subs_user ON star_subs (user_id);
CREATE TABLE IF NOT EXISTS people (
    user_id INTEGER NOT NULL,          -- the owner of the chat
    chat_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    username TEXT,
    PRIMARY KEY (user_id, chat_id)
);
CREATE TABLE IF NOT EXISTS renames (
    user_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    old_name TEXT NOT NULL,
    old_username TEXT,
    ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_people_chat ON people (chat_id);
CREATE INDEX IF NOT EXISTS idx_renames_chat ON renames (user_id, chat_id, ts);
"""
SCHEMA += """
CREATE INDEX IF NOT EXISTS idx_edits_msg ON edits (connection_id, chat_id, message_id);
CREATE INDEX IF NOT EXISTS idx_msg_media ON messages (date) WHERE media_path IS NOT NULL;
"""

SETTING_FIELDS = ("notify_deleted", "notify_edited", "notify_rename", "notify_photo", "notify_own", "notify_unknown", "rich_view", "backup_daily")


class DB:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection | None = None
        self.reader: aiosqlite.Connection | None = None  # heavy queries: they must not hold up saving messages

    async def open(self):
        self.conn = await aiosqlite.connect(self.path, timeout=30)
        try:
            if await self._prepare() == "wal":
                self.reader = await aiosqlite.connect(self.path, timeout=30)
                self.reader.row_factory = aiosqlite.Row
                await self.reader.execute("PRAGMA query_only=ON")
            else:  # without WAL a second connection would only get in the way
                self.reader = self.conn
        except BaseException:
            await self.close()  # otherwise the connection's thread keeps a failed process hanging forever
            raise

    async def _prepare(self) -> str:
        self.conn.row_factory = aiosqlite.Row
        # WAL: saving messages does not wait for a long read such as a backup
        async with self.conn.execute("PRAGMA journal_mode=WAL") as c:
            mode = (await c.fetchone())[0]
        if mode != "wal":
            log.warning("database journal mode is %s: saving may wait during backups", mode)
        await self.conn.execute("PRAGMA secure_delete=ON")  # "delete my data" really erases the text from the file
        await self.conn.executescript(SCHEMA)
        # migration for databases created before media_file_id existed
        await self._ensure_column("messages", "media_file_id", "TEXT")
        await self._ensure_column("settings", "notify_unknown", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("settings", "rich_view", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("settings", "notify_rename", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("settings", "notify_photo", "INTEGER NOT NULL DEFAULT 1")
        await self._ensure_column("people", "photo_uid", "TEXT")   # NULL: not looked at yet, '': no photo
        await self._ensure_column("people", "photo_path", "TEXT")
        await self._ensure_column("people", "checked", "INTEGER NOT NULL DEFAULT 0")
        for col, ddl in (
            ("kb_msg_id", "INTEGER"),               # the only message that carries "question solved"
            ("opened_at", "INTEGER NOT NULL DEFAULT 0"),
            ("msgs_in", "INTEGER NOT NULL DEFAULT 0"),
            ("msgs_out", "INTEGER NOT NULL DEFAULT 0"),
            ("rating_pending", "INTEGER NOT NULL DEFAULT 0"),
        ):
            await self._ensure_column("support_tickets", col, ddl)
        await self._ensure_column("payments", "refunded_at", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("users", "source", "TEXT")          # ad campaign / "ref" / NULL
        await self._ensure_column("users", "source_at", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("access", "remind_until", "INTEGER NOT NULL DEFAULT 0")
        await self._ensure_column("access", "remind_stage", "INTEGER NOT NULL DEFAULT 0")
        await self.conn.commit()
        return mode

    async def _ensure_column(self, table: str, column: str, ddl: str):
        async with self.conn.execute(f"PRAGMA table_info({table})") as c:
            cols = {r["name"] for r in await c.fetchall()}
        if column not in cols:
            await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    async def close(self):
        if self.reader and self.reader is not self.conn:
            await self.reader.close()
        if self.conn:
            await self.conn.close()

    async def upsert_connection(self, cid, user_id, user_chat_id, enabled):
        await self.conn.execute(
            "INSERT INTO connections VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
            "user_id=excluded.user_id, user_chat_id=excluded.user_chat_id, is_enabled=excluded.is_enabled",
            (cid, user_id, user_chat_id, int(enabled)),
        )
        await self.conn.commit()

    async def get_connection(self, cid):
        async with self.conn.execute("SELECT * FROM connections WHERE id=?", (cid,)) as c:
            return await c.fetchone()

    async def connections_of_user(self, user_id):
        async with self.conn.execute("SELECT * FROM connections WHERE user_id=?", (user_id,)) as c:
            return await c.fetchall()

    async def save_message(self, **m):
        m.setdefault("media_file_id", None)
        await self.conn.execute(
            "INSERT INTO messages (connection_id, chat_id, message_id, chat_name, from_id, from_name, "
            "date, text, media_kind, media_path, media_file_id) VALUES "
            "(:connection_id,:chat_id,:message_id,:chat_name,:from_id,:from_name,:date,:text,"
            ":media_kind,:media_path,:media_file_id) "
            "ON CONFLICT(connection_id, chat_id, message_id) DO UPDATE SET "
            "text=excluded.text, media_kind=excluded.media_kind, "
            # keep the downloaded file unless the message now carries a different file
            "media_path=CASE WHEN excluded.media_file_id IS media_file_id "
            "THEN media_path ELSE excluded.media_path END, "
            "media_file_id=COALESCE(excluded.media_file_id, media_file_id)",
            m,
        )
        await self.conn.commit()

    async def users_overview(self):
        """Everyone who uses the bot itself (not the people they chat with)."""
        async with self.reader.execute(
            "WITH ids AS (SELECT user_id FROM users UNION SELECT user_id FROM access "
            "UNION SELECT user_id FROM connections) "
            "SELECT i.user_id, u.username, COALESCE(u.name, a.name) AS name, "
            "COALESCE(u.last_seen, 0) AS last_seen, "
            "EXISTS(SELECT 1 FROM connections c WHERE c.user_id=i.user_id AND c.is_enabled=1) AS connected, "
            "COALESCE(a.free, 0) AS free, COALESCE(a.paid_until, 0) AS paid_until, "
            "COALESCE(a.trial_until, 0) AS trial_until "
            "FROM ids i LEFT JOIN users u ON u.user_id=i.user_id LEFT JOIN access a ON a.user_id=i.user_id "
            "ORDER BY last_seen DESC, i.user_id"
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def support_link(self, admin_chat_id, admin_msg_id, user_id, ts):
        """Remember which user a support message shown to an admin belongs to."""
        await self.conn.execute(
            "INSERT OR REPLACE INTO support_map VALUES (?,?,?,?)", (admin_chat_id, admin_msg_id, user_id, ts)
        )
        await self.conn.commit()

    async def support_user(self, admin_chat_id, admin_msg_id):
        async with self.conn.execute(
            "SELECT user_id FROM support_map WHERE admin_chat_id=? AND admin_msg_id=?",
            (admin_chat_id, admin_msg_id),
        ) as c:
            r = await c.fetchone()
        return r["user_id"] if r else None

    # ---- support tickets ----

    async def ticket(self, user_id):
        async with self.conn.execute("SELECT * FROM support_tickets WHERE user_id=?", (user_id,)) as c:
            r = await c.fetchone()
        return dict(r) if r else None

    async def ticket_open(self, user_id, ts, keep_thread: bool = False):
        """Open (or keep open) the user's ticket. A ticket opened anew re-sends the staff card."""
        await self.conn.execute("INSERT OR IGNORE INTO support_tickets (user_id) VALUES (?)", (user_id,))
        # a ticket that starts anew: fresh counters for the closing report
        await self.conn.execute(
            "UPDATE support_tickets SET opened_at=?, msgs_in=0, msgs_out=0, rating_pending=0 "
            "WHERE user_id=? AND is_open=0",
            (ts, user_id),
        )
        if not keep_thread:
            await self.conn.execute(
                "UPDATE support_tickets SET notified=0 WHERE user_id=? AND is_open=0", (user_id,)
            )
        await self.conn.execute(
            "UPDATE support_tickets SET is_open=1, updated=? WHERE user_id=?", (ts, user_id)
        )
        await self.conn.commit()

    async def ticket_close(self, user_id, ts):
        await self.conn.execute(
            "UPDATE support_tickets SET is_open=0, was_closed=1, prompt_msg_id=NULL, kb_msg_id=NULL, "
            "rating_pending=1, updated=? WHERE user_id=?",
            (ts, user_id),
        )
        await self.conn.commit()

    async def ticket_set_prompt(self, user_id, msg_id):
        await self.conn.execute("UPDATE support_tickets SET prompt_msg_id=? WHERE user_id=?", (msg_id, user_id))
        await self.conn.commit()

    async def ticket_set_thread(self, user_id, thread_id):
        await self.conn.execute("INSERT OR IGNORE INTO support_tickets (user_id) VALUES (?)", (user_id,))
        await self.conn.execute(
            "UPDATE support_tickets SET thread_id=?, was_closed=0 WHERE user_id=?", (thread_id, user_id)
        )
        await self.conn.commit()

    async def ticket_mark_seen(self, user_id):
        """Staff got this ticket: no new card needed, topic is open again."""
        await self.conn.execute(
            "UPDATE support_tickets SET notified=1, was_closed=0 WHERE user_id=?", (user_id,)
        )
        await self.conn.commit()

    async def ticket_set_kb(self, user_id, msg_id):
        await self.conn.execute("UPDATE support_tickets SET kb_msg_id=? WHERE user_id=?", (msg_id, user_id))
        await self.conn.commit()

    async def ticket_count(self, user_id, column: str):
        if column not in ("msgs_in", "msgs_out"):
            raise ValueError(column)
        await self.conn.execute(f"UPDATE support_tickets SET {column}={column}+1 WHERE user_id=?", (user_id,))
        await self.conn.commit()

    async def rate_ticket(self, user_id, rating, ts) -> bool:
        """Store the rating once per closed ticket."""
        cur = await self.conn.execute(
            "UPDATE support_tickets SET rating_pending=0 WHERE user_id=? AND rating_pending=1", (user_id,)
        )
        if cur.rowcount == 0:
            await self.conn.commit()
            return False
        await self.conn.execute("INSERT INTO support_ratings VALUES (?,?,?)", (user_id, rating, ts))
        await self.conn.commit()
        return True

    async def rating_stats(self):
        async with self.conn.execute("SELECT COUNT(*) n, AVG(rating) avg FROM support_ratings") as c:
            r = await c.fetchone()
        return r["n"], r["avg"]

    async def user_by_thread(self, thread_id):
        async with self.conn.execute(
            "SELECT user_id FROM support_tickets WHERE thread_id=?", (thread_id,)
        ) as c:
            r = await c.fetchone()
        return r["user_id"] if r else None

    # ---- key/value ----

    async def kv_get(self, key, default=None):
        async with self.conn.execute("SELECT value FROM kv WHERE key=?", (key,)) as c:
            r = await c.fetchone()
        return r["value"] if r else default

    async def kv_set(self, key, value):
        await self.conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, str(value)))
        await self.conn.commit()

    # ---- connections / onboarding ----

    async def has_connection(self, user_id, enabled_only: bool = False) -> bool:
        q = "SELECT 1 FROM connections WHERE user_id=?" + (" AND is_enabled=1" if enabled_only else "")
        async with self.conn.execute(q, (user_id,)) as c:
            return await c.fetchone() is not None

    # ---- referrals ----

    async def set_referrer(self, user_id, referrer_id, ts) -> bool:
        """Remember who invited a brand-new user (first referrer wins)."""
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO referrals (user_id, referrer_id, created) VALUES (?,?,?)",
            (user_id, referrer_id, ts),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def take_referral_reward(self, user_id):
        """Mark the invitation as rewarded once; returns the referrer id or None."""
        async with self.conn.execute(
            "SELECT referrer_id FROM referrals WHERE user_id=? AND rewarded=0", (user_id,)
        ) as c:
            r = await c.fetchone()
        if not r:
            return None
        cur = await self.conn.execute(
            "UPDATE referrals SET rewarded=1 WHERE user_id=? AND rewarded=0", (user_id,)
        )
        await self.conn.commit()
        return r["referrer_id"] if cur.rowcount else None

    async def referral_of(self, user_id):
        async with self.conn.execute("SELECT * FROM referrals WHERE user_id=?", (user_id,)) as c:
            r = await c.fetchone()
        return dict(r) if r else None

    async def ref_stats(self, referrer_id):
        async with self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(rewarded),0) done FROM referrals WHERE referrer_id=?",
            (referrer_id,),
        ) as c:
            r = await c.fetchone()
        return r["n"], r["done"]

    async def add_bonus_days(self, user_id, days, now) -> int:
        """Bonus access on top of whatever the user already has (trial or paid)."""
        await self.conn.execute("INSERT OR IGNORE INTO access (user_id) VALUES (?)", (user_id,))
        await self.conn.execute(
            "UPDATE access SET paid_until = MAX(?, paid_until, trial_until) + ? WHERE user_id=?",
            (now, days * 86400, user_id),
        )
        await self.conn.commit()
        return (await self.get_access(user_id))["paid_until"]

    # ---- reminders ----

    async def reminder_candidates(self):
        async with self.conn.execute(
            "SELECT a.*, (SELECT c.user_chat_id FROM connections c WHERE c.user_id=a.user_id "
            "AND c.is_enabled=1 LIMIT 1) AS chat_id FROM access a"
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def set_reminded(self, user_id, until, stage):
        await self.conn.execute(
            "UPDATE access SET remind_until=?, remind_stage=? WHERE user_id=?", (until, stage, user_id)
        )
        await self.conn.commit()

    # ---- "delete my data" ----

    async def delete_user_data(self, user_id) -> tuple[int, list[str]]:
        """Remove the stored correspondence of a user. Subscription and payments are kept."""
        mine = "(SELECT id FROM connections WHERE user_id=?)"
        async with self.conn.execute(
            f"SELECT media_path FROM messages WHERE connection_id IN {mine} AND media_path IS NOT NULL",
            (user_id,),
        ) as c:
            paths = [r["media_path"] for r in await c.fetchall()]
        cur = await self.conn.execute(f"DELETE FROM messages WHERE connection_id IN {mine}", (user_id,))
        n = cur.rowcount
        await self.conn.execute(f"DELETE FROM edits WHERE connection_id IN {mine}", (user_id,))
        await self.conn.execute("DELETE FROM ignored WHERE user_id=?", (user_id,))
        await self.conn.execute("DELETE FROM settings WHERE user_id=?", (user_id,))
        await self.conn.execute("DELETE FROM support_map WHERE user_id=?", (user_id,))
        await self.conn.execute("DELETE FROM people WHERE user_id=?", (user_id,))
        await self.conn.execute("DELETE FROM renames WHERE user_id=?", (user_id,))
        await self.conn.commit()
        return n, paths

    # ---- names of the people in the chats ----

    async def person_seen(self, user_id, chat_id, name, username, ts) -> dict | None:
        """Remember the current name. Returns the previous one if it has changed (with the number of changes in a day)."""
        async with self.conn.execute(
            "SELECT name, username FROM people WHERE user_id=? AND chat_id=?", (user_id, chat_id)
        ) as c:
            old = await c.fetchone()
        if old and (old["name"], old["username"]) == (name, username):
            return None
        await self.conn.execute(
            "INSERT INTO people (user_id, chat_id, name, username) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id, chat_id) DO UPDATE SET name=excluded.name, username=excluded.username",
            (user_id, chat_id, name, username),
        )
        if not old or not old["name"]:  # an empty name: known only from old messages
            await self.conn.commit()
            return None
        await self.conn.execute(
            "INSERT INTO renames (user_id, chat_id, old_name, old_username, ts) VALUES (?,?,?,?,?)",
            (user_id, chat_id, old["name"], old["username"], ts),
        )
        await self.conn.execute(  # some people have a clock in the name: it changes every minute
            "DELETE FROM renames WHERE user_id=? AND chat_id=? AND rowid NOT IN "
            "(SELECT rowid FROM renames WHERE user_id=? AND chat_id=? ORDER BY ts DESC, rowid DESC LIMIT 50)",
            (user_id, chat_id, user_id, chat_id),
        )
        await self.conn.commit()
        async with self.conn.execute(
            "SELECT COUNT(*) n FROM renames WHERE user_id=? AND chat_id=? AND ts>?", (user_id, chat_id, ts - 86400)
        ) as c:
            return {**dict(old), "today": (await c.fetchone())["n"]}

    async def seed_people(self, since):
        """Chats with recent messages; the names are filled in at the first look."""
        async with self.reader.execute(
            "SELECT DISTINCT c.user_id, m.chat_id FROM connections c JOIN messages m ON m.connection_id=c.id "
            "WHERE c.is_enabled=1 AND m.date>=? AND m.chat_id>0 AND m.chat_id<>c.user_id", (since,)
        ) as c:
            rows = [tuple(r) for r in await c.fetchall()]
        await self.conn.executemany("INSERT OR IGNORE INTO people (user_id, chat_id, name) VALUES (?,?,'')", rows)
        await self.conn.commit()

    _WATCHED = ("EXISTS (SELECT 1 FROM connections c WHERE c.user_id=p.user_id AND c.is_enabled=1) "
                "AND NOT EXISTS (SELECT 1 FROM ignored i WHERE i.user_id=p.user_id AND i.chat_id=p.chat_id)")

    async def people_due(self, before, limit=500) -> list[int]:
        async with self.conn.execute(
            f"SELECT p.chat_id FROM people p WHERE p.checked<? AND {self._WATCHED} "
            "GROUP BY p.chat_id ORDER BY MIN(p.checked) LIMIT ?", (before, limit)
        ) as c:
            return [r["chat_id"] for r in await c.fetchall()]

    async def person_owners(self, chat_id) -> list[dict]:
        """Everybody who talks to this person and has the bot connected."""
        async with self.conn.execute(
            "SELECT p.*, c.id AS connection_id, c.user_chat_id FROM people p "
            "JOIN connections c ON c.user_id=p.user_id AND c.is_enabled=1 "
            f"WHERE p.chat_id=? AND {self._WATCHED} GROUP BY p.user_id", (chat_id,)
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def people_checked(self, chat_id, ts):
        await self.conn.execute("UPDATE people SET checked=? WHERE chat_id=?", (ts, chat_id))
        await self.conn.commit()

    async def person_put_off(self, chat_id, now) -> bool:
        async with self.conn.execute("SELECT 1 FROM people WHERE chat_id=? AND checked>? LIMIT 1", (chat_id, now)) as c:
            return await c.fetchone() is not None

    async def set_photo(self, user_id, chat_id, uid, path) -> bool:
        cur = await self.conn.execute(
            "UPDATE people SET photo_uid=?, photo_path=? WHERE user_id=? AND chat_id=?", (uid, path, user_id, chat_id)
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def renames(self, user_id, chat_id, limit=5) -> list[dict]:
        async with self.conn.execute(
            "SELECT old_name, old_username, ts FROM renames WHERE user_id=? AND chat_id=? "
            "ORDER BY ts DESC, rowid DESC LIMIT ?", (user_id, chat_id, limit),
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    # ---- media retention ----

    async def old_media(self, cutoff, limit=5000):
        async with self.conn.execute(
            "SELECT connection_id, chat_id, message_id, media_path FROM messages "
            "WHERE media_path IS NOT NULL AND date < ? LIMIT ?",
            (cutoff, limit),
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def clear_media_paths(self, rows):
        """The file is gone; file_id stays, so a deleted message can still be resent by Telegram id."""
        await self.conn.executemany(
            "UPDATE messages SET media_path=NULL WHERE connection_id=? AND chat_id=? AND message_id=?",
            [(r["connection_id"], r["chat_id"], r["message_id"]) for r in rows],
        )
        await self.conn.commit()

    # ---- ad sources ----

    async def set_source(self, user_id, source, ts) -> bool:
        """First source wins; only for users who have never connected the bot."""
        await self.conn.execute("INSERT OR IGNORE INTO users (user_id, last_seen) VALUES (?, ?)", (user_id, ts))
        cur = await self.conn.execute(
            "UPDATE users SET source=?, source_at=? WHERE user_id=? AND source IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM connections c WHERE c.user_id=users.user_id)",
            (source, ts, user_id),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def source_stats(self):
        async with self.reader.execute(
            "SELECT u.source, COUNT(*) AS came, "
            "SUM(EXISTS(SELECT 1 FROM connections c WHERE c.user_id=u.user_id)) AS connected, "
            "SUM(EXISTS(SELECT 1 FROM payments p WHERE p.user_id=u.user_id AND p.refunded_at=0)) AS paid, "
            "COALESCE(SUM((SELECT COALESCE(SUM(p.stars),0) FROM payments p "
            "WHERE p.user_id=u.user_id AND p.refunded_at=0)),0) AS stars "
            "FROM users u WHERE u.source IS NOT NULL GROUP BY u.source ORDER BY came DESC"
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    # ---- year in review ----

    async def recap_rows(self, user_id, start, end, chat_id=None):
        q = (
            "SELECT m.chat_id, m.chat_name, m.from_id, m.from_name, m.date, m.text, m.media_kind, m.deleted, m.edited "
            "FROM messages m JOIN connections c ON c.id=m.connection_id "
            "WHERE c.user_id=? AND m.date>=? AND m.date<?"
        )
        args = [user_id, start, end]
        if chat_id is not None:
            q += " AND m.chat_id=?"
            args.append(chat_id)
        async with self.reader.execute(q, args) as c:
            return [dict(r) for r in await c.fetchall()]

    async def recap_chats(self, user_id, start, end, limit=10):
        """The chats with the most messages, each once and under its latest name."""
        async with self.reader.execute(
            "SELECT m.chat_id, m.chat_name, COUNT(*) n, MAX(m.date) last "
            "FROM messages m JOIN connections c ON c.id=m.connection_id "
            "WHERE c.user_id=? AND m.date>=? AND m.date<? GROUP BY m.chat_id ORDER BY n DESC LIMIT ?",
            (user_id, start, end, limit),
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    # ---- channel autoposting ----

    async def channel_done_ids(self) -> set[str]:
        async with self.conn.execute("SELECT post_id FROM channel_posts") as c:
            return {r["post_id"] for r in await c.fetchall()}

    async def channel_mark(self, post_id, status, ts, message_id=None):
        await self.conn.execute(
            "INSERT OR REPLACE INTO channel_posts VALUES (?,?,?,?)", (post_id, status, ts, message_id)
        )
        await self.conn.commit()

    async def channel_counts(self) -> dict:
        async with self.conn.execute("SELECT status, COUNT(*) n FROM channel_posts GROUP BY status") as c:
            return {r["status"]: r["n"] for r in await c.fetchall()}

    # ---- achievements ----

    async def ach_metrics(self, user_id) -> dict:
        mine = "(SELECT id FROM connections WHERE user_id=:u)"
        edits_join = (
            "FROM edits e JOIN messages m ON m.connection_id=e.connection_id AND m.chat_id=e.chat_id "
            f"AND m.message_id=e.message_id WHERE e.connection_id IN {mine} AND COALESCE(m.from_id, 0) != :u"
        )
        # one pass over the user's messages: with a long history every extra pass is a noticeable pause for everyone
        caught = "deleted=1 AND COALESCE(from_id, 0) != :u"
        q = f"""SELECT msgs.*,
            (SELECT COUNT(*) {edits_join}) AS edits,
            EXISTS(SELECT 1 {edits_join} GROUP BY e.connection_id, e.chat_id, e.message_id HAVING COUNT(*) >= 3) AS mind,
            (SELECT COUNT(*) FROM payments WHERE user_id=:u AND refunded_at=0) AS paid,
            (SELECT COUNT(*) FROM referrals WHERE referrer_id=:u AND rewarded=1) AS refs,
            EXISTS(SELECT 1 FROM support_ratings WHERE user_id=:u) AS rated,
            EXISTS(SELECT 1 FROM ignored WHERE user_id=:u) AS ignored_any,
            (SELECT COALESCE(MAX(last_backup), 0) FROM settings WHERE user_id=:u) AS last_backup
            FROM (SELECT COUNT(*) AS saved,
                COALESCE(SUM(from_id = :u), 0) AS own,
                COALESCE(SUM({caught}), 0) AS caught_del,
                COALESCE(SUM({caught} AND media_kind IN ('photo','video','document','animation')), 0) AS caught_media,
                COALESCE(SUM({caught} AND media_kind IN ('voice','video_note')), 0) AS caught_voice,
                COUNT(DISTINCT chat_id) AS chats,
                MIN(date) AS first
                FROM messages WHERE connection_id IN {mine}) AS msgs
        """
        async with self.reader.execute(q, {"u": user_id}) as c:
            return dict(await c.fetchone())

    async def add_event(self, user_id, event, ts) -> bool:
        cur = await self.conn.execute("INSERT OR IGNORE INTO user_events VALUES (?,?,?)", (user_id, event, ts))
        await self.conn.commit()
        return cur.rowcount > 0

    async def events(self, user_id) -> set[str]:
        async with self.conn.execute("SELECT event FROM user_events WHERE user_id=?", (user_id,)) as c:
            return {r["event"] for r in await c.fetchall()}

    async def ach_get(self, user_id) -> dict:
        async with self.conn.execute("SELECT ach_id, tier FROM user_achievements WHERE user_id=?", (user_id,)) as c:
            return {r["ach_id"]: r["tier"] for r in await c.fetchall()}

    async def ach_set(self, user_id, ach_id, tier, ts):
        await self.conn.execute("INSERT OR REPLACE INTO user_achievements VALUES (?,?,?,?)", (user_id, ach_id, tier, ts))
        await self.conn.commit()

    async def ach_candidates(self) -> list[int]:
        async with self.conn.execute("SELECT user_id FROM access UNION SELECT user_id FROM connections") as c:
            return [r["user_id"] for r in await c.fetchall()]

    # ---- anonymous top ----

    async def top_join(self, user_id, nick, ts) -> bool:
        """False if the nickname is taken by someone else."""
        import sqlite3

        try:
            await self.conn.execute(
                "INSERT INTO top_nicks (user_id, nick, joined_at, nick_key) VALUES (?,?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET nick=excluded.nick, nick_key=excluded.nick_key",
                (user_id, nick, ts, " ".join(nick.casefold().split())),
            )
            await self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            # SQLite has already undone this statement. No rollback: the connection is shared, it would also
            # throw away someone else's write that is not committed yet
            await self.conn.commit()
            return False

    async def top_leave(self, user_id) -> bool:
        cur = await self.conn.execute("DELETE FROM top_nicks WHERE user_id=?", (user_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    async def top_nick(self, user_id):
        async with self.conn.execute("SELECT nick FROM top_nicks WHERE user_id=?", (user_id,)) as c:
            r = await c.fetchone()
        return r["nick"] if r else None

    async def top_board(self) -> list[dict]:
        async with self.conn.execute(
            "SELECT t.user_id, t.nick, COALESCE(SUM(a.tier), 0) AS pts, COALESCE(MAX(a.unlocked_at), t.joined_at) AS last "
            "FROM top_nicks t LEFT JOIN user_achievements a ON a.user_id=t.user_id "
            "GROUP BY t.user_id ORDER BY pts DESC, last ASC"
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def counts(self) -> dict:
        out = {}
        for t in ("connections", "messages", "users", "payments"):
            async with self.conn.execute(f"SELECT COUNT(*) FROM {t}") as c:
                out[t] = (await c.fetchone())[0]
        return out

    async def set_media_path(self, cid, chat_id, message_id, path) -> bool:
        """False if the message is gone (the user deleted their data meanwhile)."""
        cur = await self.conn.execute(
            "UPDATE messages SET media_path=? WHERE connection_id=? AND chat_id=? AND message_id=?",
            (path, cid, chat_id, message_id),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def forget_media(self, cid, chat_id, message_id):
        """The file could not be obtained: the next reply to the message tries again."""
        await self.conn.execute(
            "UPDATE messages SET media_file_id=NULL WHERE connection_id=? AND chat_id=? AND message_id=? "
            "AND media_path IS NULL",
            (cid, chat_id, message_id),
        )
        await self.conn.commit()

    async def get_message(self, cid, chat_id, message_id):
        async with self.conn.execute(
            "SELECT * FROM messages WHERE connection_id=? AND chat_id=? AND message_id=?",
            (cid, chat_id, message_id),
        ) as c:
            return await c.fetchone()

    async def mark_edited(self, cid, chat_id, message_id, old_text, ts):
        await self.conn.execute(
            "INSERT INTO edits VALUES (?,?,?,?,?)", (cid, chat_id, message_id, old_text, ts)
        )
        await self.conn.execute(
            "UPDATE messages SET edited=1 WHERE connection_id=? AND chat_id=? AND message_id=?",
            (cid, chat_id, message_id),
        )
        await self.conn.commit()

    async def mark_deleted(self, cid, chat_id, message_ids):
        await self.conn.executemany(
            "UPDATE messages SET deleted=1 WHERE connection_id=? AND chat_id=? AND message_id=?",
            [(cid, chat_id, i) for i in message_ids],
        )
        await self.conn.commit()

    async def live_messages(self, cid, chat_id) -> int:
        """How many saved messages of the chat are not deleted."""
        async with self.conn.execute(
            "SELECT COUNT(*) n FROM messages WHERE connection_id=? AND chat_id=? AND deleted=0", (cid, chat_id)
        ) as c:
            return (await c.fetchone())["n"]

    async def chats(self, user_id):
        async with self.reader.execute(
            # chat_name comes from the row with the latest date (SQLite's rule for MAX), so a renamed person has the new name
            "SELECT m.chat_id, m.chat_name, COUNT(*) n, SUM(m.deleted) d, MAX(m.date) last FROM messages m "
            "JOIN connections c ON c.id=m.connection_id WHERE c.user_id=? "
            "GROUP BY m.chat_id ORDER BY last DESC LIMIT 200",
            (user_id,),
        ) as c:
            return await c.fetchall()

    async def history(self, user_id, chat_id, limit=None, deleted_only=False):
        q = (
            "SELECT m.* FROM messages m JOIN connections c ON c.id=m.connection_id "
            "WHERE c.user_id=? AND m.chat_id=? "
        )
        if deleted_only:
            q += "AND m.deleted=1 "
        q += "ORDER BY m.date DESC"
        args = [user_id, chat_id]
        if limit:
            q += " LIMIT ?"
            args.append(limit)
        async with self.reader.execute(q, args) as c:
            rows = await c.fetchall()
        return list(reversed(rows))

    # ---- settings / ignore / backup ----

    async def get_settings(self, user_id) -> dict:
        for _ in range(2):
            async with self.conn.execute("SELECT * FROM settings WHERE user_id=?", (user_id,)) as c:
                r = await c.fetchone()
            if r:
                return dict(r)
            await self.conn.execute("INSERT OR IGNORE INTO settings (user_id) VALUES (?)", (user_id,))  # first time
            await self.conn.commit()
        raise RuntimeError(f"no settings for {user_id}")

    async def toggle_setting(self, user_id, field):
        if field not in SETTING_FIELDS:
            raise ValueError(field)
        await self.get_settings(user_id)
        await self.conn.execute(f"UPDATE settings SET {field} = 1 - {field} WHERE user_id=?", (user_id,))
        await self.conn.commit()

    async def set_last_backup(self, user_id, ts):
        await self.conn.execute("UPDATE settings SET last_backup=? WHERE user_id=?", (ts, user_id))
        await self.conn.commit()

    async def due_backups(self, now, every=86400):
        async with self.conn.execute(
            "SELECT user_id FROM settings WHERE backup_daily=1 AND last_backup <= ?", (now - every,)
        ) as c:
            return [r["user_id"] for r in await c.fetchall()]

    async def is_ignored(self, user_id, chat_id) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM ignored WHERE user_id=? AND chat_id=?", (user_id, chat_id)
        ) as c:
            return await c.fetchone() is not None

    async def set_ignored(self, user_id, chat_id, name, flag: bool):
        if flag:
            await self.conn.execute(
                "INSERT OR REPLACE INTO ignored VALUES (?,?,?)", (user_id, chat_id, name)
            )
        else:
            await self.conn.execute(
                "DELETE FROM ignored WHERE user_id=? AND chat_id=?", (user_id, chat_id)
            )
        await self.conn.commit()

    async def ignored_list(self, user_id):
        async with self.conn.execute(
            "SELECT chat_id, chat_name FROM ignored WHERE user_id=? ORDER BY chat_name", (user_id,)
        ) as c:
            return await c.fetchall()

    async def chat_name(self, user_id, chat_id) -> str:
        async with self.reader.execute(
            "SELECT m.chat_name FROM messages m JOIN connections c ON c.id=m.connection_id "
            "WHERE c.user_id=? AND m.chat_id=? ORDER BY m.date DESC LIMIT 1",
            (user_id, chat_id),
        ) as c:
            r = await c.fetchone()
        return (r["chat_name"] if r else None) or str(chat_id)

    _FILE = ("(m.media_kind IS NOT NULL AND m.media_kind<>'sticker' "
             "AND (m.media_path IS NOT NULL OR m.media_file_id IS NOT NULL))")

    async def chat_files(self, user_id, chat_id, limit, before=None) -> tuple[list[dict], int]:
        """(files of a chat, oldest first, just before the given (date, message_id); how many are still older)."""
        where = f"WHERE c.user_id=? AND m.chat_id=? AND {self._FILE} AND (m.date, m.message_id) < (?, ?)"
        base = f"FROM messages m JOIN connections c ON c.id=m.connection_id {where}"
        args = (user_id, chat_id, *(before or (1 << 62, 1 << 62)))
        async with self.reader.execute(f"SELECT m.* {base} ORDER BY m.date DESC, m.message_id DESC LIMIT ?", (*args, limit)) as c:
            rows = [dict(r) for r in await c.fetchall()]
        async with self.reader.execute(f"SELECT COUNT(*) n {base}", args) as c:
            total = (await c.fetchone())["n"]
        return rows[::-1], total - len(rows)

    async def chat_stats(self, user_id, chat_id):
        async with self.reader.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(m.deleted),0) d, COALESCE(SUM(m.edited),0) e, "
            f"COALESCE(SUM({self._FILE}),0) f "
            "FROM messages m JOIN connections c ON c.id=m.connection_id "
            "WHERE c.user_id=? AND m.chat_id=?",
            (user_id, chat_id),
        ) as c:
            return await c.fetchone()

    # ---- access / payments ----

    async def get_access(self, user_id):
        async with self.conn.execute("SELECT * FROM access WHERE user_id=?", (user_id,)) as c:
            r = await c.fetchone()
        return dict(r) if r else None

    async def start_trial(self, user_id, days, now):
        await self.conn.execute("INSERT OR IGNORE INTO access (user_id) VALUES (?)", (user_id,))
        await self.conn.execute(
            "UPDATE access SET trial_until=? WHERE user_id=? AND trial_until=0 AND paid_until=0",
            (now + days * 86400, user_id),
        )
        await self.conn.commit()

    async def add_paid(self, user_id, days, charge_id, stars, now, sub=None) -> int | None:
        """Extend the subscription. Returns new paid_until, or None for a duplicate charge.

        sub: (payload, when Telegram charges next, is it the first payment) for a payment with auto-renewal.
        """
        real_charge = charge_id
        if sub:
            known = await self.sub_by_payload(sub[0])
            async with self.conn.execute("SELECT 1 FROM payments WHERE charge_id=?", (charge_id,)) as c:
                repeated = await c.fetchone()
            if known and repeated and known["expires"] < sub[1]:
                charge_id = f"{charge_id}#{sub[1]}"  # a renewal under the old number is still a new payment
        cur = await self.conn.execute(
            "INSERT OR IGNORE INTO payments (charge_id, user_id, stars, ts) VALUES (?,?,?,?)",
            (charge_id, user_id, stars, now),
        )
        if cur.rowcount == 0:
            await self.conn.commit()
            return None
        await self.conn.execute("INSERT OR IGNORE INTO access (user_id) VALUES (?)", (user_id,))
        await self.conn.execute(
            "UPDATE access SET paid_until = MAX(?, paid_until, trial_until) + ? WHERE user_id=?",
            (now, days * 86400, user_id),
        )
        if sub:
            await self.conn.execute(
                "INSERT INTO star_subs (payload, user_id, stars, first_charge, last_charge, expires, state) "
                "VALUES (?,?,?,?,?,?,'active') ON CONFLICT(payload) DO UPDATE SET stars=excluded.stars, "
                "first_charge=CASE WHEN ? THEN excluded.first_charge ELSE first_charge END, "
                "last_charge=excluded.last_charge, expires=excluded.expires, state='active'",
                (sub[0], user_id, stars, real_charge, real_charge, sub[1], int(sub[2])),
            )
        await self.conn.commit()
        return (await self.get_access(user_id))["paid_until"]

    # ---- auto-renewal ----

    async def _sub(self, where, args) -> dict | None:
        async with self.conn.execute(f"SELECT * FROM star_subs WHERE {where} ORDER BY expires DESC LIMIT 1", args) as c:
            r = await c.fetchone()
            return dict(r) if r else None

    async def auto_sub(self, user_id, now) -> dict | None:
        """The subscription Telegram is going to renew. Long overdue: it is over, only the news about it was missed."""
        return await self._sub("user_id=? AND state='active' AND expires>?", (user_id, now - 2 * 86400))

    async def sub_by_payload(self, payload) -> dict | None:
        return await self._sub("payload=?", (payload,))

    async def sub_by_charge(self, charge_id) -> dict | None:
        charge = charge_id.split("#")[0]
        return await self._sub("first_charge=? OR last_charge=?", (charge, charge))

    async def live_subs(self, user_id, now) -> list[dict]:
        async with self.conn.execute(
            "SELECT * FROM star_subs WHERE user_id=? AND expires>?", (user_id, now - 2 * 86400)
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def sub_state(self, payload, state) -> bool:
        """True if the state has really changed."""
        cur = await self.conn.execute(
            "UPDATE star_subs SET state=? WHERE payload=? AND state<>?", (state, payload, state)
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def subs_to_remind(self, now, ahead) -> list[dict]:
        async with self.conn.execute(
            "SELECT * FROM star_subs WHERE state='active' AND expires>? AND expires<=? AND reminded<>expires",
            (now, now + ahead),
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def sub_reminded(self, payload, expires):
        await self.conn.execute("UPDATE star_subs SET reminded=? WHERE payload=?", (expires, payload))
        await self.conn.commit()

    # ---- payments / refunds ----

    async def recent_payments(self, limit=10):
        async with self.conn.execute(
            "SELECT p.rowid AS id, p.*, u.username, u.name FROM payments p "
            "LEFT JOIN users u ON u.user_id=p.user_id ORDER BY p.ts DESC LIMIT ?",
            (limit,),
        ) as c:
            return [dict(r) for r in await c.fetchall()]

    async def payment_by_id(self, pid):
        async with self.conn.execute(
            "SELECT p.rowid AS id, p.*, u.username, u.name FROM payments p "
            "LEFT JOIN users u ON u.user_id=p.user_id WHERE p.rowid=?",
            (pid,),
        ) as c:
            r = await c.fetchone()
        return dict(r) if r else None

    async def last_refundable_payment(self, user_id):
        async with self.conn.execute(
            "SELECT rowid AS id FROM payments WHERE user_id=? AND refunded_at=0 ORDER BY ts DESC LIMIT 1",
            (user_id,),
        ) as c:
            r = await c.fetchone()
        return r["id"] if r else None

    async def mark_refunded(self, charge_id, ts, days) -> bool:
        """Mark a payment refunded and take back the days it bought. Only the first call counts."""
        async with self.conn.execute("SELECT user_id FROM payments WHERE charge_id=?", (charge_id,)) as c:
            r = await c.fetchone()
        if not r:
            return False
        cur = await self.conn.execute(
            "UPDATE payments SET refunded_at=? WHERE charge_id=? AND refunded_at=0", (ts, charge_id)
        )
        if cur.rowcount == 0:
            await self.conn.commit()
            return False
        await self.conn.execute(
            "UPDATE access SET paid_until = MAX(0, paid_until - ?) WHERE user_id=?", (days * 86400, r["user_id"])
        )
        await self.conn.commit()
        return True

    async def touch_nudge(self, user_id, ts):
        await self.conn.execute("UPDATE access SET last_nudge=? WHERE user_id=?", (ts, user_id))
        await self.conn.commit()

    async def set_free(self, user_id, flag: bool, name=None):
        await self.conn.execute("INSERT OR IGNORE INTO access (user_id) VALUES (?)", (user_id,))
        await self.conn.execute(
            "UPDATE access SET free=?, name=COALESCE(?, name) WHERE user_id=?", (int(flag), name, user_id)
        )
        await self.conn.commit()

    async def free_list(self):
        async with self.conn.execute(
            "SELECT a.user_id, COALESCE(u.username, '') username, COALESCE(a.name, u.name) name "
            "FROM access a LEFT JOIN users u ON u.user_id = a.user_id WHERE a.free=1 ORDER BY name"
        ) as c:
            return await c.fetchall()

    async def stats(self, now):
        async with self.conn.execute(
            "SELECT COUNT(*) users, COALESCE(SUM(free=1),0) friends, "
            "COALESCE(SUM(paid_until>?),0) paid, "
            "COALESCE(SUM(trial_until>? AND paid_until<=? AND free=0),0) trial FROM access",
            (now, now, now),
        ) as c:
            r = dict(await c.fetchone())
        async with self.conn.execute(
            "SELECT COUNT(*) n, COALESCE(SUM(CASE WHEN refunded_at=0 THEN stars ELSE 0 END),0) stars, "
            "COALESCE(SUM(refunded_at>0),0) refunds FROM payments"
        ) as c:
            p = await c.fetchone()
        r["payments"], r["stars"], r["refunds"] = p["n"], p["stars"], p["refunds"]
        return r

    # ---- users directory (for granting access by @username) ----

    async def touch_user(self, user_id, username, name, now) -> bool:
        """Remember a user who talks to the bot. True if a pending free grant was just applied."""
        uname = username.lower() if username else None
        await self.conn.execute(
            "INSERT INTO users (user_id, username, name, last_seen) VALUES (?,?,?,?) "
            "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, name=excluded.name, "
            "last_seen=excluded.last_seen",
            (user_id, uname, name, now),
        )
        granted = False
        if uname:
            cur = await self.conn.execute("DELETE FROM pending_free WHERE username=?", (uname,))
            if cur.rowcount:
                await self.conn.execute("INSERT OR IGNORE INTO access (user_id) VALUES (?)", (user_id,))
                await self.conn.execute(
                    "UPDATE access SET free=1, name=? WHERE user_id=?", (name, user_id)
                )
                granted = True
        await self.conn.commit()
        return granted

    async def user_id_by_username(self, username):
        async with self.conn.execute(
            "SELECT user_id FROM users WHERE username=? ORDER BY last_seen DESC LIMIT 1",
            (username.lower(),),
        ) as c:
            r = await c.fetchone()
        return r["user_id"] if r else None

    async def add_pending(self, username):
        await self.conn.execute("INSERT OR IGNORE INTO pending_free VALUES (?)", (username.lower(),))
        await self.conn.commit()

    async def del_pending(self, username) -> bool:
        cur = await self.conn.execute("DELETE FROM pending_free WHERE username=?", (username.lower(),))
        await self.conn.commit()
        return cur.rowcount > 0

    async def pending_list(self):
        async with self.conn.execute("SELECT username FROM pending_free ORDER BY username") as c:
            return [r["username"] for r in await c.fetchall()]
