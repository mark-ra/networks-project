"""Shared helpers used by BOTH the HTTP API (Part 1) and the WebSocket API (Part 2).

Keeping the message format and the "new message" hook here means the two
protocols can never disagree about what a message looks like.
"""
import inspect

MAX_CONTENT_LEN = 4000
MAX_CLIENT_ID_LEN = 64


def to_wire(row):
    """Turn a database row into the Server -> Client JSON from the team contract."""
    return {
        "type": "message",
        "id": row["id"],
        "client_id": row["client_id"],
        "sender": row["sender"],
        "chat_type": row["chat_type"],
        "target": row["target"],
        "content": row["content"],  # never modified: Arabic, quotes, \n, \t stay as typed
        "timestamp": row["timestamp"],
    }


def error_wire(text):
    """Server -> Client error message."""
    return {"type": "error", "content": text}


def validate_outgoing(payload):
    """Check a Client -> Server payload. Returns the cleaned fields or raises ValueError.

    Used by HTTP POST /api/messages and should be reused by the WebSocket handler.
    """
    if not isinstance(payload, dict):
        raise ValueError("body must be a JSON object")
    client_id = payload.get("client_id")
    chat_type = payload.get("chat_type")
    target = payload.get("target")
    content = payload.get("content")
    if not isinstance(client_id, str) or not (1 <= len(client_id) <= MAX_CLIENT_ID_LEN):
        raise ValueError("client_id must be a string of 1-64 characters")
    if chat_type not in ("direct", "group"):
        raise ValueError('chat_type must be "direct" or "group"')
    if not isinstance(target, str) or not target:
        raise ValueError("target is required")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("content must not be empty")
    if len(content) > MAX_CONTENT_LEN:
        raise ValueError(f"content is longer than {MAX_CONTENT_LEN} characters")
    return client_id, chat_type, target, content  # content is NOT stripped or changed


# --------------------------------------------------------------------------
# "A new message was saved" hook.
# Part 1 (HTTP) calls notify_new_message(...) after saving. Part 2 (WebSocket)
# registers its own function once at startup with register_listener(...), e.g.
#     common.register_listener(manager.deliver)
# where deliver(wire_message, recipient_usernames) may be sync or async.
# --------------------------------------------------------------------------
_listeners = []


def register_listener(fn):
    _listeners.append(fn)


def clear_listeners():
    _listeners.clear()


async def notify_new_message(wire_message, recipient_usernames):
    for fn in list(_listeners):
        try:
            result = fn(wire_message, recipient_usernames)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:  # a broken listener must never break the HTTP send
            print(f"[common] listener {fn!r} failed: {exc!r}")
