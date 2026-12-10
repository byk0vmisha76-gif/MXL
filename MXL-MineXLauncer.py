#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MXL-MineXLauncer — лаунчер Minecraft: Java Edition.

Поддерживает ВСЕ версии из официального манифеста Mojang:
  релизы, снапшоты, Beta (old_beta), Alpha (old_alpha) + локальные версии
  (например, установленные Fabric/Forge-профили в папке versions).

Только стандартная библиотека Python 3.8+ (tkinter, urllib).
Запуск:  python MXL-MineXLauncer.py
"""

import hashlib
import json
import os
import platform
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

APP_NAME = "MXL-MineXLauncer"
APP_VERSION = "1.1.0"

MANIFEST_URL = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
RESOURCES_URL = "https://resources.download.minecraft.net/"
LIBRARIES_URL = "https://libraries.minecraft.net/"
USER_AGENT = f"{APP_NAME}/{APP_VERSION}"

# Ely.by (Yggdrasil-совместимая авторизация + скины через authlib-injector)
ELY_AUTH = "https://authserver.ely.by/auth"
ELY_INJECTOR_META = "https://authserver.ely.by/api/authlib-injector"
AUTHLIB_LATEST = "https://authlib-injector.yushi.moe/artifact/latest.json"
AUTHLIB_FALLBACK = ("https://github.com/yushijinhun/authlib-injector/releases/"
                    "download/v1.2.5/authlib-injector-1.2.5.jar")

TYPE_NAMES = {
    "release": "Релиз",
    "snapshot": "Снапшот",
    "old_beta": "Beta",
    "old_alpha": "Alpha",
    "local": "Локальная",
}

# --------------------------------------------------------------------------
#  Платформа
# --------------------------------------------------------------------------

_sys = platform.system()
OS_NAME = {"Windows": "windows", "Darwin": "osx", "Linux": "linux"}.get(_sys, "linux")
_m = platform.machine().lower()
IS64 = sys.maxsize > 2 ** 32
if _m in ("arm64", "aarch64"):
    OS_ARCH = "arm64"
elif not IS64:
    OS_ARCH = "x86"
else:
    OS_ARCH = "x86_64"


def default_root() -> Path:
    if OS_NAME == "windows":
        return Path(os.environ.get("APPDATA", str(Path.home()))) / ".mxl-minexlauncher"
    if OS_NAME == "osx":
        return Path.home() / "Library" / "Application Support" / "mxl-minexlauncher"
    return Path.home() / ".mxl-minexlauncher"


# --------------------------------------------------------------------------
#  Вспомогательные функции
# --------------------------------------------------------------------------

def sha1_of(path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def http_get(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def download_file(url, dest, sha1=None, size=None, retries=3):
    """Скачивает файл, если его нет или он повреждён."""
    dest = Path(dest)
    if dest.exists():
        if size is not None and dest.stat().st_size == size:
            return
        if size is None and (not sha1 or sha1_of(dest) == sha1):
            return
    dest.parent.mkdir(parents=True, exist_ok=True)
    last = None
    for attempt in range(retries):
        tmp = dest.with_name(dest.name + ".part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
                shutil.copyfileobj(r, f)
            if sha1 and sha1_of(tmp) != sha1:
                raise IOError("не совпала контрольная сумма SHA-1")
            os.replace(tmp, dest)
            return
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1 + attempt)
    raise RuntimeError(f"Не удалось скачать {url}: {last}")


def maven_path(name: str) -> str:
    """group:artifact:version[:classifier] -> путь в maven-репозитории."""
    ext = "jar"
    if "@" in name:
        name, ext = name.split("@", 1)
    parts = name.split(":")
    group, artifact, version = parts[0], parts[1], parts[2]
    classifier = parts[3] if len(parts) > 3 else None
    fname = f"{artifact}-{version}" + (f"-{classifier}" if classifier else "") + f".{ext}"
    return f"{group.replace('.', '/')}/{artifact}/{version}/{fname}"


def offline_uuid(name: str) -> str:
    h = bytearray(hashlib.md5(("OfflinePlayer:" + name).encode("utf-8")).digest())
    h[6] = (h[6] & 0x0F) | 0x30
    h[8] = (h[8] & 0x3F) | 0x80
    return uuid.UUID(bytes=bytes(h)).hex


# --------------------------------------------------------------------------
#  Правила (rules) из JSON версий
# --------------------------------------------------------------------------

def _os_version() -> str:
    if OS_NAME == "windows":
        return platform.version()
    if OS_NAME == "osx":
        return platform.mac_ver()[0]
    return platform.release()


def rule_matches(rule: dict) -> bool:
    if "features" in rule:  # demo / custom resolution и т.п. — не используем
        return False
    os_r = rule.get("os")
    if os_r:
        if "name" in os_r and os_r["name"] != OS_NAME:
            return False
        if "arch" in os_r and os_r["arch"] != OS_ARCH:
            return False
        if "version" in os_r:
            try:
                if not re.search(os_r["version"], _os_version()):
                    return False
            except re.error:
                return False
    return True


def rules_allow(rules) -> bool:
    if not rules:
        return True
    allowed = False
    for r in rules:
        if rule_matches(r):
            allowed = r.get("action") == "allow"
    return allowed


# --------------------------------------------------------------------------
#  Java
# --------------------------------------------------------------------------

def java_major(path: str):
    try:
        kwargs = {}
        if OS_NAME == "windows":
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        p = subprocess.run([path, "-version"], capture_output=True, text=True,
                           timeout=15, **kwargs)
        out = (p.stderr or "") + (p.stdout or "")
        m = re.search(r'version "(\d+)(?:\.(\d+))?', out)
        if not m:
            return None
        major = int(m.group(1))
        if major == 1 and m.group(2):
            major = int(m.group(2))
        return major
    except Exception:  # noqa: BLE001
        return None


def pick_java(required: int, settings: dict, log=print):
    """Возвращает (путь, мажорная версия) или (None, текст ошибки)."""
    exe = "java.exe" if OS_NAME == "windows" else "java"
    cands = []
    if required <= 8 and settings.get("java8"):
        cands.append(settings["java8"])
    if settings.get("java"):
        cands.append(settings["java"])
    jh = os.environ.get("JAVA_HOME")
    if jh:
        cands.append(os.path.join(jh, "bin", exe))
    w = shutil.which("java")
    if w:
        cands.append(w)

    found = []
    seen = set()
    for c in cands:
        if c in seen:
            continue
        seen.add(c)
        m = java_major(c)
        if m:
            found.append((c, m))
    if not found:
        return None, ("Java не найдена. Установите Java и/или укажите путь к ней "
                      "в настройках лаунчера.")
    # точное совпадение для старых версий (Java 8), иначе >= требуемой
    if required <= 8:
        for c, m in found:
            if m == 8:
                return c, m
    for c, m in found:
        if m >= required:
            if required <= 8 and m > 8:
                log(f"[!] Эта версия рассчитана на Java 8, а найдена Java {m}. "
                    "Старые версии (до 1.16) могут не запуститься — "
                    "укажите путь к Java 8 в настройках.")
            return c, m
    best = max(found, key=lambda x: x[1])
    return None, f"Нужна Java {required}+, а найдена Java {best[1]}. Укажите другую Java в настройках."


# --------------------------------------------------------------------------
#  Ely.by
# --------------------------------------------------------------------------

class AuthError(Exception):
    def __init__(self, msg, needs_2fa=False):
        super().__init__(msg)
        self.needs_2fa = needs_2fa


def ely_post(endpoint: str, payload: dict) -> dict:
    req = urllib.request.Request(
        f"{ELY_AUTH}/{endpoint}", data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read()
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read())
        except Exception:  # noqa: BLE001
            err = {}
        msg = err.get("errorMessage") or err.get("error") or f"HTTP {e.code}"
        raise AuthError(msg, needs_2fa="two factor" in msg.lower())


def ely_login(login: str, password: str, totp: str, client_token: str) -> dict:
    """Вход на Ely.by. Пароль нигде не сохраняется — только токен."""
    if totp:
        password = f"{password}:{totp}"  # так Ely.by принимает код двухфакторки
    try:
        r = ely_post("authenticate", {
            "agent": {"name": "Minecraft", "version": 1},
            "username": login, "password": password,
            "clientToken": client_token, "requestUser": True})
    except AuthError as e:
        if e.needs_2fa:
            raise AuthError("Включена двухфакторная защита — введите код 2FA.", True)
        if "invalid credentials" in str(e).lower():
            raise AuthError("Неверный логин или пароль.")
        raise
    except OSError as e:
        raise AuthError(f"Нет связи с Ely.by: {e}")
    prof = r.get("selectedProfile")
    if not prof:
        raise AuthError("На аккаунте Ely.by нет профиля Minecraft.")
    return {"username": prof["name"], "uuid": prof["id"],
            "accessToken": r["accessToken"], "clientToken": r.get("clientToken", client_token)}


def ely_ensure(acc: dict) -> dict:
    """Проверяет токен, при необходимости обновляет его. Без сети — оставляет как есть."""
    data = {"accessToken": acc["accessToken"], "clientToken": acc["clientToken"]}
    try:
        ely_post("validate", data)
        return acc
    except AuthError:
        pass
    except OSError:
        return acc
    try:
        r = ely_post("refresh", data)
    except AuthError:
        raise AuthError("Сессия Ely.by истекла — войдите заново.")
    except OSError:
        return acc
    acc["accessToken"] = r.get("accessToken", acc["accessToken"])
    return acc


def ensure_authlib(root: Path, log=print) -> Path:
    """authlib-injector нужен, чтобы игра ходила на серверы Ely.by и показывала скины."""
    jar = Path(root) / "authlib-injector.jar"
    if jar.exists() and jar.stat().st_size > 0:
        return jar
    log("Скачиваю authlib-injector (скины Ely.by)…")
    try:
        meta = json.loads(http_get(AUTHLIB_LATEST))
        sha = meta.get("checksums", {}).get("sha256")
        tmp = jar.with_name(jar.name + ".part")
        tmp.write_bytes(http_get(meta["download_url"], timeout=60))
        if sha and hashlib.sha256(tmp.read_bytes()).hexdigest() != sha:
            raise IOError("не совпала контрольная сумма")
        os.replace(tmp, jar)
    except Exception as e:  # noqa: BLE001
        log(f"[!] Основной источник недоступен ({e}), пробую GitHub…")
        download_file(AUTHLIB_FALLBACK, jar)
    return jar


# --------------------------------------------------------------------------
#  Ядро лаунчера
# --------------------------------------------------------------------------

class Core:
    def __init__(self, root, log=print, progress=None):
        self.root = Path(root)
        self.mc = self.root / "minecraft"
        self.legacy_home = self.root / "legacy_home"
        self.log = log
        self.progress = progress or (lambda done, total, label: None)
        self.mc.mkdir(parents=True, exist_ok=True)

    # ---- манифест ----
    def fetch_manifest(self) -> dict:
        cache = self.root / "version_manifest_v2.json"
        try:
            raw = http_get(MANIFEST_URL)
            data = json.loads(raw)
            cache.write_bytes(raw)
            return data
        except Exception as e:  # noqa: BLE001
            if cache.exists():
                self.log(f"[!] Нет сети ({e}). Использую сохранённый список версий.")
                return json.loads(cache.read_text(encoding="utf-8"))
            raise

    def local_versions(self) -> list:
        res = []
        vdir = self.mc / "versions"
        if not vdir.exists():
            return res
        for d in sorted(vdir.iterdir()):
            jf = d / f"{d.name}.json"
            if d.is_dir() and jf.exists():
                try:
                    j = json.loads(jf.read_text(encoding="utf-8"))
                    res.append({"id": d.name, "type": j.get("type", "local"),
                                "releaseTime": j.get("releaseTime", ""), "url": None})
                except Exception:  # noqa: BLE001
                    pass
        return res

    def is_installed(self, vid: str) -> bool:
        return (self.mc / "versions" / vid / f"{vid}.json").exists()

    # ---- JSON версии ----
    def load_version(self, vid: str) -> dict:
        jf = self.mc / "versions" / vid / f"{vid}.json"
        data = json.loads(jf.read_text(encoding="utf-8"))
        parent_id = data.get("inheritsFrom")
        if parent_id:
            parent = self.load_version(parent_id)
            merged = dict(parent)
            for k, v in data.items():
                if k in ("libraries",):
                    continue
                if k == "arguments":
                    pa = parent.get("arguments", {})
                    merged["arguments"] = {
                        "game": pa.get("game", []) + v.get("game", []),
                        "jvm": pa.get("jvm", []) + v.get("jvm", []),
                    }
                else:
                    merged[k] = v
            merged["libraries"] = data.get("libraries", []) + parent.get("libraries", [])
            merged["jar"] = data.get("jar", parent.get("jar", parent_id))
            merged["id"] = data.get("id", vid)
            return merged
        data.setdefault("jar", vid)
        return data

    # ---- библиотеки ----
    def collect_libraries(self, data: dict):
        cp, downloads, natives = [], [], []
        seen = set()
        for lib in data.get("libraries", []):
            if not rules_allow(lib.get("rules")):
                continue
            name = lib.get("name", "")
            dl = lib.get("downloads")
            if dl is None:
                try:
                    path = maven_path(name)
                except Exception:  # noqa: BLE001
                    continue
                base = lib.get("url", LIBRARIES_URL)
                if not base.endswith("/"):
                    base += "/"
                if path not in seen:
                    seen.add(path)
                    cp.append(path)
                    downloads.append({"path": path, "url": base + path})
                continue
            art = dl.get("artifact")
            if art and art.get("url") and art["path"] not in seen:
                seen.add(art["path"])
                cp.append(art["path"])
                downloads.append(art)
            nat = lib.get("natives")
            if nat and OS_NAME in nat:
                cls = nat[OS_NAME].replace("${arch}", "64" if IS64 else "32")
                n = dl.get("classifiers", {}).get(cls)
                if n:
                    downloads.append(n)
                    natives.append((n["path"], lib.get("extract", {}).get("exclude", ["META-INF/"])))
        return cp, downloads, natives

    def extract_natives(self, vid, natives):
        ndir = self.mc / "versions" / vid / "natives"
        ndir.mkdir(parents=True, exist_ok=True)
        base = ndir.resolve()
        for path, exclude in natives:
            jar = self.mc / "libraries" / path
            if not jar.exists():
                continue
            with zipfile.ZipFile(jar) as z:
                for info in z.infolist():
                    if info.is_dir() or any(info.filename.startswith(e) for e in exclude):
                        continue
                    target = (ndir / info.filename).resolve()
                    if not str(target).startswith(str(base)):
                        continue  # защита от zip-slip
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)

    # ---- пути для старых (pre-1.6) версий ----
    def legacy_game_dir(self) -> Path:
        if OS_NAME == "osx":
            return self.legacy_home / "Library" / "Application Support" / "minecraft"
        return self.legacy_home / ".minecraft"

    # ---- установка ----
    def install(self, entry: dict) -> dict:
        vid = entry["id"]
        vdir = self.mc / "versions" / vid
        vdir.mkdir(parents=True, exist_ok=True)
        jf = vdir / f"{vid}.json"

        if entry.get("url"):
            self.log(f"Скачиваю описание версии {vid}…")
            download_file(entry["url"], jf, entry.get("sha1"))
        elif not jf.exists():
            raise RuntimeError(f"Нет данных для версии {vid}")

        data = self.load_version(vid)
        jar_id = data.get("jar", vid)

        # родительская версия (для модовых профилей) может быть не скачана
        if data.get("inheritsFrom") and not self.is_installed(data["inheritsFrom"]):
            raise RuntimeError(f"Сначала установите базовую версию {data['inheritsFrom']}")

        tasks = []  # (url, dest, sha1, size, label)

        # клиент
        client = data.get("downloads", {}).get("client")
        jar_path = self.mc / "versions" / jar_id / f"{jar_id}.jar"
        if client:
            tasks.append((client["url"], jar_path, client.get("sha1"), client.get("size"), f"{jar_id}.jar"))
        elif not jar_path.exists():
            raise RuntimeError("У версии нет клиентского .jar файла")

        # библиотеки
        _, lib_dl, natives = self.collect_libraries(data)
        for a in lib_dl:
            tasks.append((a["url"], self.mc / "libraries" / a["path"], a.get("sha1"),
                          a.get("size"), Path(a["path"]).name))

        # логирование
        log_cfg = data.get("logging", {}).get("client", {}).get("file")
        if log_cfg:
            tasks.append((log_cfg["url"], self.mc / "assets" / "log_configs" / log_cfg["id"],
                          log_cfg.get("sha1"), log_cfg.get("size"), log_cfg["id"]))

        # ассеты
        idx = None
        ai = data.get("assetIndex")
        if ai:
            idx_path = self.mc / "assets" / "indexes" / f"{ai['id']}.json"
            self.log("Скачиваю индекс ассетов…")
            download_file(ai["url"], idx_path, ai.get("sha1"), ai.get("size"))
            idx = json.loads(idx_path.read_text(encoding="utf-8"))
            for name, o in idx.get("objects", {}).items():
                h = o["hash"]
                tasks.append((RESOURCES_URL + h[:2] + "/" + h,
                              self.mc / "assets" / "objects" / h[:2] / h, h, o["size"], name))

        total = len(tasks)
        self.log(f"Нужно проверить/скачать файлов: {total}")
        done = [0]
        lock = threading.Lock()

        def work(t):
            url, dest, sha1, size, label = t
            download_file(url, dest, sha1, size)
            with lock:
                done[0] += 1
                if done[0] % 20 == 0 or done[0] == total:
                    self.progress(done[0], total, label)

        self.progress(0, max(total, 1), "")
        with ThreadPoolExecutor(max_workers=16) as pool:
            for fut in [pool.submit(work, t) for t in tasks]:
                fut.result()

        # natives
        if natives:
            self.extract_natives(vid, natives)

        # старые ассеты (virtual / map_to_resources)
        if idx and (idx.get("virtual") or idx.get("map_to_resources")):
            self.log("Раскладываю ассеты для старой версии…")
            for name, o in idx["objects"].items():
                h = o["hash"]
                src = self.mc / "assets" / "objects" / h[:2] / h
                targets = []
                if idx.get("virtual"):
                    targets.append(self.mc / "assets" / "virtual" / "legacy" / name)
                if idx.get("map_to_resources"):
                    targets.append(self.legacy_game_dir() / "resources" / name)
                for t in targets:
                    if not t.exists() and src.exists():
                        t.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(src, t)

        self.progress(total, max(total, 1), "готово")
        self.log(f"Версия {vid} установлена.")
        return data

    # ---- команда запуска ----
    def required_java(self, data: dict) -> int:
        jv = data.get("javaVersion", {})
        return int(jv.get("majorVersion", 8))

    def build_command(self, vid, username, ram_mb, java_exec, extra_jvm="", account=None):
        data = self.load_version(vid)
        jar_id = data.get("jar", vid)
        cp_paths, _, _ = self.collect_libraries(data)
        cp = [str(self.mc / "libraries" / p) for p in cp_paths]
        cp.append(str(self.mc / "versions" / jar_id / f"{jar_id}.jar"))

        ai = data.get("assetIndex", {})
        idx_id = ai.get("id", "legacy")
        idx = {}
        idx_file = self.mc / "assets" / "indexes" / f"{idx_id}.json"
        if idx_file.exists():
            idx = json.loads(idx_file.read_text(encoding="utf-8"))
        is_resources = bool(idx.get("map_to_resources"))
        is_virtual = bool(idx.get("virtual"))

        game_dir = self.legacy_game_dir() if is_resources else self.mc
        game_dir.mkdir(parents=True, exist_ok=True)
        assets_root = self.mc / "assets"
        game_assets = (assets_root / "virtual" / "legacy") if is_virtual else assets_root
        if is_resources:
            game_assets = game_dir / "resources"

        natives_dir = self.mc / "versions" / vid / "natives"
        if account:  # Ely.by
            username = account["username"]
            uid = account["uuid"]
            token = account["accessToken"]
            session = f"token:{token}:{uid}"
            utype = "mojang"
        else:
            uid = offline_uuid(username)
            token, session, utype = "0", "0", "legacy"
        variables = {
            "auth_player_name": username,
            "version_name": vid,
            "game_directory": str(game_dir),
            "assets_root": str(assets_root),
            "assets_index_name": idx_id,
            "auth_uuid": uid,
            "auth_access_token": token,
            "auth_session": session,
            "auth_xuid": "0",
            "clientid": "0",
            "user_type": utype,
            "user_properties": "{}",
            "version_type": data.get("type", "release"),
            "game_assets": str(game_assets),
            "natives_directory": str(natives_dir),
            "launcher_name": APP_NAME,
            "launcher_version": APP_VERSION,
            "classpath": os.pathsep.join(cp),
            "classpath_separator": os.pathsep,
            "library_directory": str(self.mc / "libraries"),
        }

        def subst(s: str) -> str:
            s = re.sub(r"\$\{(\w+)\}", lambda m: variables.get(m.group(1), ""), s)
            return s

        def expand(items):
            out = []
            for a in items:
                if isinstance(a, str):
                    out.append(subst(a))
                elif rules_allow(a.get("rules")):
                    v = a.get("value", [])
                    out.extend(subst(x) for x in ([v] if isinstance(v, str) else v))
            return out

        if "arguments" in data:
            jvm_args = expand(data["arguments"].get("jvm", []))
            game_args = expand(data["arguments"].get("game", []))
        else:
            jvm_args = ["-Djava.library.path=" + str(natives_dir), "-cp", os.pathsep.join(cp)]
            game_args = [subst(x) for x in data.get("minecraftArguments", "").split()]

        # для не-аргументных JSON и страховка, если -cp не был добавлен
        if "-cp" not in jvm_args and "-classpath" not in jvm_args:
            jvm_args += ["-cp", os.pathsep.join(cp)]
        if not any(a.startswith("-Djava.library.path") for a in jvm_args):
            jvm_args.append("-Djava.library.path=" + str(natives_dir))

        # конфиг логирования (закрывает Log4Shell в 1.7–1.18)
        lc = data.get("logging", {}).get("client")
        if lc and lc.get("file"):
            p = self.mc / "assets" / "log_configs" / lc["file"]["id"]
            arg = lc.get("argument", "-Dlog4j.configurationFile=${path}").replace("${path}", str(p))
            jvm_args.append(arg)

        env = os.environ.copy()
        if is_resources:  # версии до 1.6 игнорируют --gameDir
            jvm_args.append("-Duser.home=" + str(self.legacy_home))
            if OS_NAME == "windows":
                env["APPDATA"] = str(self.legacy_home)
                (self.legacy_home / ".minecraft").mkdir(parents=True, exist_ok=True)

        cmd = [java_exec, f"-Xmx{int(ram_mb)}M", "-Xms256M"]
        if account:
            cmd.append(f"-javaagent:{self.root / 'authlib-injector.jar'}={ELY_INJECTOR_META}")
        cmd += jvm_args
        if extra_jvm.strip():
            cmd += shlex.split(extra_jvm, posix=(OS_NAME != "windows"))
        cmd.append(data["mainClass"])
        cmd += game_args
        return cmd, str(game_dir), env


# --------------------------------------------------------------------------
#  Настройки
# --------------------------------------------------------------------------

DEFAULT_SETTINGS = {
    "username": "Player",
    "auth_mode": "offline",
    "ely": {},
    "ram": 2048,
    "java": "",
    "java8": "",
    "jvm_args": "",
    "last_version": "",
    "show_release": True,
    "show_snapshot": False,
    "show_old_beta": True,
    "show_old_alpha": True,
    "show_local": True,
}


def load_settings(root: Path) -> dict:
    s = dict(DEFAULT_SETTINGS)
    f = root / "mxl_settings.json"
    if f.exists():
        try:
            s.update(json.loads(f.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    return s


def save_settings(root: Path, s: dict):
    root.mkdir(parents=True, exist_ok=True)
    (root / "mxl_settings.json").write_text(json.dumps(s, indent=2, ensure_ascii=False),
                                            encoding="utf-8")


# --------------------------------------------------------------------------
#  GUI
# --------------------------------------------------------------------------

def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog

    BG = "#12141a"
    PANEL = "#1b1e27"
    FIELD = "#242836"
    FG = "#e6e8ee"
    MUTED = "#8b91a3"
    ACCENT = "#3ddc84"
    ACCENT_D = "#2bb36a"

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title(f"{APP_NAME} {APP_VERSION}")
            self.geometry("1040x780")
            self.minsize(900, 700)
            self.configure(bg=BG)

            self.root_dir = default_root()
            self.root_dir.mkdir(parents=True, exist_ok=True)
            self.settings = load_settings(self.root_dir)
            self.q = queue.Queue()
            self.core = Core(self.root_dir,
                             log=lambda m: self.q.put(("log", m)),
                             progress=lambda d, t, l: self.q.put(("progress", d, t, l)))
            self.versions = []
            self.busy = False

            self._style()
            self._ui()
            self.after(80, self._pump)
            self.protocol("WM_DELETE_WINDOW", self._close)
            self.log(f"{APP_NAME} {APP_VERSION}. Папка данных: {self.root_dir}")
            self.set_status("Загружаю список версий…")
            threading.Thread(target=self._load_manifest, daemon=True).start()

        # ---------- оформление ----------
        def _style(self):
            st = ttk.Style(self)
            st.theme_use("clam")
            st.configure(".", background=BG, foreground=FG, fieldbackground=FIELD,
                         bordercolor=PANEL, lightcolor=PANEL, darkcolor=PANEL,
                         troughcolor=FIELD, font=("Segoe UI", 10))
            st.configure("TFrame", background=BG)
            st.configure("Panel.TFrame", background=PANEL)
            st.configure("TLabel", background=BG, foreground=FG)
            st.configure("Panel.TLabel", background=PANEL, foreground=FG)
            st.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
            st.configure("Title.TLabel", background=BG, foreground=ACCENT,
                         font=("Segoe UI", 20, "bold"))
            st.configure("Sub.TLabel", background=BG, foreground=MUTED)
            st.configure("TRadiobutton", background=PANEL, foreground=FG)
            st.map("TRadiobutton", background=[("active", PANEL)])
            st.configure("TCheckbutton", background=PANEL, foreground=FG)
            st.map("TCheckbutton", background=[("active", PANEL)])
            st.configure("TEntry", fieldbackground=FIELD, foreground=FG, insertcolor=FG)
            st.configure("TButton", background=FIELD, foreground=FG, padding=6, borderwidth=0)
            st.map("TButton", background=[("active", "#2f3448")])
            st.configure("Play.TButton", background=ACCENT, foreground="#08110c",
                         font=("Segoe UI", 14, "bold"), padding=10)
            st.map("Play.TButton", background=[("active", ACCENT_D), ("disabled", "#2a3b32")],
                   foreground=[("disabled", "#5a6a60")])
            st.configure("Treeview", background=FIELD, fieldbackground=FIELD,
                         foreground=FG, rowheight=24, borderwidth=0)
            st.map("Treeview", background=[("selected", "#2d6a4a")],
                   foreground=[("selected", "#ffffff")])
            st.configure("Treeview.Heading", background=PANEL, foreground=MUTED,
                         relief="flat", font=("Segoe UI", 9, "bold"))
            st.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor=FIELD,
                         borderwidth=0)
            st.configure("Vertical.TScrollbar", background=PANEL, troughcolor=FIELD,
                         arrowcolor=MUTED)

        # ---------- интерфейс ----------
        def _ui(self):
            header = ttk.Frame(self)
            header.pack(fill="x", padx=18, pady=(14, 6))
            ttk.Label(header, text="MXL", style="Title.TLabel").pack(side="left")
            ttk.Label(header, text="  MineXLauncer", style="Sub.TLabel",
                      font=("Segoe UI", 12)).pack(side="left", pady=(8, 0))
            ttk.Label(header, text=f"v{APP_VERSION}", style="Sub.TLabel").pack(side="right")

            body = ttk.Frame(self)
            body.pack(fill="both", expand=True, padx=18, pady=(0, 14))
            body.columnconfigure(0, weight=3)
            body.columnconfigure(1, weight=2)
            body.rowconfigure(0, weight=1)

            # --- левая панель: версии ---
            left = ttk.Frame(body, style="Panel.TFrame", padding=12)
            left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
            left.rowconfigure(2, weight=1)
            left.columnconfigure(0, weight=1)

            flt = ttk.Frame(left, style="Panel.TFrame")
            flt.grid(row=0, column=0, columnspan=2, sticky="ew")
            self.f_vars = {}
            for key, text in (("show_release", "Релизы"), ("show_snapshot", "Снапшоты"),
                              ("show_old_beta", "Beta"), ("show_old_alpha", "Alpha"),
                              ("show_local", "Локальные")):
                v = tk.BooleanVar(value=self.settings.get(key, True))
                self.f_vars[key] = v
                ttk.Checkbutton(flt, text=text, variable=v,
                                command=self.refresh_list).pack(side="left", padx=(0, 10))

            self.search = tk.StringVar()
            self.search.trace_add("write", lambda *_: self.refresh_list())
            ttk.Entry(left, textvariable=self.search).grid(row=1, column=0, columnspan=2,
                                                         sticky="ew", pady=8)

            cols = ("id", "type", "date", "inst")
            self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
            for c, t, w in (("id", "Версия", 170), ("type", "Тип", 90),
                            ("date", "Дата выхода", 110), ("inst", "", 40)):
                self.tree.heading(c, text=t)
                self.tree.column(c, width=w, anchor="w" if c != "inst" else "center")
            self.tree.tag_configure("old_beta", foreground="#f0a050")
            self.tree.tag_configure("old_alpha", foreground="#e8707a")
            self.tree.tag_configure("snapshot", foreground="#6cb6ff")
            self.tree.tag_configure("local", foreground="#c39bff")
            sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
            self.tree.configure(yscrollcommand=sb.set)
            self.tree.grid(row=2, column=0, sticky="nsew")
            sb.grid(row=2, column=1, sticky="ns")
            self.tree.bind("<<TreeviewSelect>>", self._on_select)
            self.tree.bind("<Double-1>", lambda e: self.play())

            self.count_lbl = ttk.Label(left, text="", style="Muted.TLabel")
            self.count_lbl.grid(row=3, column=0, sticky="w", pady=(6, 0))

            # --- правая панель ---
            right = ttk.Frame(body, style="Panel.TFrame", padding=14)
            right.grid(row=0, column=1, sticky="nsew")
            right.columnconfigure(0, weight=1)

            self.sel_lbl = ttk.Label(right, text="Версия не выбрана", style="Panel.TLabel",
                                     font=("Segoe UI", 13, "bold"))
            self.sel_lbl.grid(row=0, column=0, sticky="w")
            self.sel_info = ttk.Label(right, text="", style="Muted.TLabel")
            self.sel_info.grid(row=1, column=0, sticky="w", pady=(0, 10))

            r = 2
            ttk.Label(right, text="Аккаунт", style="Panel.TLabel").grid(row=r, column=0, sticky="w")
            self.mode_var = tk.StringVar(value=self.settings.get("auth_mode", "offline"))
            mf = ttk.Frame(right, style="Panel.TFrame")
            mf.grid(row=r + 1, column=0, sticky="ew", pady=(2, 4))
            ttk.Radiobutton(mf, text="Офлайн (свой ник)", value="offline", variable=self.mode_var,
                            command=self._update_account_ui).pack(side="left", padx=(0, 12))
            ttk.Radiobutton(mf, text="Ely.by (ник и скин)", value="ely", variable=self.mode_var,
                            command=self._update_account_ui).pack(side="left")

            ttk.Label(right, text="Никнейм", style="Panel.TLabel").grid(row=r + 2, column=0, sticky="w")
            self.user_var = tk.StringVar(value=self.settings["username"])
            nf = ttk.Frame(right, style="Panel.TFrame")
            nf.grid(row=r + 3, column=0, sticky="ew", pady=(2, 8))
            nf.columnconfigure(0, weight=1)
            self.user_entry = ttk.Entry(nf, textvariable=self.user_var)
            self.user_entry.grid(row=0, column=0, sticky="ew")
            self.ely_btn = ttk.Button(nf, text="Войти", width=9, command=self._ely_btn_click)
            self.ely_btn.grid(row=0, column=1, padx=(4, 0))
            self.ely = dict(self.settings.get("ely") or {})
            self._ely_dlg = None

            r += 4
            self.ram_var = tk.IntVar(value=int(self.settings["ram"]))
            self.ram_lbl = ttk.Label(right, text="", style="Panel.TLabel")
            self.ram_lbl.grid(row=r, column=0, sticky="w")
            sc = tk.Scale(right, from_=512, to=16384, resolution=256, orient="horizontal",
                          variable=self.ram_var, showvalue=False, bg=PANEL, fg=FG,
                          troughcolor=FIELD, highlightthickness=0, bd=0,
                          activebackground=ACCENT, command=lambda v: self._ram_text())
            sc.grid(row=r + 1, column=0, sticky="ew", pady=(0, 8))
            self._ram_text()

            r += 2
            ttk.Label(right, text="Java (путь к java / javaw, пусто = авто)",
                      style="Panel.TLabel").grid(row=r, column=0, sticky="w")
            self.java_var = tk.StringVar(value=self.settings["java"])
            jr = ttk.Frame(right, style="Panel.TFrame")
            jr.grid(row=r + 1, column=0, sticky="ew", pady=(2, 8))
            jr.columnconfigure(0, weight=1)
            ttk.Entry(jr, textvariable=self.java_var).grid(row=0, column=0, sticky="ew")
            ttk.Button(jr, text="…", width=3,
                       command=lambda: self._browse(self.java_var)).grid(row=0, column=1, padx=(4, 0))

            r += 2
            ttk.Label(right, text="Java 8 (для старых версий и Beta/Alpha, необязательно)",
                      style="Panel.TLabel").grid(row=r, column=0, sticky="w")
            self.java8_var = tk.StringVar(value=self.settings["java8"])
            jr = ttk.Frame(right, style="Panel.TFrame")
            jr.grid(row=r + 1, column=0, sticky="ew", pady=(2, 8))
            jr.columnconfigure(0, weight=1)
            ttk.Entry(jr, textvariable=self.java8_var).grid(row=0, column=0, sticky="ew")
            ttk.Button(jr, text="…", width=3,
                       command=lambda: self._browse(self.java8_var)).grid(row=0, column=1, padx=(4, 0))

            r += 2
            ttk.Label(right, text="Доп. JVM-аргументы", style="Panel.TLabel").grid(row=r, column=0, sticky="w")
            self.jvm_var = tk.StringVar(value=self.settings["jvm_args"])
            ttk.Entry(right, textvariable=self.jvm_var).grid(row=r + 1, column=0, sticky="ew", pady=(2, 10))

            r += 2
            btns = ttk.Frame(right, style="Panel.TFrame")
            btns.grid(row=r, column=0, sticky="ew")
            btns.columnconfigure(0, weight=1)
            self.play_btn = ttk.Button(btns, text="▶  ИГРАТЬ", style="Play.TButton", command=self.play)
            self.play_btn.grid(row=0, column=0, sticky="ew")
            sub = ttk.Frame(right, style="Panel.TFrame")
            sub.grid(row=r + 1, column=0, sticky="ew", pady=(6, 0))
            sub.columnconfigure((0, 1), weight=1)
            self.dl_btn = ttk.Button(sub, text="Только скачать", command=lambda: self.play(launch=False))
            self.dl_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
            ttk.Button(sub, text="Папка игры", command=self.open_folder).grid(row=0, column=1, sticky="ew", padx=(3, 0))

            r += 2
            self.pbar = ttk.Progressbar(right, mode="determinate")
            self.pbar.grid(row=r, column=0, sticky="ew", pady=(12, 2))
            self.status = ttk.Label(right, text="", style="Muted.TLabel")
            self.status.grid(row=r + 1, column=0, sticky="w")

            r += 2
            right.rowconfigure(r, weight=1)
            lf = ttk.Frame(right, style="Panel.TFrame")
            lf.grid(row=r, column=0, sticky="nsew", pady=(8, 0))
            lf.rowconfigure(0, weight=1)
            lf.columnconfigure(0, weight=1)
            self.logbox = tk.Text(lf, height=6, bg=FIELD, fg=MUTED, bd=0, wrap="word",
                                  font=("Consolas", 9), state="disabled", highlightthickness=0)
            lsb = ttk.Scrollbar(lf, orient="vertical", command=self.logbox.yview)
            self.logbox.configure(yscrollcommand=lsb.set)
            self.logbox.grid(row=0, column=0, sticky="nsew")
            lsb.grid(row=0, column=1, sticky="ns")
            self._update_account_ui()

        # ---------- Ely.by ----------
        def _update_account_ui(self):
            if self.mode_var.get() == "ely":
                if self.ely.get("accessToken"):
                    self.user_var.set(self.ely["username"])
                    self.ely_btn.configure(text="Выйти")
                else:
                    self.user_var.set("")
                    self.ely_btn.configure(text="Войти")
                self.user_entry.configure(state="disabled")
                self.ely_btn.state(["!disabled"])
            else:
                self.user_var.set(self.settings.get("username", "Player"))
                self.user_entry.configure(state="normal")
                self.ely_btn.configure(text="Войти")
                self.ely_btn.state(["disabled"])

        def _ely_btn_click(self):
            if self.ely.get("accessToken"):
                self.ely = {}
                self.settings["ely"] = {}
                save_settings(self.root_dir, self.settings)
                self._update_account_ui()
                self.log("Вышли из аккаунта Ely.by.")
            else:
                self._ely_login_dialog()

        def _ely_login_dialog(self):
            if self._ely_dlg:
                self._ely_dlg[0].lift()
                return
            dlg = tk.Toplevel(self)
            dlg.title("Вход через Ely.by")
            dlg.configure(bg=PANEL)
            dlg.transient(self)
            dlg.resizable(False, False)
            body = ttk.Frame(dlg, style="Panel.TFrame", padding=16)
            body.pack(fill="both", expand=True)
            login, pwd, code = tk.StringVar(), tk.StringVar(), tk.StringVar()
            ttk.Label(body, text="Ник или E-mail на Ely.by", style="Panel.TLabel").pack(anchor="w")
            e1 = ttk.Entry(body, textvariable=login, width=34)
            e1.pack(fill="x", pady=(2, 8))
            ttk.Label(body, text="Пароль", style="Panel.TLabel").pack(anchor="w")
            ttk.Entry(body, textvariable=pwd, show="•").pack(fill="x", pady=(2, 8))
            ttk.Label(body, text="Код 2FA (только если включена двухфакторка)",
                      style="Panel.TLabel").pack(anchor="w")
            e3 = ttk.Entry(body, textvariable=code)
            e3.pack(fill="x", pady=(2, 8))
            msg = ttk.Label(body, text="Пароль не сохраняется — хранится только токен входа.",
                            style="Muted.TLabel", wraplength=300, justify="left")
            msg.pack(anchor="w", pady=(0, 8))
            btn = ttk.Button(body, text="Войти")
            btn.pack(fill="x")

            def submit(_e=None):
                l, p, c = login.get().strip(), pwd.get(), code.get().strip()
                if not l or not p:
                    msg.configure(text="Введите логин и пароль.")
                    return
                if not self.ely.get("clientToken") and not self.settings.get("client_token"):
                    self.settings["client_token"] = uuid.uuid4().hex
                ct = self.settings["client_token"]
                btn.state(["disabled"])
                msg.configure(text="Входим…")

                def work():
                    try:
                        self.q.put(("ely_ok", ely_login(l, p, c, ct)))
                    except AuthError as e:
                        self.q.put(("ely_fail", str(e), e.needs_2fa))
                    except Exception as e:  # noqa: BLE001
                        self.q.put(("ely_fail", f"Ошибка: {e}", False))
                threading.Thread(target=work, daemon=True).start()

            btn.configure(command=submit)
            dlg.bind("<Return>", submit)
            dlg.protocol("WM_DELETE_WINDOW", self._ely_dlg_close)
            self._ely_dlg = (dlg, msg, btn, e3)
            e1.focus_set()
            dlg.grab_set()

        def _ely_dlg_close(self):
            if self._ely_dlg:
                self._ely_dlg[0].destroy()
                self._ely_dlg = None

        def _ely_result(self, ok, payload, needs_2fa=False):
            if ok:
                self.ely = payload
                self.settings["ely"] = payload
                save_settings(self.root_dir, self.settings)
                self._ely_dlg_close()
                self._update_account_ui()
                self.log(f"Вход на Ely.by выполнен: {payload['username']}")
            elif self._ely_dlg:
                _, msg, btn, e3 = self._ely_dlg
                msg.configure(text=payload)
                btn.state(["!disabled"])
                if needs_2fa:
                    e3.focus_set()

        # ---------- утилиты UI ----------
        def _ram_text(self):
            mb = self.ram_var.get()
            self.ram_lbl.configure(text=f"Память (RAM): {mb} МБ  (~{mb / 1024:.1f} ГБ)")

        def _browse(self, var):
            p = filedialog.askopenfilename(title="Выберите java / javaw")
            if p:
                var.set(p)

        def log(self, msg):
            self.logbox.configure(state="normal")
            self.logbox.insert("end", msg + "\n")
            n = int(self.logbox.index("end-1c").split(".")[0])
            if n > 2000:
                self.logbox.delete("1.0", f"{n - 2000}.0")
            self.logbox.see("end")
            self.logbox.configure(state="disabled")

        def set_status(self, text):
            self.status.configure(text=text)

        def set_busy(self, busy):
            self.busy = busy
            st = "disabled" if busy else "normal"
            self.play_btn.configure(state=st)
            self.dl_btn.configure(state=st)

        def _pump(self):
            try:
                while True:
                    item = self.q.get_nowait()
                    kind = item[0]
                    if kind == "log":
                        self.log(item[1])
                    elif kind == "progress":
                        _, d, t, label = item
                        self.pbar.configure(maximum=max(t, 1), value=d)
                        self.set_status(f"Загрузка: {d}/{t}  {label}")
                    elif kind == "status":
                        self.set_status(item[1])
                    elif kind == "manifest":
                        self._on_manifest(item[1])
                    elif kind == "error":
                        self.set_busy(False)
                        self.set_status("Ошибка")
                        messagebox.showerror(APP_NAME, item[1])
                    elif kind == "done":
                        self.set_busy(False)
                        self.refresh_list(keep=True)
                    elif kind == "ely_ok":
                        self._ely_result(True, item[1])
                    elif kind == "ely_fail":
                        self._ely_result(False, item[1], item[2])
                    elif kind == "launched":
                        self.set_status("Игра запущена")
                    elif kind == "exited":
                        self.set_status(f"Игра закрыта (код {item[1]})")
            except queue.Empty:
                pass
            self.after(80, self._pump)

        # ---------- список версий ----------
        def _load_manifest(self):
            try:
                m = self.core.fetch_manifest()
                self.q.put(("manifest", m))
            except Exception as e:  # noqa: BLE001
                self.q.put(("manifest", {"versions": [], "error": str(e)}))

        def _on_manifest(self, m):
            if m.get("error"):
                self.log(f"[!] Не удалось загрузить список версий: {m['error']}")
                self.set_status("Нет сети — показаны только локальные версии")
            else:
                self.set_status(f"Версий в каталоге: {len(m['versions'])}")
            self.versions = list(m.get("versions", []))
            known = {v["id"] for v in self.versions}
            for lv in self.core.local_versions():
                if lv["id"] not in known:
                    lv = dict(lv)
                    lv["type"] = "local"
                    self.versions.insert(0, lv)
            self.refresh_list()
            last = self.settings.get("last_version")
            if last and self.tree.exists(last):
                self.tree.selection_set(last)
                self.tree.see(last)

        def refresh_list(self, keep=False):
            sel = self.tree.selection()
            selected = sel[0] if sel else None
            self.tree.delete(*self.tree.get_children())
            q = self.search.get().strip().lower()
            shown = 0
            for v in self.versions:
                t = v.get("type", "release")
                if not self.f_vars.get("show_" + t, tk.BooleanVar(value=True)).get():
                    continue
                if q and q not in v["id"].lower():
                    continue
                date = (v.get("releaseTime") or "")[:10]
                inst = "✓" if self.core.is_installed(v["id"]) else ""
                self.tree.insert("", "end", iid=v["id"],
                                 values=(v["id"], TYPE_NAMES.get(t, t), date, inst), tags=(t,))
                shown += 1
            self.count_lbl.configure(text=f"Показано версий: {shown}")
            if selected and self.tree.exists(selected):
                self.tree.selection_set(selected)

        def _entry(self, vid):
            for v in self.versions:
                if v["id"] == vid:
                    return v
            return None

        def _on_select(self, _e=None):
            sel = self.tree.selection()
            if not sel:
                return
            v = self._entry(sel[0])
            if not v:
                return
            self.sel_lbl.configure(text=f"Minecraft {v['id']}")
            t = TYPE_NAMES.get(v.get("type"), v.get("type"))
            inst = "установлена" if self.core.is_installed(v["id"]) else "не установлена"
            self.sel_info.configure(text=f"{t} • {(v.get('releaseTime') or '')[:10]} • {inst}")

        # ---------- действия ----------
        def _collect_settings(self):
            if self.mode_var.get() == "offline":
                self.settings["username"] = self.user_var.get().strip()
            self.settings.update({
                "auth_mode": self.mode_var.get(),
                "ram": int(self.ram_var.get()),
                "java": self.java_var.get().strip(),
                "java8": self.java8_var.get().strip(),
                "jvm_args": self.jvm_var.get().strip(),
            })
            for k, v in self.f_vars.items():
                self.settings[k] = bool(v.get())
            sel = self.tree.selection()
            if sel:
                self.settings["last_version"] = sel[0]
            save_settings(self.root_dir, self.settings)

        def open_folder(self):
            path = str(self.core.mc)
            try:
                if OS_NAME == "windows":
                    os.startfile(path)  # type: ignore[attr-defined]
                elif OS_NAME == "osx":
                    subprocess.Popen(["open", path])
                else:
                    subprocess.Popen(["xdg-open", path])
            except Exception as e:  # noqa: BLE001
                messagebox.showerror(APP_NAME, str(e))

        def play(self, launch=True):
            if self.busy:
                return
            sel = self.tree.selection()
            if not sel:
                messagebox.showinfo(APP_NAME, "Сначала выберите версию в списке.")
                return
            name = self.user_var.get().strip()
            if launch and self.mode_var.get() == "ely":
                if not self.ely.get("accessToken"):
                    messagebox.showinfo(APP_NAME, "Нажмите «Войти» и авторизуйтесь на Ely.by "
                                                  "или переключитесь на офлайн-режим.")
                    return
            elif launch and not re.fullmatch(r"\w{1,16}", name):
                messagebox.showwarning(APP_NAME, "Ник: 1–16 символов — латиница, цифры и _")
                return
            self._collect_settings()
            entry = self._entry(sel[0])
            self.set_busy(True)
            threading.Thread(target=self._worker, args=(entry, launch), daemon=True).start()

        def _worker(self, entry, launch):
            try:
                self.q.put(("status", f"Установка {entry['id']}…"))
                data = self.core.install(entry)
                if not launch:
                    self.q.put(("status", "Готово"))
                    self.q.put(("done",))
                    return
                account = None
                if self.settings.get("auth_mode") == "ely":
                    self.core.log("Проверяю вход Ely.by…")
                    account = ely_ensure(self.settings["ely"])
                    self.ely = account
                    save_settings(self.root_dir, self.settings)
                    ensure_authlib(self.root_dir, self.core.log)
                required = self.core.required_java(data)
                java, info = pick_java(required, self.settings, self.core.log)
                if not java:
                    raise RuntimeError(info)
                self.core.log(f"Java: {java} (версия {info})")
                cmd, cwd, env = self.core.build_command(
                    entry["id"], self.settings["username"], self.settings["ram"],
                    java, self.settings["jvm_args"], account=account)
                self.core.log("Запускаю игру…")
                kwargs = {}
                if OS_NAME == "windows":
                    kwargs["creationflags"] = 0x08000000
                proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True,
                                        errors="replace", **kwargs)
                self.q.put(("launched",))
                self.q.put(("done",))
                for line in proc.stdout:  # type: ignore[union-attr]
                    self.q.put(("log", line.rstrip()))
                code = proc.wait()
                self.q.put(("exited", code))
            except Exception as e:  # noqa: BLE001
                self.q.put(("error", str(e)))

        def _close(self):
            try:
                self._collect_settings()
            except Exception:  # noqa: BLE001
                pass
            self.destroy()

    App().mainloop()


# --------------------------------------------------------------------------
#  CLI (удобно для проверки без GUI)
# --------------------------------------------------------------------------

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        core = Core(default_root())
        m = core.fetch_manifest()
        for v in m["versions"]:
            print(f"{v['id']:<24}{TYPE_NAMES.get(v['type'], v['type']):<10}{v['releaseTime'][:10]}")
        return
    try:
        run_gui()
    except ImportError:
        print("Не найден tkinter. Linux: sudo apt install python3-tk")
        sys.exit(1)


if __name__ == "__main__":
    main()
