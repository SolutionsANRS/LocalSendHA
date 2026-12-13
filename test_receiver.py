import asyncio
import hashlib
import io
from PIL import Image
import json
import tempfile
import socket
from unittest.mock import patch
from pathlib import Path
from contextlib import contextmanager
import aiohttp
from aiohttp.test_utils import TestClient, TestServer
import yaml
from localsend import receiver as r


async def test(root):
    cfg = yaml.safe_load(Path("localsend/config.yaml").read_text(encoding="utf8"))["options"]
    host = "127.0.0.1"
    async def status(ui):
        response = await ui.post("/api", json={"action":"state"}, headers={"X-LocalSendHA":"1"})
        return (await response.json())["problem"]

    for pin in (cfg["pin"], "123", None):
        (root/"options.json").write_text(json.dumps(dict(cfg, pin=pin)))
        async with TestClient(TestServer(r.startup(root, host, 0, host))) as ui:
            assert (await ui.get("/")).status == 200
            assert "PIN" in await status(ui)
            assert not (root/"identity.pem").exists()
    cfg["pin"] = "012345"
    (root/"options.json").write_text(json.dumps(cfg))
    with socket.socket() as occupied:
        occupied.bind((host, 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        async with TestClient(TestServer(r.startup(root, host, port, host))) as ui:
            assert "Port TCP" in await status(ui)
    with patch.object(r, "open_discovery", side_effect=OSError("test multicast")):
        async with TestClient(TestServer(r.startup(root, host, port, host))) as ui:
            assert not await status(ui)
            async with aiohttp.ClientSession() as client:
                url = f"https://{host}:{port}" + r.API
                assert (await client.get(url+"info", ssl=False)).status == 200
                assert (await client.post(url+"prepare-upload", ssl=False)).status == 401
    print("OK startup, invalid PIN, port conflict, restart with PIN, HTTPS without UDP")
    offline = False

    @contextmanager
    def storage(share, folders, create=True):
        if offline:
            raise OSError("NAS absent (test)")
        path = root.joinpath(share, *folders)
        if create:
            path.mkdir(parents=True, exist_ok=True)
        assert path.is_dir()
        yield path

    ctx, fingerprint = r.certificate(root)
    assert r.certificate(root)[1] == fingerprint
    original = cfg.copy()
    settings = r.Settings(cfg, root)
    app = r.application(cfg, fingerprint, storage, settings)
    app.cleanup_ctx.clear()
    runner = r.web.AppRunner(app, auto_decompress=False, access_log=None)
    await runner.setup()
    site = r.web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ctx)
    await site.start()
    url = f"https://127.0.0.1:{runner.addresses[0][1]}" + r.API
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(
            ssl=aiohttp.Fingerprint(bytes.fromhex(fingerprint)))) as client:
        async def post(route, status=200, **kw):
            async with client.post(url + route, **kw) as res:
                body = await res.read()
                assert res.status == status, (route, res.status, body)
                return json.loads(body) if body and status == 200 else None

        info = await post("register", json={})
        assert info["fingerprint"] == fingerprint
        data = b"abc" * 1000000
        meta = dict(fileName="Photos/été.jpg", size=len(data), sha256=hashlib.sha256(data).hexdigest())
        body = dict(info=info, files={"f":meta})
        prep = "prepare-upload?pin=012345"
        await post("prepare-upload", 401, json=body)
        await post("prepare-upload?pin=654321", 401, json=body)
        for bad in ["../x", "/x", "a/../../b", "C:/x"]:
            await post(prep, 400, json=dict(files={"f":dict(meta, fileName=bad)}))
        offline = True
        await post(prep, 503, json=body)
        offline = False
        for action in ["ok", "ok", "short", "corrupt", "cancel"]:
            s = await post(prep, json=body)
            query = dict(sessionId=s["sessionId"], fileId="f", token=s["files"]["f"])
            await post("upload", 403, params=dict(query, token="wrong"))
            if action == "cancel":
                await post("cancel", params=dict(sessionId=s["sessionId"]))
            else:
                payload = {"ok":data,"short":b"abc","corrupt":bytes(len(data))}[action]
                await post("upload", 200 if action == "ok" else 422, data=payload, params=query)
            await post("upload", 403, params=query)
        folder = root / "NAS/LocalSend/Photos"
        assert sorted(p.name for p in folder.iterdir()) == ["été (1).jpg", "été.jpg"]
        assert all(p.read_bytes() == data for p in folder.iterdir())
        async with TestClient(TestServer(r.panel(settings, info))) as blocked:
            assert (await blocked.get("/")).status == 403
        backend = lambda action, values: r.browse(action, values, storage, root)
        async with TestClient(TestServer(r.panel(settings, info, "127.0.0.1", backend))) as ui:
            assert "LocalSendHA" in await (await ui.get("/")).text()
            assert (await ui.post("/api", json={})).status == 403
            async def call(action, expected=200, **kw):
                values = {k:cfg[k] for k in settings.keys}
                values.update(kw)
                response = await ui.post("/api", json=dict(action=action, **values),
                                         headers={"X-LocalSendHA":"1"})
                assert response.status == expected, await response.text()
                return await response.json()
            assert "pin" not in (await call("state"))["values"]
            assert "Photos" in (await call("list"))["items"]
            await call("save", 400, folder="../escape")
            await call("create", folder="Album")
            await call("test", folder="Album")
            assert not list((root/"NAS/Album").iterdir())
            offline = True
            await call("receiver", alias="Maison", max_mb=512)
            restored = r.Settings(original.copy(), root).cfg
            assert restored["alias"] == "Maison" and restored["max_mb"] == 512
            await call("save", 503, folder="Album")
            offline = False
            await call("save", folder="Album", alias="Home Assistant")
            assert r.Settings(original.copy(), root).cfg["alias"] == "Maison"
            assert r.Settings(original.copy(), root).cfg["folder"] == "Album"
            assert (await post("register", json={}))["alias"] == "Maison"
            meta["fileName"] = "Photo 16:32.jpg"
            s = await post(prep, json=body)
            await post("upload", params=dict(sessionId=s["sessionId"], fileId="f",
                       token=s["files"]["f"]), data=data)
            assert (root/"NAS/Album/Photo 16_32.jpg").read_bytes() == data
            assert (await call("state"))["events"][0]["ok"]
            album = root / "NAS/Album"
            async def photo(name, payload):
                meta.update(fileName=name, size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
                session = await post(prep, json=body)
                await post("upload", params=dict(sessionId=session["sessionId"], fileId="f",
                           token=session["files"]["f"]), data=payload)

            buffer = io.BytesIO()
            Image.new("RGB", (96, 64), "red").save(buffer, "HEIF")
            heic = buffer.getvalue()
            assert not (await call("state"))["values"]["heic_to_jpg"]
            await photo("original.HEIC", heic)
            assert (album / "original.HEIC").read_bytes() == heic
            await call("receiver", heic_to_jpg=True)
            assert r.Settings(original.copy(), root).cfg["heic_to_jpg"]
            for name in ("IMG_5204.HEIC", "IMG_5204.heic"):
                await photo(name, heic)
                assert not (album/name).exists()
            for name in ("IMG_5204.jpg", "IMG_5204 (1).jpg"):
                with Image.open(album/name) as image:
                    assert image.format == "JPEG" and image.size == (96, 64)
                    assert image.getpixel((20, 20))[0] > 220
            await photo("invalid.HEIC", b"invalid")
            assert (album/"invalid.HEIC").read_bytes() == b"invalid"
            assert not list(album.glob("*.part"))
            print("OK HEIC off/on, JPEG pixels, duplicates, fallback, cleanup")
            r.copy_exclusive(folder/"été.jpg", root/"copy")
            assert (root/"copy").read_bytes() == data
            print("OK panel, access, persistence, album, photo name, exclusive copy")
    await runner.cleanup()
    print("OK HTTPS, PIN, paths, offline, duplicates, size, SHA256, cancel, replay")


with tempfile.TemporaryDirectory() as tmp:
    asyncio.run(test(Path(tmp)))
