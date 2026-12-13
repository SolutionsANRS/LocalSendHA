import asyncio
import ctypes
import errno
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
from collections import deque
import socket
import ssl
import subprocess
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from aiohttp import web
from PIL import Image
from pillow_heif import register_heif_opener

register_heif_opener(thumbnails=False, decode_threads=2)

GROUP = ("224.0.0.167", 53317)
API = "/api/localsend/v2/"
log = logging.getLogger("localsend")


def parts(name):
    if not isinstance(name, str):
        raise ValueError
    items = name.replace("\\", "/").split("/")
    if len(items) > 40 or any(
        not p or p.endswith((" ", ".")) or len(p.encode()) > 240
        or re.search(r'[\x00-\x1f:*?"<>|]', p) for p in items
    ):
        raise ValueError("Chemin invalide")
    return items


@contextmanager
def destination(share, folders, create=True):
    # Keep an open handle to the actual mount even during a remount.
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(Path("/share") / share, flags)
    try:
        dev = os.fstat(fd).st_dev
        device = f"{os.major(dev)}:{os.minor(dev)}"
        mounts = Path("/proc/self/mountinfo").read_text(errors="replace").splitlines()
        if not any(row.split()[2] == device and
                   row.split(" - ")[1].split()[0] in {"cifs", "smb3", "nfs", "nfs4"}
                   for row in mounts):
            raise OSError("Stockage réseau absent")
        for folder in folders:
            try:
                child = os.open(folder, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                with suppress(FileExistsError):
                    os.mkdir(folder, dir_fd=fd)
                child = os.open(folder, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if os.fstat(fd).st_dev != dev:
                raise OSError("Changement de volume")
        yield Path(f"/proc/self/fd/{fd}")
    finally:
        os.close(fd)


def publish(temp, target):
    for i in range(10000):
        path = target if not i else target.with_name(f"{target.stem} ({i}){target.suffix}")
        try:
            if os.name == "nt":
                temp.rename(path)
            else:
                rename = ctypes.CDLL(None, use_errno=True).renameat2
                if rename(-100, os.fsencode(temp), -100, os.fsencode(path), 1):
                    err = ctypes.get_errno()
                    if err in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP, errno.EPERM):
                        copy_exclusive(temp, path)
                    else:
                        raise OSError(err, os.strerror(err))
            return path
        except FileExistsError:
            continue
    raise OSError("Trop de doublons")


def copy_exclusive(temp, path):
    with temp.open("rb") as src:
        dst = path.open("xb")
        try:
            with dst:
                shutil.copyfileobj(src, dst, 262144)
                dst.flush()
                os.fsync(dst.fileno())
        except Exception:
            path.unlink(missing_ok=True)
            raise


def photo_parts(name):
    if not isinstance(name, str) or re.match(r"^[A-Za-z]:", name):
        raise ValueError
    return parts(re.sub(r'[:*?"<>|]', "_", name))


def location(cfg):
    share, = parts(cfg["share_name"])
    return share, [] if cfg["folder"] == "." else parts(cfg["folder"])


def explain(exc):
    return {errno.ENOENT: "Dossier introuvable. Vérifiez le montage dans Stockage.",
            errno.EROFS: "Partage en lecture seule.",
            errno.EACCES: "Accès refusé. Vérifiez les droits du compte NAS.",
            errno.EPERM: "Opération refusée par le NAS.",
            errno.ENOSPC: "Espace libre insuffisant sur le NAS.",
            errno.EDQUOT if hasattr(errno, "EDQUOT") else 122: "Quota NAS dépassé.",
            errno.ETIMEDOUT: "Le NAS ne répond pas."}.get(exc.errno, str(exc))


def encode_jpeg(source, output):
    if source.stat().st_size > 128 * 1024**2:
        raise ValueError("HEIC supérieur à 128 Mio")
    with Image.open(source, formats=["HEIF"]) as image:
        if image.width * image.height > 64_000_000:
            raise ValueError("Photo supérieure à 64 mégapixels")
        image.load()
        metadata = {k: image.info[k] for k in ("exif", "icc_profile") if image.info.get(k)}
        with image.convert("RGB") as rgb, output.open("xb") as stream:
            rgb.save(stream, format="JPEG", quality=93, **metadata)
            stream.flush()
            os.fsync(stream.fileno())


class Settings:
    keys = ("alias", "share_name", "folder", "max_mb", "heic_to_jpg")

    def __init__(self, cfg, data):
        cfg.setdefault("heic_to_jpg", False)
        self.cfg = cfg
        self.defaults = {k: cfg[k] for k in self.keys}
        self.path = data / "preferences.json"
        self.events = deque(maxlen=30)
        self.problem = ""
        if self.path.exists():
            saved = json.loads(self.path.read_text(encoding="utf8"))
            for key in self.keys:
                if saved["defaults"].get(key) == cfg[key] and key in saved["values"]:
                    cfg[key] = saved["values"][key]

    def record(self, message, ok=False):
        self.events.appendleft(dict(at=int(time.time()), message=message, ok=ok))
        log.log(logging.INFO if ok else logging.WARNING, "%s", message)

    def save(self, values):
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(defaults=self.defaults, values=values)), encoding="utf8")
        temp.replace(self.path)
        self.cfg.update(values)


