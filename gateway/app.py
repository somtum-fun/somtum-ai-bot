from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import pymysql
import redis

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.environ["DB_USER"]
DB_PASS = os.environ["DB_PASS"]
REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_PASS = os.getenv("REDIS_PASS") or None
PATH_RE = re.compile(r"^/discord-link/([0-9]{15,22})$")

rds = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, password=REDIS_PASS, decode_responses=True, socket_timeout=3)


def _db():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASS,
        connect_timeout=5,
        read_timeout=5,
    )


def lookup(discord_id: int) -> dict | None:
    conn = _db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT u.user_id, u.username
                FROM tomyum.discord_links l
                JOIN osu.phpbb_users u ON u.user_id = l.user_id
                WHERE l.discord_id = %s
                LIMIT 1
                """,
                (discord_id,),
            )
            row = cur.fetchone()
            if not row:
                return None
            return {"user_id": int(row[0]), "username": str(row[1])}
    finally:
        conn.close()


def online_players() -> list[dict]:
    raw = rds.hgetall("tomyum:lazer-presence") or {}
    entries: dict[int, dict] = {}
    for uid_str, val in raw.items():
        if not uid_str.isdigit():
            continue
        uid = int(uid_str)
        if uid <= 1:
            continue
        try:
            info = json.loads(val)
        except Exception:
            info = {}
        # Strip version_hash and expose only public presence fields
        entries[uid] = {
            "user_id": uid,
            "client": "lazer",
            "status": info.get("status") or "Online",
            "activity": info.get("activity") or info.get("text"),
        }
    if not entries:
        return []
    conn = _db()
    try:
        with conn.cursor() as cur:
            placeholders = ",".join(["%s"] * len(entries))
            cur.execute(
                f"SELECT user_id, username FROM osu.phpbb_users WHERE user_id IN ({placeholders})",
                list(entries.keys()),
            )
            for uid, uname in cur.fetchall():
                if int(uid) in entries:
                    entries[int(uid)]["username"] = str(uname)
    finally:
        conn.close()
    return [e for e in entries.values() if e.get("username")]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(200, {"ok": True})
            return
        if self.path == "/online":
            try:
                players = online_players()
            except Exception:
                self._json(503, {"error": "unavailable"})
                return
            self._json(200, {"online": players})
            return
        m = PATH_RE.match(self.path)
        if not m:
            self._json(404, {"error": "not_found"})
            return
        try:
            res = lookup(int(m.group(1)))
        except Exception:
            self._json(503, {"error": "unavailable"})
            return
        if not res:
            self._json(404, {"linked": False})
            return
        self._json(200, {"linked": True, **res})

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8099), Handler).serve_forever()
