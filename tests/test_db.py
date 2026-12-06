"""Unit tests for server/db.py. Run from the repo root with:  python -m pytest -v"""
import pytest

from server import db


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    """Every test gets its own empty database file."""
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()
    for name in ("alice", "bob", "carol", "dave"):
        db.create_user(name, "secret123")


def test_wrong_password_rejected_and_right_accepted():
    assert db.check_login("alice", "secret123")
    assert not db.check_login("alice", "wrong-password")
    assert not db.check_login("nobody", "secret123")


def test_password_is_not_stored_in_plain_text():
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username='alice'").fetchone()
    assert b"secret123" not in bytes(row["password_hash"])
    assert len(row["salt"]) == 16


def test_same_password_gives_different_hashes():
    with db.connect() as conn:
        rows = conn.execute("SELECT password_hash FROM users").fetchall()
    assert len({bytes(r["password_hash"]) for r in rows}) == 4  # salts differ


def test_registration_rules():
    with pytest.raises(ValueError, match="taken"):
        db.create_user("alice", "secret123")
    with pytest.raises(ValueError, match="password"):
        db.create_user("eve", "123")
    with pytest.raises(ValueError, match="username"):
        db.create_user("a b", "secret123")


def test_duplicate_client_id_is_saved_once():
    m1, created1 = db.save_message("c1", "alice", "direct", "bob", "hello")
    m2, created2 = db.save_message("c1", "alice", "direct", "bob", "hello")
    assert created1 and not created2
    assert m1["id"] == m2["id"]
    assert len(db.get_messages("bob")) == 1


def test_client_id_of_another_user_is_refused():
    db.save_message("c1", "alice", "direct", "bob", "hello")
    with pytest.raises(ValueError):
        db.save_message("c1", "carol", "direct", "bob", "stolen")


def test_messages_come_back_in_order_after_last_seen():
    ids = [db.save_message(f"c{i}", "alice", "direct", "bob", str(i))[0]["id"]
           for i in range(5)]
    assert ids == sorted(ids)
    got = db.get_messages("bob", last_seen=ids[1])
    assert [m["id"] for m in got] == ids[2:]


def test_history_is_available_on_a_second_device():
    """A new device has last_seen = 0 and must receive everything."""
    for i in range(3):
        db.save_message(f"c{i}", "alice", "direct", "bob", f"msg{i}")
    assert [m["content"] for m in db.get_messages("bob", 0)] == ["msg0", "msg1", "msg2"]


def test_direct_messages_are_private():
    db.save_message("c1", "alice", "direct", "bob", "secret")
    assert len(db.get_messages("alice")) == 1
    assert len(db.get_messages("bob")) == 1
    assert db.get_messages("carol") == []


def test_group_needs_three_members_and_isolation():
    with pytest.raises(ValueError):
        db.create_group("tiny", ["alice", "bob"])
    with pytest.raises(ValueError, match="unknown"):
        db.create_group("ghosts", ["alice", "bob", "zed"])
    db.create_group("team", ["alice", "bob", "carol"])
    db.save_message("g1", "alice", "group", "team", "hi team")
    assert len(db.get_messages("carol")) == 1   # member gets it
    assert db.get_messages("dave") == []        # non-member does not
    # a group message must never look like a 1-on-1 message
    assert all(m["chat_type"] == "group" for m in db.get_messages("bob"))


def test_special_characters_survive_exactly():
    text = 'مرحبا | "q" \'s\' {a} \\ \\n \\t\nline2\ttab'
    db.save_message("c1", "alice", "direct", "bob", text)
    assert db.get_messages("bob")[0]["content"] == text


def test_data_survives_a_restart():
    """Closing and reopening the database (a server restart) loses nothing."""
    db.save_message("c1", "alice", "direct", "bob", "persist me")
    db.init_db()  # what the server does again on startup
    assert db.get_messages("bob")[0]["content"] == "persist me"
    assert db.check_login("alice", "secret123")