class Discovery(asyncio.DatagramProtocol):
    def __init__(self, info):
        self.info = info
        self.last = 0

    def connection_made(self, transport):
        self.transport = transport
        self.send(True)

    def send(self, announce):
        self.transport.sendto(json.dumps(dict(self.info, announce=announce)).encode(), GROUP)

    def datagram_received(self, data, addr):
        if len(data) > 8192 or time.monotonic() - self.last < .3:
            return
        with suppress(ValueError, AttributeError, RecursionError):
            peer = json.loads(data)
            if peer.get("announce") is True and peer.get("fingerprint") != self.info["fingerprint"]:
                self.last = time.monotonic()
                self.send(False)


async def open_discovery(info):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("", GROUP[1]))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                        socket.inet_aton(GROUP[0]) + bytes(4))
        sock.setblocking(False)
        return await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: Discovery(info), sock=sock)
    except BaseException:
        sock.close()
        raise


async def discover(info, settings=None):
    try:
        transport, protocol = await open_discovery(info)
    except OSError as exc:
        if settings:
            settings.record(f"Découverte UDP indisponible ({exc}). Utilisez l’adresse IP du serveur.")
        yield
        return
    if settings:
        settings.announce = lambda: protocol.send(True)
    try:
        yield
    finally:
        transport.close()


