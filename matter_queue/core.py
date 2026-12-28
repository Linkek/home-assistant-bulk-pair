"""Fixed Home Assistant calls. Never forward a client-supplied service or URL."""

import asyncio
import hashlib
import os
import time
from collections import Counter
from contextlib import asynccontextmanager

import aiohttp


class Core:
    def __init__(self):
        self.zha = False
        self.devices = {}
        self.lights = {}
        self.fabric = None
        self.lock = asyncio.Lock()
        self.pending = []
        self.until = 0
        self.baseline = None
        self.busy = False
        self.ok = False

    def state(self):
        new = (
            []
            if self.baseline is None
            else [v for k, v in self.devices.items() if k not in self.baseline]
        )
        return {
            "ok": self.ok,
            "lights": [dict(key=k, **row) for k, (_, row) in self.lights.items()]
            if self.ok
            else [],
            "zha": self.zha,
            "count": len(self.devices),
            "added": new,
            "seconds": max(0, int(self.until - time.monotonic())),
            "pending": self.pending,
        }

    async def command(self, ws, i, command, **args):
        await ws.send_json(dict(id=i, type=command, **args))
        while True:
            m = await ws.receive_json()
            if m.get("id") == i:
                if not m.get("success"):
                    raise RuntimeError()
                return m["result"]

    @asynccontextmanager
    async def connection(self):
        token = os.getenv("SUPERVISOR_TOKEN")
        if not token:
            raise RuntimeError()
        async with (
            asyncio.timeout(35),
            aiohttp.ClientSession() as c,
            c.ws_connect("ws://supervisor/core/websocket", max_msg_size=32000000) as ws,
        ):
            if (await ws.receive_json())["type"] != "auth_required":
                raise RuntimeError()
            await ws.send_json({"type": "auth", "access_token": token})
            if (await ws.receive_json())["type"] != "auth_ok":
                raise RuntimeError()
            yield ws

    async def advertisements(self):
        """Use HA's initial snapshot only. Discard addresses and unrelated packets."""
        async with asyncio.timeout(5), self.connection() as ws:
            await self.command(ws, 1, "bluetooth/subscribe_advertisements")
            event = (await ws.receive_json())["event"]
            return matter_signals(event["add"])

    async def inventory(self, ws, i):
        devices = await self.command(ws, i, "config/device_registry/list")
        entities = await self.command(ws, i + 1, "config/entity_registry/list")
        platforms = {
            e["device_id"]: e["platform"]
            for e in entities
            if e.get("device_id")
            and e.get("platform") in ("matter", "zha")
            and e["entity_id"].startswith("light.")
            and not e.get("disabled_by")
        }
        rows = {}
        for d in devices:
            uid = d["id"]
            platform = platforms.get(uid)
            if not platform or d.get("disabled_by"):
                continue
            name = d.get("name_by_user") or d.get("name") or d.get("model") or "Light"
            key = hashlib.sha256((uid + "\0" + name).encode()).hexdigest()[:32]
            node = None
            if platform == "matter" and isinstance(self.fabric, int):
                for domain, value in d.get("identifiers", []):
                    prefix = f"deviceid_{self.fabric:016X}-"
                    if (
                        domain == "matter"
                        and value.startswith(prefix)
                        and value.endswith("-MatterNodeDevice")
                    ):
                        try:
                            node = int(value[len(prefix) :].split("-")[0], 16)
                        except ValueError:
                            pass
            rows[key] = (uid, {"name": name, "platform": platform, "node": node})
        self.lights = rows
        return devices

    async def rename(self, keys, base, start):
        if not (
            isinstance(keys, list)
            and 1 <= len(keys) <= 100
            and all(isinstance(k, str) for k in keys)
            and len(set(keys)) == len(keys)
            and isinstance(base, str)
            and base.isprintable()
            and 0 < len(base.strip()) <= 64
            and type(start) is int
            and 1 <= start <= 9999
        ):
            return "Select 1–100 lights and enter a name and starting number."
        names = [f"{base.strip()} {start + i}" for i in range(len(keys))]
        try:
            async with self.lock, self.connection() as ws:
                devices = await self.inventory(ws, 1)
                if any(k not in self.lights for k in keys):
                    return "Lights changed. Review your selection."
                ids = [self.lights[k][0] for k in keys]
                occupied = {
                    (d.get("name_by_user") or d.get("name") or "")
                    .strip()
                    .casefold(): d["id"]
                    for d in devices
                    if d["id"] not in ids
                }
                if any(n.casefold() in occupied for n in names):
                    return "A device already has one of those names. Choose another name or number."
                for i, (uid, name) in enumerate(zip(ids, names), 3):
                    try:
                        await self.command(
                            ws,
                            i,
                            "config/device_registry/update",
                            device_id=uid,
                            name_by_user=name,
                        )
                    except RuntimeError:
                        break
                current = {
                    d["id"]: d.get("name_by_user")
                    for d in await self.inventory(ws, 105)
                }
                count = sum(current.get(uid) == name for uid, name in zip(ids, names))
                if count == len(ids):
                    return f"Renamed {count} of {len(ids)}."
                return f"Only {count} of {len(ids)} confirmed. Check the names before retrying."
        except (
            aiohttp.ClientError,
            OSError,
            RuntimeError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
        ):
            self.ok = False
            return "Could not verify changes. Check Home Assistant before retrying."

    async def refresh(self):
        if not os.getenv("SUPERVISOR_TOKEN"):
            return
        async with self.lock, self.connection() as ws:
            services = await self.command(ws, 1, "get_services")
            self.zha = "permit" in services.get("zha", {})
            devices = await self.inventory(ws, 2)
            if self.zha:
                self.devices = {
                    d["id"]: d.get("model") or "Zigbee device"
                    for d in devices
                    if any(pair[0] == "zha" for pair in d.get("identifiers", []))
                }
            flows = await self.command(ws, 4, "config_entries/flow/progress")
            counts = Counter(
                (f["handler"], f["context"]["source"])
                for f in flows
                if f["context"]["source"]
                in (
                    "bluetooth",
                    "zeroconf",
                    "dhcp",
                    "ssdp",
                    "discovery",
                    "mqtt",
                    "homekit",
                    "usb",
                )
                and isinstance(f["handler"], str)
            )
            self.pending = [
                {"integration": k[0], "source": k[1], "count": v}
                for k, v in counts.items()
            ]
            self.ok = True

    async def monitor(self):
        while True:
            try:
                await self.refresh()
            except (
                aiohttp.ClientError,
                OSError,
                RuntimeError,
                KeyError,
                TypeError,
                ValueError,
                AttributeError,
            ):
                self.ok = False
                self.zha = False
            await asyncio.sleep(5 if self.until + 25 > time.monotonic() else 15)

    async def permit(self, seconds):
        if self.busy or (seconds and not self.zha):
            return "ZHA is not ready."
        self.busy = True
        try:
            async with (
                asyncio.timeout(15),
                aiohttp.ClientSession() as c,
                c.post(
                    "http://supervisor/core/api/services/zha/permit",
                    json={"duration": seconds},
                    headers={
                        "Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]
                    },
                    allow_redirects=False,
                ) as response,
            ):
                if response.status != 200:
                    raise RuntimeError()
            if seconds:
                self.baseline = set(self.devices)
            self.until = time.monotonic() + seconds
            return (
                "Zigbee joining enabled for two minutes."
                if seconds
                else "Zigbee joining closed."
            )
        except (
            aiohttp.ClientError,
            OSError,
            RuntimeError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
        ):
            return "Could not confirm join state. Check ZHA in Home Assistant."
        finally:
            self.busy = False


def matter_signals(items):
    result = []
    for item in items:
        try:
            raw = item["service_data"].get("0000fff6-0000-1000-8000-00805f9b34fb")
            if not raw or len(raw) < 16 or raw[:2] != "00":
                continue
            data = bytes.fromhex(raw[:16])
            age = max(0, time.time() - float(item["time"]))
            if age > 900 or len(data) != 8:
                continue
            result.append(
                {
                    "disc": int.from_bytes(data[1:3], "little") & 4095,
                    "vendor": int.from_bytes(data[3:5], "little"),
                    "product": int.from_bytes(data[5:7], "little"),
                    "source": "Bluetooth",
                    "signal": int(item["rssi"]),
                    "seen": time.monotonic() - age,
                }
            )
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            continue
    return result
