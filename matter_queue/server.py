import asyncio
import hmac
import json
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


def decode(code, details=False, numeric=False):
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
    if numeric:
        long = bool((raw >> 35) & 3)
        head = (disc >> 10) + (4 if long else 0)
        middle = (((disc >> 8) & 3) << 14) | (pin & 16383)
        prefix = f"{head}{middle:05d}{pin >> 14:04d}" + (
            f"{vid:05d}{pid:05d}" if long else ""
        )
        for digit in "0123456789":
            try:
                manual(prefix + digit)
                return prefix + digit
            except ValueError:
                continue
        raise ValueError()
    name = (
        "KAJPLATS GU10"
        if (vid, pid) == (4476, 36866)
        else ("IKEA" if vid == 4476 else "Matter") + " · " + str(pid)
    )
    return (name, disc, vid, pid) if details else (name, disc)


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
                raise Fault(m.get("reason"))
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
        for field in ("vendor", "product", "attempts", "retain"):
            if field not in [r[1] for r in self.sql("PRAGMA table_info(jobs)")]:
                self.sql(f"ALTER TABLE jobs ADD COLUMN {field} INTEGER DEFAULT 0")
        if "phone" not in [r[1] for r in self.sql("PRAGMA table_info(jobs)")]:
            self.sql("ALTER TABLE jobs ADD COLUMN phone TEXT")
        self.phone_busy = False
        self.core = Core()
        self.nodes = []
        self.ble = []
        self.ble_ok = None
        self.last_view = time.monotonic()
        self.active_since = 0
        self.phase = ""
        self.limit = 1
        self.parallel_supported = False
        self.slowdown = False
        self.removing = False
        self.node_lock = asyncio.Lock()
        self.deadline = 0
        self.planned = 0
        self.finished = 0
        self.nearby = []
        self.scanning = False

        self.online = False
        key = path / "queue.key"
        if not key.exists() and not self.sql("SELECT 1 FROM jobs LIMIT 1").fetchone():
            key.write_bytes(Fernet.generate_key())
        self.key = key.read_bytes()
        self.cipher = Fernet(self.key)
        self.sql(
            "UPDATE jobs SET status='Check',note='Interrupted. Check paired devices before retrying.' WHERE status='Pairing'"
        )
        for row in self.sql(
            "SELECT id,secret FROM jobs WHERE vendor=0 AND secret IS NOT NULL AND name!='Matter manual code'"
        ).fetchall():
            try:
                _, _, vendor, product = decode(
                    self.cipher.decrypt(row["secret"]).decode(), True
                )
                self.sql(
                    "UPDATE jobs SET vendor=?,product=? WHERE id=?",
                    (vendor, product, row["id"]),
                )
            except (*TRANSPORT_ERRORS, OverflowError):
                continue
        self.task = None
        self.stop = False
        self.ready = False
        self.why = "Checking Matter Server"
        self.bulbs = []

    def running(self):
        return bool(self.task and not self.task.done())

    async def watch(self):
        while True:
            if os.getenv("SUPERVISOR_TOKEN") and (
                self.running() or time.monotonic() - self.last_view < 15
            ):
                try:
                    self.ble = await self.core.advertisements()
                    self.ble_ok = True
                except TRANSPORT_ERRORS:
                    self.ble_ok = False
            await asyncio.sleep(5)

    def sightings(self):
        now = time.monotonic()
        result = []
        for x in self.ble + self.nearby:
            age = max(0, int(now - x["seen"]))
            if age > 900:
                continue
            live = (
                age < (25 if x["source"] == "Bluetooth" else 60) and x.get("mode") != 0
            )
            result.append({**x, "age": age, "live": live})
        return sorted(result, key=lambda x: (not x["live"], x["age"]))

    @staticmethod
    def matches(j, x):
        if j["name"] == "Matter manual code":
            return x["disc"] >> 8 == j["disc"]
        return j["disc"] == x["disc"] and all(
            not j[k] or not x.get(k) or j[k] == x[k] for k in ("vendor", "product")
        )

    def state(self):
        self.last_view = time.monotonic()
        near = self.sightings()
        jobs = [
            dict(r)
            for r in self.sql(
                "SELECT id,name,disc,status,note,node,mode,vendor,product,attempts,retain,phone,secret IS NOT NULL AS stored FROM jobs ORDER BY id"
            )
        ]
        known = {x["node"]: x for x in self.nodes}
        for j in jobs:
            previous = j.pop("phone")
            if previous:
                j["candidates"] = (
                    self.candidates(j, json.loads(previous)) if self.online else []
                )
            j["short"] = j["name"] == "Matter manual code"
            j["seen"] = next(
                (x["age"] for x in near if x["live"] and self.matches(j, x)), None
            )
            last = next((x for x in near if self.matches(j, x)), None)
            if last:
                j["last_seen"] = last["age"]
                j["signal"] = last.get("signal")
            if j["node"] in known and self.online:
                j["connected"] = known[j["node"]]["online"]
        for x in near:
            x["jobs"] = [
                j["id"] for j in jobs if j["status"] != "Paired" and self.matches(j, x)
            ]
            del x["seen"]
        return {
            "core": self.core.state(),
            "nearby": near,
            "bluetooth": self.ble_ok,
            "nodes": self.nodes,
            "removing": self.removing,
            "parallel": self.parallel_supported,
            "slowdown": self.slowdown,
            "limit": self.limit,
            "phase": self.phase if self.running() else "",
            "elapsed": int(time.monotonic() - self.active_since)
            if self.running() and self.active_since
            else 0,
            "finished": self.finished,
            "planned": self.planned,
            "watching": bool(self.running() and self.deadline),
            "remaining": max(0, int(self.deadline - time.monotonic()))
            if self.running()
            else 0,
            "scanning": self.scanning,
            "online": self.online,
            "running": self.running(),
            "stopping": self.stop and self.running(),
            "ready": self.ready,
            "why": self.why,
            "bulbs": self.bulbs,
            "jobs": jobs,
        }

    def add(self, code, mode="label"):
        try:
            code = code.strip().upper()
            if mode not in ("label", "share") or len(code) > 512:
                raise ValueError()
            if re.fullmatch(r"[0-9 -]+", code):
                code = re.sub(r"[ -]", "", code)
                vendor = product = 0
                disc = manual(code)
                name = "Matter manual code"
            else:
                name, disc, vendor, product = decode(code, True)
        except (ValueError, KeyError, OverflowError, AttributeError):
            return "Scan a Matter QR or use a valid 11 or 21 digit Matter code."
        tag = hmac.digest(self.key, code.encode(), "sha256").hex()
        cur = self.sql(
            "INSERT OR IGNORE INTO jobs(tag,secret,name,disc,mode,status,note,vendor,product) VALUES(?,?,?,?,?,'Ready','',?,?)",
            (
                tag,
                self.cipher.encrypt(code.encode()),
                name,
                disc,
                mode,
                vendor,
                product,
            ),
        )
        if not cur.rowcount:
            job = self.sql(
                "SELECT id,status,node FROM jobs WHERE tag=?", (tag,)
            ).fetchone()
            if job["status"] == "Removed":
                self.sql(
                    "UPDATE jobs SET secret=?,mode=?,retain=0,status='Ready',note='',attempts=0 WHERE id=?",
                    (self.cipher.encrypt(code.encode()), mode, job["id"]),
                )
                return f"Saved #{job['id']} · {name}"
            if job["status"] == "Paired":
                current = next(
                    (x for x in self.nodes if x["node"] == job["node"]), None
                )
                status = (
                    ("online" if current["online"] else "offline")
                    if current and self.online
                    else "check Home Assistant"
                )
                return f"Already paired here · Node {job['node']} · {status}"
            return f"Already saved · #{job['id']} · {job['status']}"
        return f"Saved #{cur.lastrowid} · {name}"

    def reveal(self, i):
        row = self.sql("SELECT secret FROM jobs WHERE id=?", (i,)).fetchone()
        if not row or not row[0]:
            return {}
        code = self.cipher.decrypt(row[0]).decode()
        return {
            "code": code,
            "number": decode(code, numeric=True) if code.startswith("MT:") else code,
        }

    def node_token(self, n):
        identity = (
            self.core.fabric,
            n["node_id"],
            n.get("date_commissioned"),
            n.get("available"),
            n.get("is_bridge"),
            n.get("attributes", {}).get("0/40/18"),
        )
        return hmac.digest(self.key, repr(identity).encode(), "sha256").hex()

    def update_nodes(self, nodes):
        self.bulbs = lights(nodes)
        self.nodes = [
            {
                "node": n["node_id"],
                "token": self.node_token(n),
                "online": bool(n["available"]),
                "name": n["attributes"].get("0/40/3") or "Matter device",
                "vendor": n["attributes"].get("0/40/1") or "",
                "vid": n["attributes"].get("0/40/2"),
                "pid": n["attributes"].get("0/40/4"),
                "version": n["attributes"].get("0/40/10") or "",
                "bridge": bool(n.get("is_bridge")),
            }
            for n in nodes
        ]

    async def remove_node(self, d):
        i = d.get("id")
        if (
            type(i) is not int
            or d.get("confirm") is not True
            or not self.online
            or self.scanning
            or self.removing
            or self.running()
        ):
            return "Cannot remove this device right now."
        self.removing = True
        try:
            async with self.node_lock:
                info = await rpc()
                nodes = await rpc("get_nodes")
                node = next((x for x in nodes if x["node_id"] == i), None)
                if (
                    not node
                    or node.get("is_bridge") is not False
                    or self.core.fabric is None
                    or info.get("compressed_fabric_id") != self.core.fabric
                    or i == info.get("controller_node_id")
                    or not node.get("date_commissioned")
                    or d.get("token") != self.node_token(node)
                ):
                    return (
                        "Device changed or protected. Refresh and check Home Assistant."
                    )
                await rpc("remove_node", node_id=i)
                nodes = await rpc("get_nodes")
                self.update_nodes(nodes)
                if any(x["node_id"] == i for x in nodes):
                    return "Removal not confirmed. Check Home Assistant."
                self.sql(
                    "UPDATE jobs SET status='Removed',note='Removed from Matter Server. Check pairing mode before adding again.',node=NULL WHERE node=? AND status='Paired'",
                    (i,),
                )
                return f"Removed node {i} from Matter Server. Home Assistant may take a moment to refresh."
        except TRANSPORT_ERRORS:
            return "Removal not confirmed. Check Home Assistant before retrying."
        finally:
            self.removing = False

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
                self.core.fabric = info.get("compressed_fabric_id")
                self.parallel_supported = info.get("schema_version", 0) >= 15
                async with self.node_lock:
                    self.update_nodes(await rpc("get_nodes"))
            except TRANSPORT_ERRORS:
                self.online = False
                self.ready = False
                self.why = "Waiting for Matter Server"
            await asyncio.sleep(5 if self.running() else 10)

    async def discover(self):
        try:
            rows = await rpc("discover")
            self.nearby = [
                {
                    "disc": r.get("long_discriminator"),
                    "vendor": r.get("vendor_id"),
                    "product": r.get("product_id"),
                    "mode": r.get("commissioning_mode"),
                    "source": "Matter Server",
                    "seen": time.monotonic(),
                }
                for r in rows
                if isinstance(r.get("long_discriminator"), int)
            ]

            return f"Found {len(self.nearby)} Matter devices advertising setup."
        except TRANSPORT_ERRORS:
            return "Discovery did not complete. You can still add codes."
        finally:
            self.scanning = False

    async def fixture(self, rows, started):
        try:
            await self.run([j["id"] for j in rows], fixture=started)
        finally:
            self.deadline = 0

    async def run(self, ids, fast=False, fixture=None):
        self.planned = len(ids)
        self.finished = 0
        pending = list(ids)
        second = []
        active = {}
        rows = {
            r["id"]: r
            for r in self.sql(
                "SELECT id,mode,name,disc,vendor,product FROM jobs WHERE status IN ('Ready','Retry')"
            )
        }

        def qr(j):
            return j["mode"] == "label" and j["name"] != "Matter manual code"

        try:
            async with asyncio.TaskGroup() as group:
                while pending or second or active:
                    expired = fixture is not None and time.monotonic() >= self.deadline
                    if not active and (self.stop or expired):
                        break
                    if not pending and not active:
                        pending, second = second, []
                        fast = False
                    signals = [
                        x
                        for x in self.sightings()
                        if x["live"]
                        and (
                            fixture is None
                            or (x["source"] == "Bluetooth" and x["seen"] >= fixture)
                        )
                    ]
                    candidates = []
                    for i in pending:
                        j = rows[i]
                        if active and (
                            not qr(j)
                            or any(
                                not qr(rows[k]) or rows[k]["disc"] == j["disc"]
                                for k in active
                            )
                        ):
                            continue
                        hits = [x for x in signals if self.matches(j, x)]
                        if fixture is not None and (
                            not self.ble_ok
                            or not self.ready
                            or not hits
                            or not any(
                                sum(self.matches(rows[k], x) for k in pending) == 1
                                for x in hits
                            )
                        ):
                            continue
                        strength = max(
                            (x.get("signal", -200) for x in hits), default=-200
                        )
                        candidates.append(
                            (j["mode"] != "share", not hits, not qr(j), -strength, i)
                        )
                    if (
                        candidates
                        and not self.stop
                        and not expired
                        and len(active) < self.limit
                    ):
                        i = min(candidates)[-1]
                        pending.remove(i)
                        if fixture is not None:
                            self.sql(
                                "UPDATE jobs SET status='Ready',note='' WHERE id=? AND status='Retry'",
                                (i,),
                            )
                        active[i] = (
                            group.create_task(
                                self.attempt(i, rows[i], signals, fast, second)
                            ),
                            time.monotonic(),
                        )
                        continue
                    if not active:
                        self.phase = (
                            "Watching for bulbs"
                            if self.ble_ok
                            else "Waiting for Bluetooth"
                        )
                        self.active_since = 0
                        await asyncio.sleep(1)
                        continue
                    self.phase = "Pairing " + ", ".join(f"#{i}" for i in active)
                    self.active_since = min(t for _, t in active.values())
                    await asyncio.wait(
                        [task for task, _ in active.values()],
                        timeout=1,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    active = {k: v for k, v in active.items() if not v[0].done()}
        finally:
            self.active_since = 0
            for i in pending + second:
                self.sql(
                    "UPDATE jobs SET status='Retry',note='Stopped before the second pass.' WHERE id=? AND status='Ready' AND note!=''",
                    (i,),
                )

    async def attempt(self, i, job, signals, fast, second):
        row = self.sql(
            "SELECT secret,mode FROM jobs WHERE id=? AND status='Ready'", (i,)
        ).fetchone()
        if not row:
            return
        self.sql(
            "UPDATE jobs SET status='Pairing',note='',attempts=attempts+1 WHERE id=?",
            (i,),
        )
        share = row["mode"] == "share"
        detected = any(self.matches(job, x) for x in signals)
        quick = False
        try:
            info = await rpc()
            quick = (
                fast
                and not share
                and not detected
                and info.get("schema_version", 0) >= 14
            )
            if not share and (
                not (
                    info.get("thread_credentials_set")
                    or info.get("wifi_credentials_set")
                )
                or not (info.get("ble_proxy_enabled") or info.get("bluetooth_enabled"))
            ):
                raise ConnectionError()
            opts = (
                {"discovery_timeout_s": 12 if quick else 40}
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
        except Fault as exc:
            reason = exc.args[0] if exc.args and isinstance(exc.args[0], str) else ""
            if reason in ("timeout", "busy", "other", "") and self.limit == 2:
                self.limit = 1
                self.slowdown = True
            if reason == "not-discovered" and quick:
                second.append(i)
                self.planned += 1
                self.sql(
                    "UPDATE jobs SET status='Ready',note='Not found. Waiting for one longer attempt.' WHERE id=?",
                    (i,),
                )
            else:
                note = {
                    "passcode-mismatch": "Code mismatch. Check the label or get a new sharing code.",
                    "attestation-rejected": "Device verification failed. Check the device in Home Assistant.",
                    "timeout": "Timed out. Check Home Assistant before trying again.",
                    "not-discovered": "Not found. Reopen pairing mode or move closer to a Bluetooth adapter.",
                }.get(
                    reason,
                    "Try a new sharing code from the original app."
                    if share
                    else "Pairing failed. Check range and pairing mode. Already added? Use a sharing code.",
                )
                if detected and not share and reason in ("timeout", "not-discovered"):
                    note = "A matching signal was seen but pairing failed. Check Home Assistant and move the bulb closer to the Bluetooth receiver."
                status = (
                    "Check"
                    if reason
                    in ("timeout", "passcode-mismatch", "attestation-rejected")
                    else "Retry"
                )
                self.sql(
                    "UPDATE jobs SET status=?,note=? WHERE id=?", (status, note, i)
                )
        except TRANSPORT_ERRORS:
            self.stop = True
            self.sql(
                "UPDATE jobs SET status='Check',note=? WHERE id=?",
                (
                    "Result unknown. Check Home Assistant before retrying. Queue paused.",
                    i,
                ),
            )
            return
        else:
            self.sql(
                "UPDATE jobs SET status='Paired',secret=CASE WHEN retain=1 AND mode='label' THEN secret ELSE NULL END,node=?,note='' WHERE id=?",
                (node, i),
            )
        self.finished += 1
        await asyncio.sleep(0)

    def candidates(self, j, previous):
        used = {r[0] for r in self.sql("SELECT node FROM jobs WHERE node IS NOT NULL")}
        return [
            n["node"]
            for n in self.nodes
            if n["node"] not in previous
            and n["node"] not in used
            and (not j["vendor"] or j["vendor"] == n["vid"])
            and (not j["product"] or j["product"] == n["pid"])
        ]

    async def phone_action(self, d):
        i = d.get("id")
        op = d["op"]
        if self.running() or self.removing or self.scanning or self.phone_busy:
            return "Wait for the current operation to finish."
        row = self.sql(
            "SELECT id,status,mode,phone,vendor,product FROM jobs WHERE id=? AND secret IS NOT NULL",
            (i,),
        ).fetchone()
        if not row or row["mode"] != "label":
            return "Select a saved new-device code."
        if op == "phone_cancel" and row["status"] == "Phone":
            self.sql(
                "UPDATE jobs SET status='Check',phone=NULL,note='Check Home Assistant before trying again.' WHERE id=?",
                (i,),
            )
            return "Phone attempt closed. Your code is still saved."
        if not self.online:
            return "Wait for Matter Server to reconnect."
        self.phone_busy = True
        try:
            async with self.node_lock:
                self.update_nodes(await rpc("get_nodes"))
                if op == "phone_begin":
                    if (
                        row["status"] not in ("Ready", "Retry", "Check")
                        or self.sql(
                            "SELECT 1 FROM jobs WHERE status='Phone'"
                        ).fetchone()
                    ):
                        return "Finish the current phone attempt first."
                    self.sql(
                        "UPDATE jobs SET status='Phone',phone=?,note='Waiting for phone pairing.' WHERE id=?",
                        (json.dumps([n["node"] for n in self.nodes]), i),
                    )
                    return "Phone pairing reserved."
                if (
                    op == "phone_finish"
                    and row["status"] == "Phone"
                    and d.get("confirm") is True
                ):
                    for n in self.nodes:
                        if n["token"] == d.get("token") and n[
                            "node"
                        ] in self.candidates(row, json.loads(row["phone"])):
                            self.sql(
                                "UPDATE jobs SET status='Paired',phone=NULL,note='',node=?,secret=CASE WHEN retain=1 THEN secret ELSE NULL END WHERE id=?",
                                (n["node"], i),
                            )
                            return f"Scan #{i} linked to node {n['node']}."
                return "No matching new device confirmed. Wait for Home Assistant to refresh."
        except TRANSPORT_ERRORS:
            return "Could not check Matter Server. Try again."
        finally:
            self.phone_busy = False

    async def action(self, d):
        op = d.get("op")
        i = d.get("id")
        if op in ("phone_begin", "phone_cancel", "phone_finish"):
            return await self.phone_action(d)
        if op in (
            "start",
            "failed",
            "recent",
            "fixture",
            "remove_node",
            "remove",
            "retry",
            "retry_all",
        ) and (
            self.phone_busy
            or self.sql("SELECT 1 FROM jobs WHERE status='Phone'").fetchone()
        ):
            return "Finish or cancel phone pairing first."
        if op == "retain" and type(i) is int and type(d.get("keep")) is bool:
            updated = self.sql(
                "UPDATE jobs SET retain=?,secret=CASE WHEN ?=0 AND status IN ('Paired','Removed') THEN NULL ELSE secret END WHERE id=? AND mode='label' AND secret IS NOT NULL",
                (d["keep"], d["keep"], i),
            )
            return (
                "Code preference saved."
                if updated.rowcount
                else "Code no longer available."
            )
        if op == "add":
            return self.add(d.get("code", ""), d.get("mode", "label"))
        if op == "remove_node":
            return await self.remove_node(d)
        if self.removing and op in (
            "discover",
            "start",
            "failed",
            "recent",
            "fixture",
            "rename",
            "identify",
        ):
            return "Wait for removal to finish."
        if op == "rename":
            return await self.core.rename(d.get("keys"), d.get("base"), d.get("start"))
        if op == "join" and d.get("confirm") is True:
            return await self.core.permit(120)
        if op == "close_join":
            return await self.core.permit(0)
        if op == "discover" and not self.running() and not self.scanning:
            self.scanning = True
            return await self.discover()
        if op == "stop":
            self.stop = True
            return "Stopping after active attempts finish."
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
                "UPDATE jobs SET status='Ready',note='' WHERE id=? AND status IN ('Retry','Check','Removed') AND secret IS NOT NULL",
                (i,),
            )
            return "Queued for next batch"
        if op == "retry_all":
            self.sql("UPDATE jobs SET status='Ready',note='' WHERE status='Retry'")
            return "Failed entries queued for the next run."
        if op in ("start", "failed", "recent", "fixture"):
            self.limit = (
                2 if self.parallel_supported and d.get("parallel") is True else 1
            )
            self.slowdown = False
        if op == "fixture":
            if self.scanning or not self.ready or not self.ble_ok:
                return "Wait for Bluetooth and Matter Server to be ready."
            rows = [
                r
                for r in self.sql(
                    "SELECT id,mode,status,disc,name,vendor,product FROM jobs WHERE mode='label' AND name!='Matter manual code' AND status IN ('Ready','Retry')"
                )
                if r["status"] == "Ready" or d.get("include_failed") is True
            ]
            if not rows:
                return "No eligible new device QR labels."
            self.stop = False
            self.planned = len(rows)
            self.finished = self.active_since = 0
            started = time.monotonic()
            self.deadline = started + 900
            self.phase = "Watching for bulbs"
            self.task = asyncio.create_task(self.fixture(rows, started))
            return "Watching for new Bluetooth signals for up to 15 minutes."
        if op in ("start", "failed", "recent"):
            if self.scanning:
                return "Wait for discovery to finish."
            fast = d.get("fast") is True
            failed = op == "failed"
            signals = [x for x in self.sightings() if x["live"]]
            rows = self.sql(
                "SELECT id,mode,status,disc,name,vendor,product FROM jobs WHERE status IN ('Ready','Retry') ORDER BY id"
            )
            ids = [
                r["id"]
                for r in rows
                if (
                    r["status"] == "Retry"
                    if failed
                    else r["status"] == "Ready" or d.get("include_failed") is True
                )
                and (self.ready or (self.online and r["mode"] == "share"))
                and (
                    op != "recent"
                    or (
                        r["name"] != "Matter manual code"
                        and any(self.matches(r, x) for x in signals)
                    )
                )
            ]
            if not ids:
                return (
                    "No recent QR matches"
                    if op == "recent"
                    else self.why or "Nothing queued"
                )
            self.stop = False

            self.db.executemany(
                "UPDATE jobs SET status='Ready',note='' WHERE id=? AND status IN ('Ready','Retry')",
                [(i,) for i in ids],
            )
            self.planned = len(ids)
            self.finished = self.active_since = 0
            self.phase = "Starting"
            self.task = asyncio.create_task(self.run(ids, fast))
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

    app = web.Application(middlewares=[guard], client_max_size=8192)

    async def life(app):
        poll = asyncio.create_task(q.poll())
        watch = asyncio.create_task(q.watch())
        core = asyncio.create_task(q.core.monitor())
        yield
        poll.cancel()
        core.cancel()
        watch.cancel()
        if q.running():
            q.task.cancel()
        await asyncio.gather(
            poll, core, watch, *([q.task] if q.task else []), return_exceptions=True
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
            if d.get("op") == "reveal" and d.get("confirm") is True:
                return web.json_response(q.reveal(d.get("id")))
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