def application(cfg, fingerprint, storage=destination, settings=None, info=None):
    record = settings.record if settings else lambda *args: None
    pin = cfg["pin"]
    if not re.fullmatch("[0-9]{6}", pin):
        raise ValueError("PIN invalide")
    if info is None:
        info = {}
    info.update(alias=cfg["alias"], version="2.0", deviceModel="Home Assistant",
                deviceType="server", fingerprint=fingerprint, port=GROUP[1],
                protocol="https", download=False)
    sessions, failures = {}, {}
    slots = asyncio.Semaphore(4)
    conversion = asyncio.Lock()

    async def register(req):
        return web.json_response(dict(info, alias=cfg["alias"]))

    async def prepare(req):
        now = time.monotonic()
        ip = req.remote
        for key, s in list(sessions.items()):
            if now - s["last"] > 1800 and not s["active"]:
                del sessions[key]
        for key, (_, until) in list(failures.items()):
            if until <= now:
                del failures[key]
        count, until = failures.get(ip, (0, now + 60))
        if count >= 5 or len(failures) >= 4096:
            raise web.HTTPTooManyRequests()
        supplied = req.query.get("pin", "")
        if not secrets.compare_digest(pin.encode(), supplied.encode()):
            if supplied:
                failures[ip] = count + 1, until
                record("PIN incorrect. Vérifiez le code dans la configuration Home Assistant.")
            raise web.HTTPUnauthorized()
        if len(sessions) >= 16:
            raise web.HTTPConflict()
        try:
            files = (await req.json())["files"]
            if not isinstance(files, dict) or not 1 <= len(files) <= 5000:
                raise ValueError
            pending = {}
            total = 0
            for key, item in files.items():
                size = item["size"]
                digest = item.get("sha256")
                if type(size) != int or size < 0 or (digest and not re.fullmatch("[a-fA-F0-9]{64}", digest)):
                    raise ValueError
                total += size
                pending[key] = (secrets.token_hex(24), photo_parts(item["fileName"]), size, digest)
            if total > cfg["max_mb"] * 1048576:
                record("Envoi trop volumineux. Augmentez la limite par envoi.")
                raise web.HTTPForbidden()
        except (ValueError, KeyError, TypeError, RecursionError):
            record("Nom de fichier ou métadonnées LocalSend invalides.")
            raise web.HTTPBadRequest()
        try:
            share, base = location(cfg)
        except ValueError:
            record("Destination invalide. Choisissez un dossier dans LocalSendHA.")
            raise web.HTTPServiceUnavailable()
        def check():
            with storage(share, base):
                pass
        try:
            await asyncio.to_thread(check)
        except OSError as exc:
            record("NAS indisponible · " + explain(exc))
            raise web.HTTPServiceUnavailable()
        sid = secrets.token_hex(24)
        sessions[sid] = dict(ip=ip, pending=pending, last=now, active=0,
                             dest=(share, base, cfg.get("heic_to_jpg", False)))
        return web.json_response(dict(sessionId=sid, files={k:v[0] for k,v in pending.items()}))

    async def transfer(req):
        sid = req.query.get("sessionId")
        session = sessions.get(sid)
        if not session or session["ip"] != req.remote:
            raise web.HTTPForbidden()
        if req.path.endswith("/cancel"):
            del sessions[sid]
            return web.Response()
        key = req.query.get("fileId")
        entry = session["pending"].get(key)
        if not entry or entry[0] != req.query.get("token"):
            raise web.HTTPForbidden()
        _, names, size, digest = session["pending"].pop(key)
        session["active"] += 1
        try:
            async with slots:
                async with asyncio.timeout(86400):
                    result = await receive(req, names, size, digest, lambda: sid in sessions, *session["dest"])
            record(f"{result.name} · {size:,} octets reçus", True)
            return web.Response()
        except web.HTTPException as exc:
            record(f"Réception interrompue · {exc.reason}")
            raise
        except (TimeoutError, ConnectionError):
            record("Connexion interrompue ou délai dépassé. Relancez l’envoi.")
            raise web.HTTPRequestTimeout()
        except OSError as exc:
            record("Écriture NAS · " + explain(exc))
            raise web.HTTPServiceUnavailable()
        finally:
            session["active"] -= 1
            session["last"] = time.monotonic()
            if not session["active"] and not session["pending"]:
                sessions.pop(sid, None)

    async def receive(req, names, size, digest, alive, share, base, convert):
        context = storage(share, base + names[:-1])
        root = await asyncio.to_thread(context.__enter__)
        temp = root / (".localsend-" + secrets.token_hex(16) + ".part")
        try:
            remaining = size
            hasher = hashlib.sha256()
            stream = await asyncio.to_thread(temp.open, "xb")
            try:
                while True:
                    data = await asyncio.wait_for(req.content.read(262144), 120)
                    if not data:
                        break
                    remaining -= len(data)
                    if remaining < 0 or not alive():
                        raise web.HTTPBadRequest()
                    if digest:
                        hasher.update(data)
                    await asyncio.to_thread(stream.write, data)
                if remaining:
                    raise web.HTTPUnprocessableEntity(reason="Fichier incomplet")
                if digest and hasher.hexdigest() != digest.lower():
                    raise web.HTTPUnprocessableEntity(reason="SHA256 incorrect")
                await asyncio.to_thread(stream.flush)
                await asyncio.to_thread(os.fsync, stream.fileno())
            finally:
                await asyncio.to_thread(stream.close)
            if not alive():
                raise web.HTTPConflict()
            target = root / names[-1]
            if convert and target.suffix.lower() == ".heic":
                jpeg = temp.with_suffix(".jpg.part")
                try:
                    async with conversion:
                        if not alive():
                            raise web.HTTPConflict()
                        await asyncio.to_thread(encode_jpeg, temp, jpeg)
                    if not alive():
                        raise web.HTTPConflict()
                    return await asyncio.to_thread(publish, jpeg, target.with_suffix(".jpg"))
                except web.HTTPException:
                    raise
                except Exception as exc:
                    log.warning("Conversion HEIC impossible : %s", exc)
                    if not alive():
                        raise web.HTTPConflict()
                    original = await asyncio.to_thread(publish, temp, target)
                    record(f"Conversion JPG impossible · original conservé sous {original.name}")
                    return original
                finally:
                    await asyncio.to_thread(jpeg.unlink, missing_ok=True)
            return await asyncio.to_thread(publish, temp, target)
        finally:
            try:
                await asyncio.to_thread(temp.unlink, missing_ok=True)
            finally:
                await asyncio.to_thread(context.__exit__, None, None, None)

    app = web.Application(client_max_size=8*1048576)
    app.add_routes([web.get(API+"info", register), web.post(API+"register", register),
                    web.post(API+"prepare-upload", prepare), web.post(API+"upload", transfer),
                    web.post(API+"cancel", transfer)])
    return app


