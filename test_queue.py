import asyncio
import json
import tempfile
import time
import unittest
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import qrcode
from aiohttp import web
from playwright.async_api import async_playwright

from matter_queue import server as app
from matter_queue.core import matter_signals


def label(disc):
    val = (4476 << 3) | (36866 << 19) | (2 << 37) | (disc << 45) | (20202021 << 57)
    raw = val.to_bytes(11, "little")
    s = "MT:"
    for i in range(0, len(raw), 3):
        part = raw[i : i + 3]
        n = int.from_bytes(part, "little")
        for _ in range({2: 4, 3: 5}[len(part)]):
            s += app.ALPHABET[n % 38]
            n //= 38
    return s


class Suite(unittest.IsolatedAsyncioTestCase):
    async def test_queue(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            q = app.Queue(root)
            a, b = label(19), label(81)
            self.assertEqual(app.decode(a), ("KAJPLATS GU10", 19))
            self.assertIn("Scan", q.add("https://invalid.test"))
            self.assertIn("Saved", q.add(a))
            self.assertIn("Already", q.add(a))
            self.assertNotIn(a, json.dumps(q.state()))
            self.assertNotIn(a.encode(), (root / "queue.db").read_bytes())
            q.add(b)
            q.db.close()
            q = app.Queue(root)
            q.ready = q.online = True
            calls = []

            async def rpc(cmd=None, **args):
                if not cmd:
                    return {
                        "thread_credentials_set": True,
                        "ble_proxy_enabled": True,
                        "schema_version": 15,
                    }
                calls.append(args["code"])
                if len(calls) == 1:
                    raise app.Fault()
                return {"node_id": 123}

            with patch.object(app, "rpc", rpc):
                await q.action({"op": "start"})
                await q.task
                self.assertEqual(calls, [a, b])
                self.assertEqual(
                    [x["status"] for x in q.state()["jobs"]], ["Retry", "Paired"]
                )
                self.assertIsNone(
                    q.sql("select secret from jobs where node=123").fetchone()[0]
                )
                await q.action({"op": "retry", "id": 1})
                await q.action({"op": "start"})
                await q.task
                self.assertEqual(calls, [a, b, a])
            q.db.close()

    async def test_mixed(self):
        # Public Matter example code, never read installed device codes.
        self.assertEqual(app.manual("34970112332"), 15)
        with self.assertRaises(ValueError):
            app.manual("34970112331")
        with tempfile.TemporaryDirectory() as d:
            q = app.Queue(Path(d))
            try:
                q.ready = q.online = True
                q.add(label(110))
                q.add(label(85))
                q.add("3497-011-2332", "share")
                seen = []

                async def rpc(cmd=None, **args):
                    if not cmd:
                        return {
                            "thread_credentials_set": True,
                            "ble_proxy_enabled": True,
                            "schema_version": 15,
                        }
                    if cmd == "discover":
                        return [
                            {
                                "long_discriminator": 85,
                                "addresses": ["private"],
                                "product_id": 36866,
                            }
                        ]
                    seen.append((args["code"], args["network_only"]))
                    return {"node_id": len(seen)}

                with patch.object(app, "rpc", rpc):
                    await q.action({"op": "discover"})
                    self.assertNotIn("private", json.dumps(q.state()))
                    await q.action({"op": "start"})
                    await q.task
                    self.assertEqual(
                        seen,
                        [
                            ("34970112332", True),
                            (label(85), False),
                            (label(110), False),
                        ],
                    )
                with patch.object(q.core, "permit") as permit:
                    await q.action({"op": "join"})
                    permit.assert_not_called()
                    await q.action({"op": "join", "confirm": True})
                    permit.assert_awaited_once_with(120)
                    await q.action({"op": "close_join"})
                    permit.assert_awaited_with(0)
            finally:
                q.db.close()

    async def test_fast(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            q = app.Queue(Path(d))
            stack.callback(q.db.close)
            q.ready = q.online = True
            a, b, c = label(100), label(101), label(102)
            for x in (a, b, c):
                q.add(x)
            q.sql("UPDATE jobs SET status='Retry' WHERE id=2")
            raw = {
                "service_data": {
                    "0000fff6-0000-1000-8000-00805f9b34fb": "0065007c11029000"
                },
                "rssi": -54,
                "time": time.time(),
                "address": "private",
            }
            q.ble = matter_signals([raw, {}, dict(raw, time=time.time() - 1000)])
            self.assertEqual(len(q.ble), 1)
            self.assertEqual(q.state()["nearby"][0]["jobs"], [2])
            self.assertNotIn("private", json.dumps(q.state()))
            calls = []

            async def rpc(cmd=None, **args):
                if not cmd:
                    return {
                        "thread_credentials_set": True,
                        "ble_proxy_enabled": True,
                        "schema_version": 15,
                    }
                calls.append((args["code"], args["discovery_timeout_s"]))
                if args["code"] == a:
                    raise app.Fault("not-discovered")
                if args["code"] == c:
                    raise app.Fault("timeout")
                return {"node_id": 1}

            with patch.object(app, "rpc", rpc):
                await q.action({"op": "recent", "fast": True, "include_failed": True})
                await q.task
                self.assertEqual(calls, [(b, 40)])
                self.assertIn("Already paired", q.add(b))
                await q.action({"op": "start", "fast": True})
                await q.task
                self.assertEqual(calls, [(b, 40), (a, 12), (c, 12), (a, 40)])
                self.assertEqual(
                    [j["status"] for j in q.state()["jobs"]],
                    ["Retry", "Paired", "Check"],
                )
                await q.action({"op": "failed"})
                await q.task
                self.assertEqual(calls[4:], [(a, 40)])
                q.ble[0]["seen"] -= 30
                self.assertFalse(q.state()["nearby"][0]["live"])
                self.assertEqual(
                    await q.action({"op": "recent", "include_failed": True}),
                    "No recent QR matches",
                )

    async def test_fixture(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            q = app.Queue(Path(d))
            stack.callback(q.db.close)
            q.ready = q.ble_ok = True
            q.add(label(101))
            q.sql("UPDATE jobs SET status='Retry'")
            q.add(label(78))
            q.sql("UPDATE jobs SET status='Check' WHERE id=2")
            q.ble = [
                {
                    "seen": time.monotonic() - 4,
                    "disc": 101,
                    "vendor": 4476,
                    "product": 36866,
                    "source": "Bluetooth",
                    "signal": -50,
                }
            ]
            calls = []

            async def rpc(cmd=None, **args):
                if not cmd:
                    return {
                        "thread_credentials_set": True,
                        "ble_proxy_enabled": True,
                        "schema_version": 15,
                    }
                calls.append(args["code"])
                raise app.Fault("not-discovered")

            with patch.object(app, "rpc", rpc):
                await q.action({"op": "fixture", "include_failed": True})
                await asyncio.sleep(0)
                self.assertEqual(calls, [])
                self.assertTrue(q.state()["watching"])
                q.ble[0]["seen"] = time.monotonic()
                await asyncio.wait_for(q.task, 3)
                self.assertEqual(calls, [label(101)])
                self.assertFalse(q.state()["watching"])
                self.assertEqual(
                    [j["status"] for j in q.state()["jobs"]], ["Retry", "Check"]
                )
                await q.action({"op": "fixture", "include_failed": True})
                await q.action({"op": "stop"})
                await q.task
                self.assertEqual(calls, [label(101)])

    async def test_registry(self):
        core = app.Core()
        core.fabric = 7
        devices = [
            {"id": str(n), "name": f"Lamp {n}", "identifiers": []} for n in range(6)
        ]
        devices[0]["identifiers"] = [
            ["matter", "deviceid_0000000000000007-000000000000000A-MatterNodeDevice"]
        ]

        @asynccontextmanager
        async def connection():
            yield None

        async def command(ws, i, cmd, **args):
            if cmd == "config/device_registry/list":
                return devices
            if cmd == "config/entity_registry/list":
                return [
                    {
                        "device_id": d["id"],
                        "platform": "zha" if n else "matter",
                        "entity_id": "light.test" if n < 5 else "switch.test",
                    }
                    for n, d in enumerate(devices)
                ]
            self.assertEqual(cmd, "config/device_registry/update")
            self.assertEqual(set(args), {"device_id", "name_by_user"})
            devices[int(args["device_id"])]["name_by_user"] = args["name_by_user"]

        core.command = command
        core.connection = connection
        await core.inventory(None, 1)
        keys = list(core.lights)
        self.assertEqual(len(keys), 5)
        self.assertEqual(core.lights[keys[0]][1]["node"], 10)
        self.assertIn("already", await core.rename(keys, "Lamp", 1))
        self.assertIn("changed", await core.rename(["invalid"], "Test", 1))
        self.assertFalse(any("name_by_user" in d for d in devices))
        self.assertEqual(
            await core.rename(keys[::-1], "Kitchen Counter", 1), "Renamed 5 of 5."
        )
        self.assertEqual(
            [d["name_by_user"] for d in devices[:5]],
            [f"Kitchen Counter {n}" for n in range(5, 0, -1)],
        )
        self.assertIn("changed", await core.rename(keys, "Other", 1))

    async def test_parallel(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            q = app.Queue(Path(d))
            stack.callback(q.db.close)
            q.ready = q.online = q.parallel_supported = True
            for i in range(5):
                q.add(label(i + 50))
            q.add("34970112332", "share")
            busy = set()
            widths = []

            async def rpc(cmd=None, **args):
                if not cmd:
                    return {
                        "thread_credentials_set": True,
                        "ble_proxy_enabled": True,
                        "schema_version": 15,
                    }
                code = args["code"]
                self.assertNotIn(code, busy)
                if args["network_only"]:
                    self.assertFalse(busy)
                busy.add(code)
                widths.append(len(busy))
                await asyncio.sleep(0.02)
                busy.remove(code)
                if code == label(50):
                    raise app.Fault("timeout")
                return {"node_id": 1 if args["network_only"] else app.decode(code)[1]}

            with patch.object(app, "rpc", rpc):
                await q.action({"op": "start", "parallel": True})
                await asyncio.wait_for(q.task, 3)
            self.assertEqual(widths, [1, 1, 2, 1, 1, 1])
            self.assertTrue(q.slowdown)
            self.assertEqual(q.finished, 6)
            self.assertEqual(
                [x["status"] for x in q.state()["jobs"]], ["Check"] + ["Paired"] * 5
            )

    async def test_remove_and_codes(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            q = app.Queue(Path(d))
            stack.callback(q.db.close)
            q.online = True
            q.core.fabric = 99
            q.add(label(3840))
            self.assertEqual(q.reveal(1)["number"], "34970112332")
            self.assertNotIn(label(3840), json.dumps(q.state()))
            await q.action({"op": "retain", "id": 1, "keep": True})
            nodes = [
                {
                    "node_id": 5,
                    "attributes": {},
                    "date_commissioned": "today",
                    "available": False,
                    "is_bridge": False,
                }
            ]
            q.update_nodes(nodes)
            req = {"op": "remove_node", "id": 5, "token": q.nodes[0]["token"]}
            calls = []

            async def rpc(cmd=None, **args):
                if not cmd:
                    return {
                        "compressed_fabric_id": 99,
                        "thread_credentials_set": True,
                        "ble_proxy_enabled": True,
                    }
                if cmd == "commission_with_code":
                    return {"node_id": 5}
                if cmd == "get_nodes":
                    return nodes
                self.assertEqual(cmd, "remove_node")
                calls.append(args)
                nodes.clear()

            with patch.object(app, "rpc", rpc):
                q.ready = True
                await q.action({"op": "start"})
                await q.task
                self.assertEqual(q.reveal(1)["code"], label(3840))
                await q.action(req)
                req["confirm"] = True
                nodes[0]["available"] = True
                await q.action(req)
                nodes[0]["available"] = False
                nodes[0]["is_bridge"] = True
                await q.action({**req, "token": q.node_token(nodes[0])})
                self.assertFalse(calls)
                nodes[0]["is_bridge"] = False
                self.assertIn("Removed node", await q.action(req))
                self.assertEqual(calls, [{"node_id": 5}])
                self.assertEqual(q.state()["jobs"][0]["status"], "Removed")
                await q.action({"op": "retain", "id": 1, "keep": False})
                self.assertFalse(q.reveal(1))
                self.assertIn("Saved", q.add(label(3840)))

    async def test_phone(self):
        with tempfile.TemporaryDirectory() as d, ExitStack() as stack:
            q = app.Queue(Path(d))
            stack.callback(q.db.close)
            q.online = True
            q.add(label(201))
            q.sql("UPDATE jobs SET status='Check'")
            q.add(label(202))
            node = {
                "node_id": 1,
                "available": True,
                "attributes": {"0/40/2": 4476, "0/40/4": 36866},
            }
            nodes = [node]

            async def rpc(cmd=None, **args):
                self.assertEqual(cmd, "get_nodes")
                return nodes

            with patch.object(app, "rpc", rpc):
                self.assertIn(
                    "reserved", await q.action({"op": "phone_begin", "id": 1})
                )
                self.assertIn("Finish", await q.action({"op": "start"}))
                self.assertIn("Finish", await q.action({"op": "phone_begin", "id": 2}))
                self.assertNotIn(label(201), json.dumps(q.state()))
                q.db.close()
                q = app.Queue(Path(d))
                stack.callback(q.db.close)
                q.online = True
                nodes.extend(
                    [
                        {
                            **node,
                            "node_id": 2,
                            "attributes": {"0/40/2": 4476, "0/40/4": 44},
                        },
                        {**node, "node_id": 3},
                    ]
                )
                q.update_nodes(nodes)
                self.assertEqual(q.state()["jobs"][0]["candidates"], [3])
                for n in nodes[:2]:
                    self.assertIn(
                        "No matching",
                        await q.action(
                            {
                                "op": "phone_finish",
                                "id": 1,
                                "token": q.node_token(n),
                                "confirm": True,
                            }
                        ),
                    )
                self.assertIn(
                    "linked",
                    await q.action(
                        {
                            "op": "phone_finish",
                            "id": 1,
                            "token": q.node_token(nodes[2]),
                            "confirm": True,
                        }
                    ),
                )
                self.assertFalse(q.reveal(1))
                self.assertEqual(q.state()["jobs"][0]["node"], 3)
                await q.action({"op": "phone_begin", "id": 2})
                await q.action({"op": "phone_cancel", "id": 2})
                self.assertEqual(q.state()["jobs"][1]["status"], "Check")
                self.assertTrue(q.reveal(2))

    async def test_mobile(self):
        with tempfile.TemporaryDirectory() as d:
            img = Path(d) / "label.png"
            qrcode.make(label(201)).save(img)

            async def rpc(cmd=None, **args):
                if not cmd:
                    return {
                        "thread_credentials_set": True,
                        "ble_proxy_enabled": True,
                        "schema_version": 15,
                    }
                if cmd == "get_nodes":
                    return [
                        {
                            "node_id": 12,
                            "available": False,
                            "is_bridge": False,
                            "attributes": {"0/40/3": "Example bulb"},
                            "date_commissioned": "today",
                        }
                    ]
                return {"node_id": 456}

            with patch.object(app, "rpc", rpc):
                api = app.create(Path(d))

                async def testonly(request, handler):
                    return await handler(request.clone(remote="172.30.32.2"))

                api.middlewares.insert(0, web.middleware(testonly))
                runner = web.AppRunner(api)
                await runner.setup()
                site = web.TCPSite(runner, "127.0.0.1", 0)
                await site.start()
                try:
                    async with async_playwright() as pw:
                        b = await pw.chromium.launch(channel="chrome", headless=True)
                        page = await b.new_page(
                            viewport={"width": 375, "height": 750}, is_mobile=True
                        )
                        page.set_default_timeout(5000)
                        page.on("pageerror", lambda err: print(err.name))
                        await page.goto(
                            "http://127.0.0.1:" + str(runner.addresses[0][1])
                        )
                        await page.locator("#file").set_input_files(str(img))
                        await page.get_by_text("1 saved · 0 duplicates").wait_for()
                        await page.locator("#file").set_input_files(str(img))
                        await page.get_by_text("0 saved · 1 duplicates").wait_for()
                        await page.reload()
                        await page.get_by_text("Start pairing (1)").wait_for()
                        self.assertTrue(
                            await page.evaluate(
                                "document.documentElement.scrollWidth <= innerWidth"
                            )
                        )
                        await page.screenshot(path="mobile.png", full_page=True)
                        await page.locator("#knownCount").click()
                        self.assertIn(
                            "Offline", await page.locator("#known").inner_text()
                        )
                        page.once("dialog", lambda dialog: dialog.dismiss())
                        await page.locator("#known button").click()
                        self.assertEqual(
                            await page.locator("#removeResult").text_content(), ""
                        )
                        await page.locator("#knownCount").click()
                        await page.locator("#scanCount").click()
                        await page.locator("#codes button").first.click()
                        await (
                            page.locator("#payload").get_by_text(label(201)).wait_for()
                        )
                        self.assertEqual(
                            await page.locator("#number").inner_text(),
                            app.decode(label(201), numeric=True),
                        )
                        await page.locator("#hideCode").click()
                        self.assertEqual(
                            await page.locator("#payload").text_content(), ""
                        )
                        await page.locator("#scanCount").click()
                        self.assertTrue(await page.locator("#parallel").is_checked())
                        await page.evaluate(
                            """async()=>{const r=await fetch("./api",{method:"POST",headers:{"X-Queue":"1","Content-Type":"application/json"},body:"{}"});const d=await r.json();d.jobs[0].seen=1;d.nearby=[{source:"Bluetooth",signal:-50,age:1,vendor:4476,product:36866,disc:201,live:true,jobs:[1]}];d.bluetooth=true;render(d)}"""
                        )
                        self.assertTrue(await page.locator("#recent").is_enabled())
                        self.assertIn(
                            "Possible match", await page.locator("#nearby").inner_text()
                        )
                        await page.locator("#phoneList button").click()
                        await page.locator("#nativePair").wait_for()
                        self.assertEqual(
                            await page.locator("#nativePair").get_attribute("href"),
                            "/config/matter/add",
                        )
                        self.assertEqual(
                            await page.locator("#nativePair").get_attribute("target"),
                            "_top",
                        )
                        self.assertEqual(
                            await page.locator("#number").inner_text(),
                            app.decode(label(201), numeric=True),
                        )
                        await page.evaluate(
                            "()=>{ navigator.clipboard.writeText=async text=>{window.testCopied=text.length} }"
                        )
                        await page.locator("#copyNumber").click()
                        self.assertEqual(await page.evaluate("window.testCopied"), 11)
                        await page.locator("#hideCode").click()
                        self.assertTrue(await page.locator("#batch").is_disabled())
                        await page.get_by_text("Cancel attempt", exact=True).click()
                        page.once("dialog", lambda dialog: dialog.accept())
                        await page.get_by_text("Requeue", exact=True).click()
                        await page.get_by_text("Start pairing (1)").wait_for()
                        await page.locator("#batch").click()
                        await page.locator("#jobs").get_by_text("Node 456").wait_for()
                        # A real QR image delivered as a synthetic camera stream.
                        import base64

                        qrcode.make(label(4095)).save(img)
                        await page.evaluate(
                            """async raw=>{
                            const im=new Image()
                            im.src='data:image/png;base64,'+raw
                            await im.decode()
                            const c=document.createElement('canvas')
                            c.width=c.height=640
                            const ctx=c.getContext('2d')
                            ctx.drawImage(im,0,0,640,640)
                            navigator.mediaDevices.getUserMedia=async()=>{
                                const stream=c.captureStream(5)
                                setTimeout(()=>ctx.drawImage(im,0,0,640,640),150)
                                return stream
                            }
                        }""",
                            base64.b64encode(img.read_bytes()).decode(),
                        )
                        await page.locator("#camera").click()
                        await (
                            page.locator("#jobs")
                            .get_by_text("Match ID 4095")
                            .wait_for()
                        )
                        await page.get_by_text("Stop camera").click()
                        self.assertEqual(await page.locator("#jobs .row").count(), 2)
                        await page.get_by_text("Already paired", exact=True).click()
                        await page.locator("textarea").fill(
                            "3497-011-2332\n34970112332\ninvalid"
                        )
                        await page.get_by_text("Save codes", exact=True).click()
                        await page.get_by_text(
                            "1 saved · 1 duplicates · Check remaining codes"
                        ).wait_for()
                        self.assertEqual(
                            await page.locator("textarea").input_value(), "invalid"
                        )
                        await page.get_by_text("Zigbee", exact=True).click()
                        await page.get_by_text("Zigbee joining", exact=True).wait_for()
                        self.assertTrue(await page.locator("#join").is_disabled())
                        await page.get_by_text("Discovered", exact=True).click()
                        await page.get_by_text("Found by Home Assistant").wait_for()
                        await page.locator('[data-tab="matter"]').click()
                        await page.evaluate(
                            """()=>{navigator.mediaDevices.getUserMedia=async()=>{throw new DOMException("Denied","NotAllowedError")}}"""
                        )
                        await page.locator("#camera").click()
                        await (
                            page.locator("#message")
                            .get_by_text("Try Take photo")
                            .wait_for()
                        )
                        await page.locator("#capture").set_input_files(img)
                        await (
                            page.locator("#message")
                            .get_by_text("1 duplicates")
                            .wait_for()
                        )
                        await page.evaluate(
                            """()=>{registry=Array.from({length:5},(_,i)=>({key:String(i),name:'Lamp '+i,platform:'zha'}));drawLights()}"""
                        )
                        await page.locator("#base").fill("Kitchen Counter")
                        await page.locator("#all").click()
                        await page.get_by_text(
                            "→ Kitchen Counter 5", exact=True
                        ).wait_for()
                        await page.locator("#lights input").first.uncheck()
                        await page.locator("#lights input").first.check()
                        self.assertEqual(
                            await page.locator("[data-preview]").first.inner_text(),
                            "→ Kitchen Counter 5",
                        )
                        self.assertTrue(
                            await page.evaluate(
                                "document.documentElement.scrollWidth<=innerWidth"
                            )
                        )
                        await b.close()
                finally:
                    await runner.cleanup()


if __name__ == "__main__":
    unittest.main()
