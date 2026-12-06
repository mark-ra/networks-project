"""End-to-end tests of the HTTP API using FastAPI's in-process test client."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server import common, db, rest_api


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "api.db"))
    db.init_db()
    common.clear_listeners()
    app = FastAPI()
    app.include_router(rest_api.router)
    with TestClient(app) as c:
        yield c
    common.clear_listeners()


def signup(client, name):
    assert client.post("/api/register", json={"username": name, "password": "secret123"}).status_code == 201
    token = client.post("/api/login", json={"username": name, "password": "secret123"}).json()["token"]
    return {"Authorization": f"Bearer {token}"}


def msg(cid, chat_type, target, content):
    return {"client_id": cid, "chat_type": chat_type, "target": target, "content": content}


def test_register_login_and_errors(client):
    signup(client, "alice")
    assert client.post("/api/register", json={"username": "alice", "password": "secret123"}).status_code == 409
    assert client.post("/api/register", json={"username": "bobby", "password": "1"}).status_code == 400
    assert client.post("/api/login", json={"username": "alice", "password": "nope"}).status_code == 401


def test_endpoints_need_login(client):
    assert client.get("/api/users").status_code == 401
    assert client.get("/api/messages", headers={"Authorization": "Bearer fake"}).status_code == 401


def test_logout_invalidates_token(client):
    h = signup(client, "alice")
    assert client.post("/api/logout", headers=h).status_code == 200
    assert client.get("/api/users", headers=h).status_code == 401


def test_send_and_poll_with_last_seen(client):
    a, b = signup(client, "alice"), signup(client, "bobby")
    first = client.post("/api/messages", json=msg("c1", "direct", "bobby", "one"), headers=a).json()
    client.post("/api/messages", json=msg("c2", "direct", "bobby", "two"), headers=a)
    got = client.get("/api/messages?last_seen=0", headers=b).json()["messages"]
    assert [m["content"] for m in got] == ["one", "two"]
    got = client.get(f"/api/messages?last_seen={first['id']}", headers=b).json()["messages"]
    assert [m["content"] for m in got] == ["two"]
    assert set(got[0]) == {"type", "id", "client_id", "sender", "chat_type", "target", "content", "timestamp"}


def test_retry_with_same_client_id_does_not_duplicate_or_renotify(client):
    notified = []
    common.register_listener(lambda wire, who: notified.append(wire["id"]))
    a, b = signup(client, "alice"), signup(client, "bobby")
    r1 = client.post("/api/messages", json=msg("same", "direct", "bobby", "hi"), headers=a).json()
    r2 = client.post("/api/messages", json=msg("same", "direct", "bobby", "hi"), headers=a).json()
    assert r1["id"] == r2["id"]
    assert len(client.get("/api/messages", headers=b).json()["messages"]) == 1
    assert notified == [r1["id"]]  # WebSocket side told only once


def test_listener_receives_correct_recipients(client):
    seen = []
    common.register_listener(lambda wire, who: seen.append(set(who)))
    a, _ = signup(client, "alice"), signup(client, "bobby")
    client.post("/api/messages", json=msg("c1", "direct", "bobby", "hi"), headers=a)
    assert seen == [{"alice", "bobby"}]


def test_special_characters_round_trip(client):
    a, b = signup(client, "alice"), signup(client, "bobby")
    text = 'مرحبا | "q" \'s\' {a} \\ \\n \\t\nline2\ttab'
    client.post("/api/messages", json=msg("c1", "direct", "bobby", text), headers=a)
    assert client.get("/api/messages", headers=b).json()["messages"][0]["content"] == text


def test_cannot_send_to_unknown_user_or_empty_message(client):
    a = signup(client, "alice")
    assert client.post("/api/messages", json=msg("c1", "direct", "ghost", "x"), headers=a).status_code == 404
    assert client.post("/api/messages", json=msg("c2", "direct", "alice", "   "), headers=a).status_code == 400
    assert client.post("/api/messages", json={"content": "x"}, headers=a).status_code == 400


def test_group_flow_and_isolation(client):
    a, b, c, d = (signup(client, n) for n in ("alice", "bobby", "carol", "dave"))
    too_small = client.post("/api/groups", json={"name": "g", "members": ["bobby"]}, headers=a)
    assert too_small.status_code == 400
    ok = client.post("/api/groups", json={"name": "team", "members": ["bobby", "carol"]}, headers=a)
    assert ok.status_code == 201 and ok.json()["members"] == ["alice", "bobby", "carol"]
    assert client.post("/api/groups", json={"name": "team", "members": ["bobby", "carol"]}, headers=a).status_code == 409

    client.post("/api/messages", json=msg("g1", "group", "team", "hello group"), headers=a)
    client.post("/api/messages", json=msg("d1", "direct", "bobby", "private"), headers=a)

    assert [m["content"] for m in client.get("/api/messages", headers=c).json()["messages"]] == ["hello group"]
    assert [m["chat_type"] for m in client.get("/api/messages", headers=b).json()["messages"]] == ["group", "direct"]
    assert client.get("/api/messages", headers=d).json()["messages"] == []
    # outsider cannot post into the group
    assert client.post("/api/messages", json=msg("g2", "group", "team", "hack"), headers=d).status_code == 403
    assert [g["name"] for g in client.get("/api/groups", headers=c).json()["groups"]] == ["team"]
    assert client.get("/api/groups", headers=d).json()["groups"] == []
    assert client.get("/api/users", headers=a).json()["users"] == ["alice", "bobby", "carol", "dave"]
