"""Fixed Home Assistant calls. Never forward a client-supplied service or URL."""

import asyncio
import os
import time
from collections import Counter

import aiohttp


class Core:
    def __init__(self):
        self.zha = False
        self.devices = {}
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

    async def refresh(self):
        token = os.getenv("SUPERVISOR_TOKEN")
        if not token:
            return
        async with (
            asyncio.timeout(12),
            aiohttp.ClientSession() as c,
            c.ws_connect("ws://supervisor/core/websocket", max_msg_size=32000000) as ws,
        ):
            if (await ws.receive_json())["type"] != "auth_required":
                raise RuntimeError()
            await ws.send_json({"type": "auth", "access_token": token})
            if (await ws.receive_json())["type"] != "auth_ok":
                raise RuntimeError()
            services = await self.command(ws, 1, "get_services")
            self.zha = "permit" in services.get("zha", {})
            if self.zha:
                devices = await self.command(ws, 2, "config/device_registry/list")
                self.devices = {
                    d["id"]: d.get("model") or "Zigbee device"
                    for d in devices
                    if any(pair[0] == "zha" for pair in d.get("identifiers", []))
                }
            flows = await self.command(ws, 3, "config_entries/flow/progress")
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
            await asyncio.sleep(5 if self.until + 25 > time.monotonic() else 35)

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