def browse(action, values, storage=destination, parent=Path("/share")):
    if action == "shares":
        shares = []
        for path in parent.iterdir():
            try:
                parts(path.name)
                with storage(path.name, [], create=False):
                    shares.append(path.name)
            except (OSError, ValueError):
                continue
        return dict(items=sorted(shares, key=str.casefold))
    share, folders = location(values)
    with storage(share, folders, create=action in ("create", "save", "test")) as root:
        if action in ("test", "save"):
            token = ".localsendha-" + secrets.token_hex(16)
            temp = root / (token + ".part")
            final = None
            stream = temp.open("xb")
            try:
                with stream as f:
                    f.write(b"LocalSendHA")
                    f.flush()
                    os.fsync(f.fileno())
                final = publish(temp, root / (token + ".test"))
                if final.read_bytes() != b"LocalSendHA":
                    raise OSError("Échec de la relecture")
            finally:
                temp.unlink(missing_ok=True)
                if final:
                    final.unlink()
            return dict(free=shutil.disk_usage(root).free)
        if action not in ("list", "create"):
            raise ValueError
        items = []
        with os.scandir(root) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."):
                    with suppress(ValueError):
                        if parts(entry.name) == [entry.name]:
                            items.append(entry.name)
        return dict(items=sorted(items, key=str.casefold), free=shutil.disk_usage(root).free)


