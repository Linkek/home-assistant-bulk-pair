import asyncio
import hmac
import os
import re
import secrets
import sqlite3
import time

if __package__:
    from .core import Core
else:
    from core import Core
from pathlib import Path

from aiohttp import ClientError, ClientSession, web
from cryptography.fernet import Fernet, InvalidToken

URL = "ws://172.30.32.1:5580/ws"
BASE = Path(__file__).parent
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ-."
BAD = {12345678, 87654321, *(i * 11111111 for i in range(10))}


def manual(code):
    """Check a Matter manual code using its Verhoeff check digit."""
    if len(code) not in (11, 21) or int(code[0]) // 4 != (len(code) == 21):
        raise ValueError()
    perm = (
        "0123456789",
        "1576283094",
        "5803796142",
        "8916043527",
        "9453126870",
        "4286573901",
        "2793806415",
        "7046913258",
    )
    c = 0
    for i, d in enumerate(reversed(code)):
        v = int(perm[i % 8][int(d)])
        c = (c % 5 + (-1 if c >= 5 else 1) * (v % 5)) % 5 + 5 * ((c // 5) ^ (v // 5))
    mid = int(code[1:6])
    pin = (mid & 16383) + (int(code[6:10]) << 14)
    if (
        c
        or mid > 65535
        or pin in BAD
        or pin > 99999998
        or (len(code) == 21 and max(int(code[10:15]), int(code[15:20])) > 65535)
    ):
        raise ValueError()
    return (int(code[0]) & 3) * 4 + (mid >> 14)


def decode(code):
    if not code.startswith("MT:") or len(code) < 22 or len(code) > 512:
        raise ValueError()
    v = code[3:]
    data = bytearray()
    for i in range(0, len(v), 5):
        chunk = v[i : i + 5]
        n = sum(ALPHABET.index(c) * 38**j for j, c in enumerate(chunk))
        data.extend(n.to_bytes({5: 3, 4: 2, 2: 1}[len(chunk)], "little"))
    raw = int.from_bytes(data[:11], "little")
    vid = (raw >> 3) & 65535
    pid = (raw >> 19) & 65535
    disc = (raw >> 45) & 4095
    pin = (raw >> 57) & 134217727
    if raw & 7 or raw >> 84 or pin in BAD or pin > 99999998 or ((raw >> 35) & 3) == 3:
        raise ValueError()
    name = (
        "KAJPLATS GU10"
        if (vid, pid) == (4476, 36866)
        else ("IKEA" if vid == 4476 else "Matter") + " · " + str(pid)
    )
    return name, disc


class Fault(Exception):
    pass


TRANSPORT_ERRORS = (
    Fault,
    ClientError,
    OSError,
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
    AttributeError,
    InvalidToken,
)


async def rpc(cmd=None, **args):
    async with (
        asyncio.timeout(
            240 if cmd == "commission_with_code" else 35 if cmd == "discover" else 12
        ),
        ClientSession() as c,
        c.ws_connect(URL, max_msg_size=32000000) as ws,
    ):
        info = await ws.receive_json()
        if not cmd:
            return info
        mid = secrets.token_hex(8)
        await ws.send_json({"command": cmd, "message_id": mid, "args": args})
        while True:
            m = await ws.receive_json()
            if m.get("message_id") != mid:
                continue
            if "result" not in m:
                raise Fault()
            return m["result"]


def lights(nodes):
    result = []
    for n in nodes:
        attrs = n["attributes"]
        for k in attrs:
            if k.endswith("/6/0"):
                ep = k.split("/")[0]
                if (
                    ep.isdecimal()
                    and any(a.startswith(ep + "/3/") for a in attrs)
                    and any(a.startswith(ep + "/8/") for a in attrs)
                ):
                    result.append(
                        {
                            "node": n["node_id"],
                            "ep": int(ep),
                            "name": attrs.get("0/40/3") or "Light",
                            "online": n["available"],
                        }
                    )
    return result


class Queue:
    def __init__(self, path):
        self.db = sqlite3.connect(path / "queue.db", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.sql = self.db.execute
        self.sql("PRAGMA secure_delete=ON")
        self.sql(
            "CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY AUTOINCREMENT,tag TEXT UNIQUE,secret BLOB,name TEXT,disc INTEGER,status TEXT,note TEXT,node INTEGER)"
        )
        if "mode" not in [r[1] for r in self.sql("PRAGMA table_info(jobs)")]:
            self.sql("ALTER TABLE jobs ADD COLUMN mode TEXT DEFAULT 'label'")
        self.core = Core()
        self.nearby = []
        self.scanning = False
        self.fresh = 0
        self.online = False
        key = path / "queue.key"
        if not key.exists() and not self.sql("SELECT 1 FROM jobs LIMIT 1").fetchone():
            key.write_bytes(Fernet.generate_key())
        self.key = key.read_bytes()
        self.cipher = Fernet(self.key)
        self.sql(
            "UPDATE jobs SET status='Check',note='Interrupted. Check paired devices before retrying.' WHERE status='Pairing'"
        )
        self.task = None
        self.stop = False
        self.ready = False
        self.why = "Checking Matter Server"
        self.bulbs = []

    def running(self):
        return bool(self.task and not self.task.done())

    def state(self):
        return {
            "core": self.core.state(),
            "nearby": self.nearby if self.fresh > time.monotonic() else [],
            "scanning": self.scanning,
            "online": self.online,
            "running": self.running(),
            "stopping": self.stop and self.running(),
            "ready": self.ready,
            "why": self.why,
            "bulbs": self.bulbs,
            "jobs": [
                dict(r)
                for r in self.sql(
                    "SELECT id,name,disc,status,note,node,mode FROM jobs ORDER BY id"
                )
            ],
        }

    def add(self, code, mode="label"):
        try:
            code = code.strip().upper()
            if mode not in ("label", "share") or len(code) > 512:
                raise ValueError()
            if re.fullmatch(r"[0-9 -]+", code):
                code = re.sub(r"[ -]", "", code)
                disc = manual(code)
                name = "Matter manual code"
            else:
                name, disc = decode(code)
        except (ValueError, KeyError, OverflowError, AttributeError):
            return "Scan a Matter QR or use a valid 11 or 21 digit Matter code."
        tag = hmac.digest(self.key, code.encode(), "sha256").hex()
        cur = self.sql(
            "INSERT OR IGNORE INTO jobs(tag,secret,name,disc,mode,status,note) VALUES(?,?,?,?,?,'Ready','')",
            (tag, self.cipher.encrypt(code.encode()), name, disc, mode),
        )
        if not cur.rowcount:
            return "Already saved · #" + str(
                self.sql("SELECT id FROM jobs WHERE tag=?", (tag,)).fetchone()[0]
            )
        return f"Saved #{cur.lastrowid} · {name}"

    async def poll(self):
        while True:
            try:
                info = await rpc()
                self.online = True
                self.why = (
                    "Enable Bluetooth proxy in Matter Server"
                    if not (
                        info.get("bluetooth_enabled") or info.get("ble_proxy_enabled")
                    )
                    else "Set Thread credentials in Matter Server"
                    if not (
                        info.get("thread_credentials_set")
                        or info.get("wifi_credentials_set")
                    )
                    else ""
                )
                self.ready = not self.why
                self.bulbs = lights(await rpc("get_nodes"))
            except TRANSPORT_ERRORS:
                self.online = False
                self.ready = False
                self.why = "Waiting for Matter Server"
            await asyncio.sleep(10)

    async def discover(self):
        try:
            rows = await rpc("discover")
            self.nearby = [
                {
                    "disc": r.get("long_discriminator"),
                    "vendor": r.get("vendor_id"),
                    "product": r.get("product_id"),
                }
                for r in rows
                if isinstance(r.get("long_discriminator"), int)
            ]
            self.fresh = time.monotonic() + 90
            return f"Found {len(self.nearby)} Matter devices advertising setup."
        except TRANSPORT_ERRORS:
            return "Discovery did not complete. You can still add codes."
        finally:
            self.scanning = False

    async def run(self, ids):
        for i in ids:
            if self.stop:
                break
            row = self.sql(
                "SELECT secret,mode FROM jobs WHERE id=? AND status='Ready'", (i,)
            ).fetchone()
            if not row:
                continue
            self.sql("UPDATE jobs SET status='Pairing',note='' WHERE id=?", (i,))
            try:
                info = await rpc()
                share = row["mode"] == "share"
                if not share and (
                    not (
                        info.get("thread_credentials_set")
                        or info.get("wifi_credentials_set")
                    )
                    or not (
                        info.get("ble_proxy_enabled") or info.get("bluetooth_enabled")
                    )
                ):
                    raise ConnectionError()
                opts = (
                    {"discovery_timeout_s": 40}
                    if info.get("schema_version", 0) >= 14
                    else {}
                )
                res = await rpc(
                    "commission_with_code",
                    code=self.cipher.decrypt(row[0]).decode(),
                    network_only=share,
                    **opts,
                )
                node = int(res["node_id"])
            except Fault:
                self.sql(
                    "UPDATE jobs SET status='Retry',note=? WHERE id=?",
                    (
                        "Try a new sharing code from the original app."
                        if share
                        else "Check Bluetooth range and pairing mode. Already added? Use a sharing code.",
                        i,
                    ),
                )
            except TRANSPORT_ERRORS:
                self.sql(
                    "UPDATE jobs SET status='Check',note=? WHERE id=?",
                    (
                        "Result unknown. Check Home Assistant before retrying. Queue paused.",
                        i,
                    ),
                )
                break
            else:
                self.sql(
                    "UPDATE jobs SET status='Paired',secret=NULL,node=?,note='' WHERE id=?",
                    (node, i),
                )
            if i != ids[-1]:
                await asyncio.sleep(1)

    async def action(self, d):
        op = d.get("op")
        i = d.get("id")
        if op == "add":
            return self.add(d.get("code", ""), d.get("mode", "label"))
        if op == "join" and d.get("confirm") is True:
            return await self.core.permit(120)
        if op == "close_join":
            return await self.core.permit(0)
        if op == "discover" and not self.running() and not self.scanning:
            self.scanning = True
            return await self.discover()
        if op == "stop":
            self.stop = True
            return "Stopping after the current device."
        if op == "identify":
            if not any(
                b["node"] == i and b["ep"] == d.get("ep") and b["online"]
                for b in self.bulbs
            ):
                return "Light unavailable"
            try:
                await rpc(
                    "device_command",
                    node_id=i,
                    endpoint_id=d["ep"],
                    cluster_id=3,
                    command_name="Identify",
                    payload={"identifyTime": 5},
                )
                return f"Identify sent to light {i}"
            except TRANSPORT_ERRORS:
                return "Identify failed. Check whether the bulb has power."
        if self.running():
            return "Wait for the current batch to finish."
        if op == "remove":
            self.sql("DELETE FROM jobs WHERE id=?", (i,))
            return "Removed from queue only"
        if op == "retry":
            self.sql(
                "UPDATE jobs SET status='Ready',note='' WHERE id=? AND status IN ('Retry','Check')",
                (i,),
            )
            return "Queued for next batch"
        if op == "retry_all":
            self.sql("UPDATE jobs SET status='Ready',note='' WHERE status='Retry'")
            return "Failed entries queued for the next run."
        if op == "start":
            if self.scanning:
                return "Wait for discovery to finish."
            seen = (
                {x["disc"] for x in self.nearby}
                if self.fresh > time.monotonic()
                else set()
            )
            rows = self.sql(
                "SELECT id,mode,disc FROM jobs WHERE status='Ready' ORDER BY id"
            )
            ids = [
                r["id"]
                for r in sorted(
                    rows, key=lambda r: (r["mode"] != "share", r["disc"] not in seen)
                )
                if self.ready or (self.online and r["mode"] == "share")
            ]
            if not ids:
                return self.why or "Nothing queued"
            self.stop = False
            self.task = asyncio.create_task(self.run(ids))
            return f"Started {len(ids)} · You can close this page."
        return ""


def create(path):
    q = Queue(path)

    @web.middleware
    async def guard(req, handler):
        if req.remote != "172.30.32.2":
            raise web.HTTPForbidden()
        res = await handler(req)
        res.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob:; base-uri 'none'; form-action 'none'",
            }
        )
        return res

    app = web.Application(middlewares=[guard], client_max_size=4096)

    async def life(app):
        poll = asyncio.create_task(q.poll())
        core = asyncio.create_task(q.core.monitor())
        yield
        poll.cancel()
        core.cancel()
        if q.running():
            q.task.cancel()
        await asyncio.gather(
            poll, core, *([q.task] if q.task else []), return_exceptions=True
        )
        q.db.close()

    app.cleanup_ctx.append(life)

    async def files(req):
        return web.FileResponse(
            BASE / ("jsQR.js" if req.path == "/jsQR.js" else "index.html")
        )

    async def api(req):
        if req.headers.get("X-Queue") != "1":
            raise web.HTTPForbidden()
        try:
            d = await req.json()
            if not isinstance(d, dict) or not isinstance(d.get("id", 0), int):
                raise TypeError()
            msg = await q.action(d)
            return web.json_response(dict(**q.state(), message=msg))
        except (*TRANSPORT_ERRORS, sqlite3.Error, OverflowError):
            return web.json_response(
                {"error": "Could not save this action. Check the queue."}, status=400
            )

    app.router.add_get("/", files)
    app.router.add_get("/jsQR.js", files)
    app.router.add_post("/api", api)
    return app


if __name__ == "__main__":
    os.umask(0o077)
    web.run_app(create(Path("/data")), port=8099, host="0.0.0.0", access_log=None)
