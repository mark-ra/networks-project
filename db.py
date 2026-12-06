"""Part 1 - SQLite storage: users, login sessions, groups and messages.

Every function opens its own short-lived connection, so it is safe to call
from several threads (FastAPI runs these in a thread pool).

Functions raise ValueError("clear message") for bad input; the REST layer
turns that into an HTTP 400 response.
"""
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

# The database file lives in the repo root and survives server restarts.
# Tests override DB_PATH to use a temporary file.
DB_PATH = os.environ.get(
    "CHAT_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "chat.db"),
)

MIN_PASSWORD_LEN = 6
MIN_GROUP_MEMBERS = 3
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username      TEXT PRIMARY KEY,
    salt          BLOB NOT NULL,
    password_hash BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token    TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(username)
);
CREATE TABLE IF NOT EXISTS groups (
    name TEXT PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS group_members (
    group_name TEXT NOT NULL REFERENCES groups(name),
    username   TEXT NOT NULL REFERENCES users(username),
    PRIMARY KEY (group_name, username)
);
CREATE TABLE IF NOT EXISTS messages (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id TEXT NOT NULL UNIQUE,
    sender    TEXT NOT NULL REFERENCES users(username),
    chat_type TEXT NOT NULL CHECK (chat_type IN ('direct', 'group')),
    target    TEXT NOT NULL,
    content   TEXT NOT NULL,
    timestamp TEXT NOT NULL
);
"""


# --------------------------------------------------------------------------
# Connection helpers
# --------------------------------------------------------------------------
@contextmanager
def connect():
    """Open a connection; commit on success, roll back on error, always close."""
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db():
    """Create the tables if they do not exist yet (safe to call on every start)."""
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
        conn.executescript(SCHEMA)


# --------------------------------------------------------------------------
# Users and login
# --------------------------------------------------------------------------
def _hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1)


def create_user(username, password):
    """Register a user. Raises ValueError with a clear message if invalid."""
    if not isinstance(username, str) or not USERNAME_RE.match(username):
        raise ValueError("username must be 3-20 letters, digits or underscores")
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LEN} characters")
    salt = os.urandom(16)  # random per-user salt
    try:
        with connect() as conn:
            conn.execute("INSERT INTO users VALUES (?, ?, ?)",
                         (username, salt, _hash(password, salt)))
    except sqlite3.IntegrityError:
        raise ValueError("username already taken") from None


def check_login(username, password):
    """True only if the user exists and the password matches."""
    if not isinstance(username, str) or not isinstance(password, str):
        return False
    with connect() as conn:
        row = conn.execute("SELECT salt, password_hash FROM users WHERE username = ?",
                           (username,)).fetchone()
    if row is None:
        return False
    # compare_digest avoids leaking information through comparison timing
    return hmac.compare_digest(row["password_hash"], _hash(password, row["salt"]))


def user_exists(username):
    with connect() as conn:
        return conn.execute("SELECT 1 FROM users WHERE username = ?",
                            (username,)).fetchone() is not None


def list_users():
    with connect() as conn:
        return [r["username"] for r in
                conn.execute("SELECT username FROM users ORDER BY username")]


# --------------------------------------------------------------------------
# Sessions (login tokens)
# --------------------------------------------------------------------------
def create_session(username):
    """Make a random token for a logged-in user. The phone sends it on every request."""
    token = secrets.token_urlsafe(32)
    with connect() as conn:
        conn.execute("INSERT INTO sessions VALUES (?, ?)", (token, username))
    return token


def user_for_token(token):
    """Return the username that owns this token, or None."""
    if not token:
        return None
    with connect() as conn:
        row = conn.execute("SELECT username FROM sessions WHERE token = ?",
                           (token,)).fetchone()
    return row["username"] if row else None


def delete_session(token):
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


# --------------------------------------------------------------------------
# Groups
# --------------------------------------------------------------------------
def create_group(name, members):
    """Create a group. `members` must already include the creator.

    Needs at least 3 distinct existing users. Raises ValueError otherwise.
    """
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 30):
        raise ValueError("group name must be 1-30 characters")
    name = name.strip()
    members = set(members)
    if len(members) < MIN_GROUP_MEMBERS:
        raise ValueError(f"a group needs at least {MIN_GROUP_MEMBERS} different members")
    unknown = [m for m in members if not user_exists(m)]
    if unknown:
        raise ValueError("unknown user(s): " + ", ".join(sorted(unknown)))
    try:
        with connect() as conn:  # one transaction: group + all members, or nothing
            conn.execute("INSERT INTO groups VALUES (?)", (name,))
            conn.executemany("INSERT INTO group_members VALUES (?, ?)",
                             [(name, m) for m in sorted(members)])
    except sqlite3.IntegrityError:
        raise ValueError("group name already taken") from None
    return name


def group_exists(name):
    with connect() as conn:
        return conn.execute("SELECT 1 FROM groups WHERE name = ?",
                            (name,)).fetchone() is not None


def is_member(group_name, username):
    with connect() as conn:
        return conn.execute(
            "SELECT 1 FROM group_members WHERE group_name = ? AND username = ?",
            (group_name, username)).fetchone() is not None


def group_members(group_name):
    with connect() as conn:
        return [r["username"] for r in conn.execute(
            "SELECT username FROM group_members WHERE group_name = ? ORDER BY username",
            (group_name,))]


def list_groups(username):
    """Groups this user belongs to, each as {"name": ..., "members": [...]}."""
    with connect() as conn:
        names = [r["group_name"] for r in conn.execute(
            "SELECT group_name FROM group_members WHERE username = ? ORDER BY group_name",
            (username,))]
    return [{"name": n, "members": group_members(n)} for n in names]


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------
def recipients(msg):
    """Usernames who are allowed to receive this stored message (for routing)."""
    if msg["chat_type"] == "direct":
        return {msg["sender"], msg["target"]}
    return set(group_members(msg["target"]))


def save_message(client_id, sender, chat_type, target, content):
    """Save a message exactly once.

    Returns (message_dict, created). `created` is False when the same
    client_id was already stored (a retry): the original row is returned and
    nothing new is written, which is how we guarantee no duplicates.

    The caller must already have checked that the target exists and that the
    sender may write to it (see rest_api.send_message).
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO messages "
            "(client_id, sender, chat_type, target, content, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(client_id) DO NOTHING",
            (client_id, sender, chat_type, target, content, now))
        created = cur.rowcount == 1
        row = conn.execute("SELECT * FROM messages WHERE client_id = ?",
                           (client_id,)).fetchone()
    msg = dict(row)
    if msg["sender"] != sender:  # someone else's client_id: refuse, never leak
        raise ValueError("client_id already used")
    return msg, created


def get_messages(username, last_seen=0, limit=100):
    """Messages this user may see with id > last_seen, oldest first.

    - direct: only if the user is the sender or the target
    - group:  only if the user is a member of that group
    This is what keeps 1-on-1 chats and groups strictly isolated.
    """
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE id > ? AND ("
            " (chat_type = 'direct' AND (sender = ? OR target = ?)) OR"
            " (chat_type = 'group' AND target IN"
            "   (SELECT group_name FROM group_members WHERE username = ?))"
            ") ORDER BY id LIMIT ?",
            (last_seen, username, username, username, limit)).fetchall()
    return [dict(r) for r in rows]