def panel(settings, info, trusted="172.30.32.2", backend=browse):
    page = Path(__file__).with_name("panel.html").read_text(encoding="utf8")
    lock = asyncio.Lock()

    async def handle(req):
        if req.remote != trusted:
            raise web.HTTPForbidden()
        if req.method == "GET":
            if req.path == "/icon.png":
                return web.FileResponse(Path(__file__).with_name("icon.png"))
            return web.Response(text=page, content_type="text/html", headers={"Cache-Control":"no-store"})
        if req.headers.get("X-LocalSendHA") != "1" or req.content_type != "application/json":
            raise web.HTTPForbidden()
        try:
            body = await req.json()
            action = body["action"]
            if action == "state":
                return web.json_response(dict(values={k:settings.cfg[k] for k in settings.keys},
                                              problem=settings.problem, events=list(settings.events)))
            if action == "receiver":
                alias, limit = body["alias"], body["max_mb"]
                if not isinstance(alias, str) or not 1 <= len(alias.strip()) <= 48:
                    raise ValueError
                if type(limit) != int or not 1 <= limit <= 1048576:
                    raise ValueError
                values = {k:settings.cfg[k] for k in settings.keys}
                convert = body.get("heic_to_jpg", values["heic_to_jpg"])
                if type(convert) is not bool:
                    raise ValueError
                values.update(alias=alias.strip(), max_mb=limit, heic_to_jpg=convert)
                settings.save(values)
                info["alias"] = values["alias"]
                if hasattr(settings, "announce"):
                    settings.announce()
                settings.record("Réglages de réception enregistrés", True)
                return web.json_response(values)
            values = {k:body[k] for k in ("share_name", "folder")} if action != "shares" else {}
            async with lock:
                result = await asyncio.to_thread(backend, action, values)
                if action == "save":
                    settings.save({k:values.get(k, settings.cfg[k]) for k in settings.keys})
                    settings.record("Destination vérifiée et enregistrée", True)
            return web.json_response(result)
        except (ValueError, KeyError, TypeError):
            return web.json_response(dict(error="Vérifiez le nom, le chemin et la limite."), status=400)
        except OSError as exc:
            return web.json_response(dict(error=explain(exc)), status=503)

    app = web.Application(client_max_size=16384)
    app.add_routes([web.get("/", handle), web.get("/icon.png", handle), web.post("/api", handle)])
    return app


async def serve_receiver(settings, info, data, host, port):
    cfg = settings.cfg
    pin = cfg.get("pin")
    if not isinstance(pin, str) or not re.fullmatch("[0-9]{6}", pin):
        settings.problem = ("Réception suspendue. Dans Home Assistant, ouvrez LocalSendHA → "
                            "Configuration, saisissez un PIN de 6 chiffres, enregistrez et redémarrez l’application.")
        settings.record(settings.problem)
        yield
        return
    runner = None
    try:
        try:
            mask = os.umask(0o077)
            try:
                context, fingerprint = certificate(data)
            finally:
                os.umask(mask)
            receiver = application(cfg, fingerprint, settings=settings, info=info)
            runner = web.AppRunner(receiver, access_log=None, auto_decompress=False)
            await runner.setup()
            await web.TCPSite(runner, host, port, ssl_context=context).start()
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            if isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE:
                settings.problem = (f"Port TCP {port} occupé. Arrêtez l’ancienne installation "
                                    "LocalSend ou LocalSendHA puis redémarrez cette application.")
            else:
                settings.problem = f"Démarrage HTTPS impossible ({exc}). Consultez le journal."
            settings.record(settings.problem)
            yield
            return
        log.info("Récepteur HTTPS démarré sur le port %s", port)
        discovery = discover(info, settings)
        await anext(discovery)
        try:
            yield
        finally:
            await discovery.aclose()
    finally:
        if runner:
            await runner.cleanup()


def startup(data, host="0.0.0.0", port=GROUP[1], trusted="172.30.32.2"):
    cfg = json.loads((data / "options.json").read_text())
    settings = Settings(cfg, data)
    info = {}
    ui = panel(settings, info, trusted)
    ui.cleanup_ctx.append(lambda app: serve_receiver(settings, info, data, host, port))
    return ui


def certificate(data):
    pem = data / "identity.pem"
    if not pem.exists():
        key, cert = data / "key.tmp", data / "cert.tmp"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-subj", "/CN=LocalSend", "-days", "3650",
                        "-keyout", key, "-out", cert], check=True, stderr=subprocess.PIPE)
        key.write_bytes(cert.read_bytes() + key.read_bytes())
        key.replace(pem)
        cert.unlink()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem)
    der = ssl.PEM_cert_to_DER_cert(pem.read_text().split("-----BEGIN PRIVATE KEY")[0].strip())
    return ctx, hashlib.sha256(der).hexdigest()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    os.umask(0o022)
    data = Path("/data")
    try:
        web.run_app(startup(data), host="0.0.0.0", port=51848, access_log=None)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE:
            raise
        raise SystemExit("Port 51848 occupé. Arrêtez l’autre instance de LocalSendHA avant de démarrer.")



