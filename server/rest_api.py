"""Part 1 - HTTP REST API (Protocol A: HTTP + 1-second polling).

Part 2's main.py plugs this in with:
    from server import db, rest_api
    db.init_db()
    app.include_router(rest_api.router)

Every endpoint except register/login needs the header:
    Authorization: Bearer <token>      (the token comes from /api/login)
"""
import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query

from server import common, db

router = APIRouter(prefix="/api")


async def run_db(fn, *args):
    """Run a blocking database call in a worker thread so the event loop (and
    every other phone) is never frozen while SQLite or scrypt is working."""
    return await asyncio.to_thread(fn, *args)


def bad_request(exc):
    return HTTPException(status_code=400, detail=str(exc))


# --------------------------------------------------------------------------
# Authentication helpers
# --------------------------------------------------------------------------
def _bearer_token(authorization):
    if authorization and authorization.startswith("Bearer "):
        return authorization[len("Bearer "):].strip()
    return None


async def current_user(authorization: Optional[str] = Header(default=None)):
    """Dependency: returns the logged-in username or answers 401."""
    username = await run_db(db.user_for_token, _bearer_token(authorization))
    if username is None:
        raise HTTPException(status_code=401, detail="not logged in")
    return username


# --------------------------------------------------------------------------
# Register / login / logout
# --------------------------------------------------------------------------
@router.post("/register", status_code=201)
async def register(body: dict):
    try:
        await run_db(db.create_user, body.get("username"), body.get("password"))
    except ValueError as exc:
        # "username already taken" is a conflict, the rest are bad input
        code = 409 if "taken" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from None
    return {"ok": True, "username": body["username"]}


@router.post("/login")
async def login(body: dict):
    username, password = body.get("username"), body.get("password")
    if not await run_db(db.check_login, username, password):
        # same message for "no such user" and "wrong password" on purpose
        raise HTTPException(status_code=401, detail="wrong username or password")
    token = await run_db(db.create_session, username)
    return {"token": token, "username": username}


@router.post("/logout")
async def logout(authorization: Optional[str] = Header(default=None),
                 user: str = Depends(current_user)):
    await run_db(db.delete_session, _bearer_token(authorization))
    return {"ok": True}


# --------------------------------------------------------------------------
# Messages
# --------------------------------------------------------------------------
@router.post("/messages")
async def send_message(body: dict, user: str = Depends(current_user)):
    """Send a message. Retrying with the same client_id is safe (no duplicate)."""
    try:
        client_id, chat_type, target, content = common.validate_outgoing(body)
    except ValueError as exc:
        raise bad_request(exc) from None

    # Is the sender allowed to write to this target?
    if chat_type == "direct":
        if not await run_db(db.user_exists, target):
            raise HTTPException(status_code=404, detail="no such user")
    else:
        if not await run_db(db.group_exists, target):
            raise HTTPException(status_code=404, detail="no such group")
        if not await run_db(db.is_member, target, user):
            raise HTTPException(status_code=403, detail="you are not a member of this group")

    try:
        msg, created = await run_db(db.save_message, client_id, user, chat_type, target, content)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    wire = common.to_wire(msg)
    if created:  # a retry of an already-saved message is NOT pushed again
        recipients = await run_db(db.recipients, msg)
        await common.notify_new_message(wire, recipients)  # tell the WebSocket side
    return wire


@router.get("/messages")
async def get_messages(last_seen: int = Query(0, ge=0),
                       limit: int = Query(100, ge=1, le=500),
                       user: str = Depends(current_user)):
    """Polling endpoint: everything with id > last_seen that this user may see."""
    rows = await run_db(db.get_messages, user, last_seen, limit)
    return {"messages": [common.to_wire(r) for r in rows]}


# --------------------------------------------------------------------------
# Users and groups
# --------------------------------------------------------------------------
@router.get("/users")
async def get_users(user: str = Depends(current_user)):
    return {"users": await run_db(db.list_users)}


@router.get("/groups")
async def get_groups(user: str = Depends(current_user)):
    return {"groups": await run_db(db.list_groups, user)}


@router.post("/groups", status_code=201)
async def post_group(body: dict, user: str = Depends(current_user)):
    members = body.get("members")
    if not isinstance(members, list) or not all(isinstance(m, str) for m in members):
        raise HTTPException(status_code=400, detail="members must be a list of usernames")
    members = set(members) | {user}  # the creator is always a member
    try:
        name = await run_db(db.create_group, body.get("name"), members)
    except ValueError as exc:
        code = 409 if "taken" in str(exc) else 400
        raise HTTPException(status_code=code, detail=str(exc)) from None
    return {"name": name, "members": sorted(members)}
