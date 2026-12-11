#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MXL-MineXLauncer — воксельная песочница (оригинальная игра, всё в одном файле).

Запуск:   python MXL-MineXLauncer.py
При первом запуске сама доустановит pyglet и numpy (нужен интернет).

Аргументы:  --new   начать новый мир      --seed N   задать зерно мира
Управление смотрите в игре (Esc — пауза со списком клавиш).
"""

import sys
import os
import math
import time
import json
import random
import ctypes
import subprocess
import importlib
from pathlib import Path

APP_NAME = "MXL-MineXLauncer"
APP_VERSION = "2.0.0"

# --------------------------------------------------------------------------
#  Автоустановка зависимостей
# --------------------------------------------------------------------------

REQUIRED = [("numpy", "numpy"), ("pyglet", "pyglet==2.1.19")]


def ensure_packages():
    def missing():
        out = []
        for mod, spec in REQUIRED:
            try:
                importlib.import_module(mod)
            except ImportError:
                out.append(spec)
        return out

    need = missing()
    if not need:
        return
    print(f"[{APP_NAME}] Устанавливаю недостающие пакеты: {', '.join(need)} …")
    try:
        import pip  # noqa: F401
    except ImportError:
        subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"])
    for extra in ([], ["--break-system-packages"], ["--user"]):
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", *need, *extra]
        if subprocess.run(cmd).returncode == 0:
            break
    importlib.invalidate_caches()
    need = missing()
    if need:
        print(f"\nНе удалось установить: {', '.join(need)}.\n"
              f"Установите вручную:  {sys.executable} -m pip install {' '.join(need)}")
        sys.exit(1)


ensure_packages()

import numpy as np  # noqa: E402
import pyglet  # noqa: E402

pyglet.options["debug_gl"] = False

from pyglet.gl import *  # noqa: E402,F401,F403
from pyglet.window import key, mouse  # noqa: E402
from pyglet.graphics.shader import Shader, ShaderProgram  # noqa: E402

# --------------------------------------------------------------------------
#  Константы
# --------------------------------------------------------------------------

CH = 16                 # размер чанка по X и Z
HEIGHT = 80             # высота мира
SEA = 22                # уровень моря
STONE_Y = 46            # выше — голый камень
SNOW_Y = 56             # выше — снег
DAY_LEN = 600.0         # секунд на сутки
HW = 0.3                # половина ширины игрока
PH = 1.8                # рост игрока
EYE = 1.62              # высота глаз
REACH = 6.0

(AIR, GRASS, DIRT, STONE, SAND, LOG, LEAVES, PLANKS, COBBLE, GLASS, BRICK,
 WATER, SNOW, BEDROCK, GRAVEL) = range(15)
COLOR0 = 15            # 15..22 — цветные блоки
NBLOCKS = 23

NAMES = {
    GRASS: "Трава", DIRT: "Земля", STONE: "Камень", SAND: "Песок", LOG: "Бревно",
    LEAVES: "Листва", PLANKS: "Доски", COBBLE: "Булыжник", GLASS: "Стекло",
    BRICK: "Кирпич", WATER: "Вода", SNOW: "Снег", BEDROCK: "Бедрок", GRAVEL: "Гравий",
    15: "Красный", 16: "Оранжевый", 17: "Жёлтый", 18: "Зелёный",
    19: "Синий", 20: "Фиолетовый", 21: "Белый", 22: "Чёрный",
}
INVENTORY = [GRASS, DIRT, STONE, COBBLE, SAND, GRAVEL, LOG, PLANKS, LEAVES, GLASS,
             BRICK, SNOW] + list(range(COLOR0, COLOR0 + 8))
DEFAULT_HOTBAR = [GRASS, DIRT, STONE, COBBLE, PLANKS, LOG, GLASS, BRICK, SAND]

# плитки атласа (8 колонок x 4 строки, плитка 16x16)
T_GRASS_TOP, T_GRASS_SIDE, T_DIRT, T_STONE, T_SAND, T_LOG_SIDE, T_LOG_TOP, T_LEAVES = range(8)
T_PLANKS, T_COBBLE, T_GLASS, T_BRICK, T_WATER, T_SNOW, T_BEDROCK, T_SNOW_SIDE = range(8, 16)
T_GRAVEL = 16
T_COLOR0 = 17           # 17..24
T_MOON, T_SUN, T_WHITE = 29, 30, 31
ATLAS_COLS, ATLAS_ROWS, TILE = 8, 4, 16

FACE_TILE = {
    GRASS: (T_GRASS_TOP, T_DIRT, T_GRASS_SIDE), DIRT: (T_DIRT,) * 3, STONE: (T_STONE,) * 3,
    SAND: (T_SAND,) * 3, LOG: (T_LOG_TOP, T_LOG_TOP, T_LOG_SIDE), LEAVES: (T_LEAVES,) * 3,
    PLANKS: (T_PLANKS,) * 3, COBBLE: (T_COBBLE,) * 3, GLASS: (T_GLASS,) * 3,
    BRICK: (T_BRICK,) * 3, WATER: (T_WATER,) * 3, SNOW: (T_SNOW, T_DIRT, T_SNOW_SIDE),
    BEDROCK: (T_BEDROCK,) * 3, GRAVEL: (T_GRAVEL,) * 3,
}
for _i in range(8):
    FACE_TILE[COLOR0 + _i] = (T_COLOR0 + _i,) * 3

TILE_LUT = np.zeros((256, 3), np.int64)
for _b, _t in FACE_TILE.items():
    TILE_LUT[_b] = _t

OCC = np.zeros(256, bool)           # закрывает соседние грани
OCC[1:NBLOCKS] = True
OCC[[LEAVES, GLASS, WATER]] = False
CULLSAME = np.zeros(256, bool)      # не рисовать грани между одинаковыми
CULLSAME[[LEAVES, GLASS, WATER]] = True
SOLID = [False] * 256               # физически твёрдые
for _b in range(1, NBLOCKS):
    SOLID[_b] = True
SOLID[WATER] = False

AO_CURVE = np.array([0.50, 0.68, 0.84, 1.0], np.float32)
# (ось, знак, яркость, тип грани: 0 верх, 1 низ, 2 бок)
DIRS = [(0, 1, 0.82, 2), (0, -1, 0.82, 2), (1, 1, 1.0, 0),
        (1, -1, 0.50, 1), (2, 1, 0.68, 2), (2, -1, 0.68, 2)]
AXES = {0: (2, 1), 1: (0, 2), 2: (0, 1)}


def default_root() -> Path:
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", str(Path.home()))) / ".mxl-minexlauncher"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "mxl-minexlauncher"
    return Path.home() / ".mxl-minexlauncher"


# --------------------------------------------------------------------------
#  Шум и генерация мира
# --------------------------------------------------------------------------

def hash2(ix, iz, seed):
    h = (ix.astype(np.int64) * 374761393 + iz.astype(np.int64) * 668265263
         + int(seed) * 1442695041) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    h = h ^ (h >> 16)
    return (h & 0xFFFFFF) / float(0x1000000)


def vnoise(x, z, seed):
    x0 = np.floor(x)
    z0 = np.floor(z)
    fx = x - x0
    fz = z - z0
    x0 = x0.astype(np.int64)
    z0 = z0.astype(np.int64)
    u = fx * fx * (3 - 2 * fx)
    v = fz * fz * (3 - 2 * fz)
    a = hash2(x0, z0, seed)
    b = hash2(x0 + 1, z0, seed)
    c = hash2(x0, z0 + 1, seed)
    d = hash2(x0 + 1, z0 + 1, seed)
    return a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v


def fbm(x, z, seed, octaves):
    total = norm = 0.0
    amp = f = 1.0
    for o in range(octaves):
        total = total + amp * vnoise(x * f + o * 17.3, z * f + o * 91.7, seed + o * 131)
        norm += amp
        amp *= 0.5
        f *= 2.0
    return total / norm


def terrain_height(X, Z, seed):
    base = (fbm(X / 110.0, Z / 110.0, seed, 4) - 0.5) * 2.4
    hills = fbm(X / 32.0, Z / 32.0, seed + 101, 3) - 0.5
    ridge = fbm(X / 260.0, Z / 260.0, seed + 202, 2)
    m = np.clip((ridge - 0.52) * 4.0, 0.0, 1.0)
    h = 27 + base * 22 + hills * 9 + m * m * 26
    return np.clip(np.floor(h), 3, HEIGHT - 14).astype(np.int64)


def gen_chunk(cx, cz, seed, edits):
    x0, z0 = cx * CH, cz * CH
    xs = np.arange(x0 - 2, x0 + CH + 2)
    zs = np.arange(z0 - 2, z0 + CH + 2)
    X, Z = np.meshgrid(xs, zs, indexing="ij")
    Hm = terrain_height(X.astype(np.float64), Z.astype(np.float64), seed)
    h = Hm[2:CH + 2, 2:CH + 2]
    y = np.arange(HEIGHT)[None, :, None]
    hh = h[:, None, :]

    top_id = np.where(h <= SEA + 1, SAND, np.where(h >= SNOW_Y, SNOW, np.where(h >= STONE_Y, STONE, GRASS)))
    sub_id = np.where(h <= SEA + 1, SAND, np.where(h >= STONE_Y, STONE, DIRT))

    blocks = np.where(y <= hh, STONE, 0)
    blocks = np.where((y > hh - 4) & (y < hh), sub_id[:, None, :], blocks)
    blocks = np.where(y == hh, top_id[:, None, :], blocks)
    blocks = np.where((y > hh) & (y <= SEA), WATER, blocks)
    blocks = blocks.astype(np.uint8)
    blocks[:, 0, :] = BEDROCK

    # деревья (с запасом 2 клетки, чтобы кроны не обрывались на границе чанка)
    r = hash2(X, Z, seed + 7)
    cand = np.argwhere((r < 0.011) & (Hm > SEA + 2) & (Hm < STONE_Y - 3))
    for i, j in cand:
        tx, tz, th = x0 - 2 + int(i), z0 - 2 + int(j), int(Hm[i, j])
        rr = float(r[i, j]) / 0.011
        trunk = 4 + int(rr * 3)
        top = th + trunk
        for ly in range(top - 2, top + 2):
            rad = 2 if ly < top else 1
            for dx in range(-rad, rad + 1):
                for dz in range(-rad, rad + 1):
                    if rad == 2 and abs(dx) == 2 and abs(dz) == 2 and (dx + dz + ly) % 2:
                        continue
                    lx, lz = tx + dx - x0, tz + dz - z0
                    if 0 <= lx < CH and 0 <= lz < CH and 0 <= ly < HEIGHT and blocks[lx, ly, lz] == AIR:
                        blocks[lx, ly, lz] = LEAVES
        for ty in range(th + 1, top + 1):
            lx, lz = tx - x0, tz - z0
            if 0 <= lx < CH and 0 <= lz < CH and ty < HEIGHT:
                blocks[lx, ty, lz] = LOG

    for (lx, ly, lz), b in edits.get((cx, cz), {}).items():
        blocks[lx, ly, lz] = b
    return blocks


def find_spawn(seed):
    for r in range(0, 400, 6):
        for k in range(max(1, r // 3)):
            a = k * 2 * math.pi / max(1, r // 3)
            x, z = int(r * math.cos(a)), int(r * math.sin(a))
            h = int(terrain_height(np.array([float(x)]), np.array([float(z)]), seed)[0])
            if SEA + 2 <= h <= 38:
                return x + 0.5, h + 1.0, z + 0.5
    return 0.5, 40.0, 0.5


# --------------------------------------------------------------------------
#  Текстуры (процедурные)
# --------------------------------------------------------------------------

def make_atlas():
    rng = np.random.default_rng(7)
    A = np.zeros((ATLAS_ROWS * TILE, ATLAS_COLS * TILE, 4), np.uint8)

    def put(t, img):
        tx, ty = t % ATLAS_COLS, t // ATLAS_COLS
        A[ty * TILE:(ty + 1) * TILE, tx * TILE:(tx + 1) * TILE] = img

    def speckle(base, var, alpha=255):
        n = rng.integers(-var, var + 1, (TILE, TILE, 1))
        rgb = np.clip(np.array(base, np.int64)[None, None, :] + n, 0, 255)
        return np.concatenate([rgb, np.full((TILE, TILE, 1), alpha)], 2).astype(np.uint8)

    def darken(img, p, k):
        m = rng.random((TILE, TILE)) < p
        out = img.copy()
        out[m, :3] = (out[m, :3] * k).astype(np.uint8)
        return out

    grass = darken(speckle((92, 163, 62), 14), 0.08, 0.8)
    dirt = darken(speckle((134, 96, 67), 10), 0.1, 0.8)
    stone = darken(speckle((127, 127, 127), 13), 0.1, 0.78)
    put(T_GRASS_TOP, grass)
    put(T_DIRT, dirt)
    put(T_STONE, stone)

    gs = dirt.copy()
    for x in range(TILE):
        d = 3 + int(rng.integers(0, 2))
        gs[:d, x] = grass[:d, x]
    put(T_GRASS_SIDE, gs)

    put(T_SAND, darken(speckle((219, 207, 160), 7), 0.06, 0.92))

    ls = speckle((104, 82, 52), 5)
    ls[:, :, :3] = np.clip(ls[:, :, :3].astype(np.int64) + rng.integers(-14, 15, (1, TILE, 1)), 0, 255)
    put(T_LOG_SIDE, ls.astype(np.uint8))
    yy, xx = np.mgrid[0:TILE, 0:TILE]
    d = np.sqrt((yy - 7.5) ** 2 + (xx - 7.5) ** 2)
    lt = np.zeros((TILE, TILE, 4), np.uint8)
    lt[..., 3] = 255
    for (lo, hi, col) in ((0, 2, (176, 142, 90)), (2, 4, (146, 112, 66)), (4, 6, (176, 142, 90)),
                          (6, 7.2, (146, 112, 66)), (7.2, 99, (104, 82, 52))):
        lt[(d >= lo) & (d < hi), :3] = col
    put(T_LOG_TOP, lt)

    lv = speckle((56, 122, 46), 22)
    lv[rng.random((TILE, TILE)) < 0.15, 3] = 0
    put(T_LEAVES, lv)

    pl = speckle((172, 137, 84), 6)
    for r in (3, 7, 11, 15):
        pl[r, :, :3] = (pl[r, :, :3] * 0.72).astype(np.uint8)
    for k, c in enumerate((4, 11, 6, 13)):
        pl[k * 4:k * 4 + 3, c, :3] = (pl[k * 4:k * 4 + 3, c, :3] * 0.8).astype(np.uint8)
    put(T_PLANKS, pl)

    cb = np.zeros((TILE, TILE, 4), np.uint8)
    cb[..., 3] = 255
    for by in range(4):
        for bx in range(4):
            g = int(rng.integers(92, 152))
            cb[by * 4:by * 4 + 4, bx * 4:bx * 4 + 4, :3] = g
    cb[..., :3] = np.clip(cb[..., :3].astype(np.int64) + rng.integers(-7, 8, (TILE, TILE, 1)), 0, 255)
    cb[::4, :, :3] = 66
    cb[:, ::4, :3] = 66
    put(T_COBBLE, cb)

    gl_ = np.zeros((TILE, TILE, 4), np.uint8)
    gl_[0, :] = gl_[-1, :] = gl_[:, 0:1] = gl_[:, -1:] = (208, 234, 244, 255)
    for k in range(3, 7):
        gl_[k, k] = (255, 255, 255, 255)
    for k in range(9, 12):
        gl_[k, k - 4] = (255, 255, 255, 255)
    put(T_GLASS, gl_)

    br = np.zeros((TILE, TILE, 4), np.uint8)
    br[..., :3] = (186, 180, 170)
    br[..., 3] = 255
    for r in range(TILE):
        if r % 4 == 3:
            continue
        off = 0 if (r // 4) % 2 == 0 else 4
        for c in range(TILE):
            if (c + off) % 8 != 7:
                br[r, c, :3] = (np.array((160, 72, 56)) + rng.integers(-8, 9)).clip(0, 255)
    put(T_BRICK, br)

    put(T_WATER, speckle((44, 96, 205), 10, alpha=165))
    put(T_SNOW, speckle((246, 249, 252), 4))
    sn = dirt.copy()
    for x in range(TILE):
        d = 4 + int(rng.integers(0, 2))
        sn[:d, x] = (246, 249, 252, 255)
    put(T_SNOW_SIDE, sn)
    put(T_BEDROCK, darken(speckle((60, 60, 60), 28), 0.2, 0.55))
    put(T_GRAVEL, darken(speckle((132, 127, 122), 34), 0.15, 0.7))

    palette = [(176, 46, 38), (240, 118, 19), (248, 197, 39), (94, 124, 22),
               (60, 68, 170), (137, 50, 184), (235, 236, 236), (29, 29, 33)]
    for i, c in enumerate(palette):
        put(T_COLOR0 + i, speckle(c, 6))

    moon = speckle((226, 228, 236), 5)
    for (cy, cx, rad) in ((5, 5, 2), (10, 9, 3), (4, 11, 1)):
        moon[(yy - cy) ** 2 + (xx - cx) ** 2 <= rad * rad, :3] = (196, 198, 210)
    put(T_MOON, moon)
    sun = speckle((255, 238, 140), 8)
    sun[0, :, :3] = sun[-1, :, :3] = sun[:, 0, :3] = sun[:, -1, :3] = (255, 205, 70)
    put(T_SUN, sun)
    put(T_WHITE, np.full((TILE, TILE, 4), 255, np.uint8))
    return A


def tile_rect(t, inset=True):
    tx, ty = t % ATLAS_COLS, t // ATLAS_COLS
    eu = 0.3 / (ATLAS_COLS * TILE) if inset else 0.0
    ev = 0.3 / (ATLAS_ROWS * TILE) if inset else 0.0
    u0, u1 = tx / ATLAS_COLS + eu, (tx + 1) / ATLAS_COLS - eu
    v1, v0 = 1.0 - ty / ATLAS_ROWS - ev, 1.0 - (ty + 1) / ATLAS_ROWS + ev
    return u0, v0, u1, v1


# --------------------------------------------------------------------------
#  Построение меша чанка (векторизовано, с ambient occlusion)
# --------------------------------------------------------------------------

TILE_U0 = np.zeros(32, np.float32)
TILE_V0 = np.zeros(32, np.float32)
TILE_U1 = np.zeros(32, np.float32)
TILE_V1 = np.zeros(32, np.float32)
for _t in range(32):
    TILE_U0[_t], TILE_V0[_t], TILE_U1[_t], TILE_V1[_t] = tile_rect(_t)


def build_mesh(pad):
    """pad: (18, HEIGHT+2, 18) uint8. Возвращает ((v, i) непрозрачные, (v, i) вода)."""
    H = HEIGHT
    core = pad[1:CH + 1, 1:H + 1, 1:CH + 1]
    occ = OCC[pad]
    out = {False: ([], [], 0), True: ([], [], 0)}   # is_water -> (verts, idx, count)
    for axis, sign, face_shade, ft in DIRS:
        off = [0, 0, 0]
        off[axis] = sign
        nb = pad[1 + off[0]:CH + 1 + off[0], 1 + off[1]:H + 1 + off[1], 1 + off[2]:CH + 1 + off[2]]
        draw = (core != 0) & ~OCC[nb] & ~((nb == core) & CULLSAME[core])
        xs, ys, zs = np.nonzero(draw)
        n = xs.size
        if n == 0:
            continue
        ids = core[xs, ys, zs]
        a1, a2 = AXES[axis]
        e1 = np.zeros(3)
        e2 = np.zeros(3)
        nv = np.zeros(3)
        e1[a1] = 1
        e2[a2] = 1
        nv[axis] = sign
        if np.dot(np.cross(e1, e2), nv) > 0:
            corners = [(0, 0), (1, 0), (1, 1), (0, 1)]
        else:
            corners = [(0, 0), (0, 1), (1, 1), (1, 0)]
        base = np.stack([xs, ys, zs], 1)
        pc = base + 1
        tiles = TILE_LUT[ids, ft]
        is_w = ids == WATER
        above_water = pad[xs + 1, ys + 2, zs + 1] == WATER
        topy = np.where(above_water, 1.0, 0.88).astype(np.float32)
        verts = np.empty((n, 4, 6), np.float32)
        aos = np.empty((n, 4), np.int64)
        for k, (u, v) in enumerate(corners):
            pos = base.astype(np.float32)
            oc = [0, 0, 0]
            oc[axis] = 1 if sign > 0 else 0
            oc[a1] = u
            oc[a2] = v
            pos = pos + np.array(oc, np.float32)
            if oc[1] == 1:
                pos[:, 1] = np.where(is_w, base[:, 1] + topy, pos[:, 1])
            d1 = 1 if u else -1
            d2 = 1 if v else -1
            p1 = pc.copy(); p1[:, axis] += sign; p1[:, a1] += d1
            p2 = pc.copy(); p2[:, axis] += sign; p2[:, a2] += d2
            p3 = pc.copy(); p3[:, axis] += sign; p3[:, a1] += d1; p3[:, a2] += d2
            s1 = occ[p1[:, 0], p1[:, 1], p1[:, 2]].astype(np.int64)
            s2 = occ[p2[:, 0], p2[:, 1], p2[:, 2]].astype(np.int64)
            c3 = occ[p3[:, 0], p3[:, 1], p3[:, 2]].astype(np.int64)
            ao = np.where((s1 == 1) & (s2 == 1), 0, 3 - (s1 + s2 + c3))
            aos[:, k] = ao
            verts[:, k, 0:3] = pos
            verts[:, k, 3] = TILE_U0[tiles] + u * (TILE_U1[tiles] - TILE_U0[tiles])
            verts[:, k, 4] = TILE_V0[tiles] + v * (TILE_V1[tiles] - TILE_V0[tiles])
            verts[:, k, 5] = face_shade * AO_CURVE[ao]
        flip = (aos[:, 0] + aos[:, 2]) < (aos[:, 1] + aos[:, 3])
        for water in (False, True):
            sel = is_w if water else ~is_w
            m = int(sel.sum())
            if m == 0:
                continue
            vl, il, cnt = out[water]
            vv = verts[sel].reshape(-1, 6)
            tri = np.where(flip[sel][:, None], np.array([1, 2, 3, 1, 3, 0]), np.array([0, 1, 2, 0, 2, 3]))
            ii = (tri + 4 * np.arange(m)[:, None] + cnt).reshape(-1)
            vl.append(vv)
            il.append(ii.astype(np.uint32))
            out[water] = (vl, il, cnt + 4 * m)

    def pack(water):
        vl, il, _ = out[water]
        if not vl:
            return None
        return np.ascontiguousarray(np.concatenate(vl), np.float32), np.concatenate(il).astype(np.uint32)

    return pack(False), pack(True)


class Mesh:
    __slots__ = ("vao", "vbo", "ebo", "n")

    def __init__(self, verts, idx):
        self.n = int(idx.size)
        vao, vbo, ebo = GLuint(), GLuint(), GLuint()
        glGenVertexArrays(1, ctypes.byref(vao))
        glBindVertexArray(vao.value)
        glGenBuffers(1, ctypes.byref(vbo))
        glBindBuffer(GL_ARRAY_BUFFER, vbo.value)
        glBufferData(GL_ARRAY_BUFFER, verts.nbytes, verts.ctypes.data, GL_STATIC_DRAW)
        stride = 24
        glEnableVertexAttribArray(0)
        glVertexAttribPointer(0, 3, GL_FLOAT, GL_FALSE, stride, ctypes.c_void_p(0))
        glEnableVertexAttribArray(1)
        glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, stride, ctypes.c_void_p(12))
        glEnableVertexAttribArray(2)
        glVertexAttribPointer(2, 1, GL_FLOAT, GL_FALSE, stride, ctypes.c_void_p(20))
        glGenBuffers(1, ctypes.byref(ebo))
        glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, ebo.value)
        glBufferData(GL_ELEMENT_ARRAY_BUFFER, idx.nbytes, idx.ctypes.data, GL_STATIC_DRAW)
        self.vao, self.vbo, self.ebo = vao.value, vbo.value, ebo.value

    def draw(self):
        glBindVertexArray(self.vao)
        glDrawElements(GL_TRIANGLES, self.n, GL_UNSIGNED_INT, ctypes.c_void_p(0))

    def delete(self):
        glDeleteBuffers(1, ctypes.byref(GLuint(self.vbo)))
        glDeleteBuffers(1, ctypes.byref(GLuint(self.ebo)))
        glDeleteVertexArrays(1, ctypes.byref(GLuint(self.vao)))


# --------------------------------------------------------------------------
#  Мир
# --------------------------------------------------------------------------

class World:
    def __init__(self, seed, edits=None):
        self.seed = seed
        self.edits = edits if edits is not None else {}
        self.chunks = {}

    def get(self, x, y, z):
        if y < 0:
            return BEDROCK
        if y >= HEIGHT:
            return AIR
        c = self.chunks.get((x >> 4, z >> 4))
        if c is None:
            return AIR
        return int(c[x & 15, y, z & 15])

    def solid(self, x, y, z):
        if y < 0:
            return True
        if y >= HEIGHT:
            return False
        c = self.chunks.get((x >> 4, z >> 4))
        if c is None:
            return True          # не загруженное считаем стеной — не провалимся
        return SOLID[c[x & 15, y, z & 15]]

    def ensure(self, cx, cz):
        if (cx, cz) not in self.chunks:
            self.chunks[(cx, cz)] = gen_chunk(cx, cz, self.seed, self.edits)

    def neighbors_ready(self, cx, cz):
        ch = self.chunks
        return all((cx + dx, cz + dz) in ch for dx in (-1, 0, 1) for dz in (-1, 0, 1))

    def padded(self, cx, cz):
        pad = np.zeros((CH + 2, HEIGHT + 2, CH + 2), np.uint8)
        pad[:, 0, :] = BEDROCK
        src = {-1: slice(CH - 1, CH), 0: slice(0, CH), 1: slice(0, 1)}
        dst = {-1: slice(0, 1), 0: slice(1, CH + 1), 1: slice(CH + 1, CH + 2)}
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                c = self.chunks.get((cx + dx, cz + dz))
                if c is not None:
                    pad[dst[dx], 1:HEIGHT + 1, dst[dz]] = c[src[dx], :, src[dz]]
        return pad

    def set_block(self, x, y, z, b):
        key = (x >> 4, z >> 4)
        c = self.chunks.get(key)
        if c is None or not (0 <= y < HEIGHT):
            return None
        lx, lz = x & 15, z & 15
        c[lx, y, lz] = b
        self.edits.setdefault(key, {})[(lx, y, lz)] = b
        touched = {key}
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                if (dx and (lx == 0 if dx < 0 else lx == 15)) or (dz and (lz == 0 if dz < 0 else lz == 15)):
                    if (dx == 0 or (lx == 0 if dx < 0 else lx == 15)) and (dz == 0 or (lz == 0 if dz < 0 else lz == 15)):
                        touched.add((key[0] + dx, key[1] + dz))
        return touched


# --------------------------------------------------------------------------
#  Матрицы
# --------------------------------------------------------------------------

def perspective(fovy, aspect, near, far):
    f = 1.0 / math.tan(fovy / 2)
    m = np.zeros((4, 4), np.float32)
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (far + near) / (near - far)
    m[2, 3] = 2 * far * near / (near - far)
    m[3, 2] = -1
    return m


def look_at(eye, center, up=(0.0, 1.0, 0.0)):
    eye = np.asarray(eye, np.float64)
    f = np.asarray(center, np.float64) - eye
    f /= np.linalg.norm(f)
    s = np.cross(f, up)
    s /= np.linalg.norm(s)
    u = np.cross(s, f)
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m.astype(np.float32)


# --------------------------------------------------------------------------
#  Шейдеры
# --------------------------------------------------------------------------

VS_WORLD = """#version 330 core
layout(location=0) in vec3 pos;
layout(location=1) in vec2 uv_in;
layout(location=2) in float shade_in;
uniform mat4 mvp;
uniform vec3 offset;
uniform vec3 cam;
out vec2 uv;
out float shade;
out float dist;
void main(){
    vec3 p = pos + offset;
    gl_Position = mvp * vec4(p, 1.0);
    uv = uv_in;
    shade = shade_in;
    dist = length(p - cam);
}
"""

FS_WORLD = """#version 330 core
in vec2 uv;
in float shade;
in float dist;
uniform sampler2D tex;
uniform vec3 fog_color;
uniform float fog_start;
uniform float fog_end;
uniform vec3 light;
uniform float cut;
out vec4 frag;
void main(){
    vec4 c = texture(tex, uv);
    if (c.a < cut) discard;
    vec3 rgb = c.rgb * shade * light;
    float f = clamp((dist - fog_start) / (fog_end - fog_start), 0.0, 1.0);
    rgb = mix(rgb, fog_color, f);
    frag = vec4(rgb, c.a);
}
"""

VS_HUD = """#version 330 core
layout(location=0) in vec2 pos;
layout(location=1) in vec2 uv_in;
layout(location=2) in vec4 col_in;
uniform vec2 screen;
out vec2 uv;
out vec4 col;
void main(){
    gl_Position = vec4(pos / screen * 2.0 - 1.0, 0.0, 1.0);
    uv = uv_in;
    col = col_in;
}
"""

FS_HUD = """#version 330 core
in vec2 uv;
in vec4 col;
uniform sampler2D tex;
out vec4 frag;
void main(){
    frag = texture(tex, uv) * col;
}
"""


def uloc(prog, name):
    return glGetUniformLocation(prog.id, ctypes.create_string_buffer(name.encode()))


# --------------------------------------------------------------------------
#  Игра
# --------------------------------------------------------------------------

def lerp3(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))


class Text:
    """Подпись с тенью."""

    def __init__(self, size, anchor_x="left", anchor_y="baseline", multiline=False, width=None, bold=False):
        kw = dict(font_size=size, anchor_x=anchor_x, anchor_y=anchor_y,
                  weight="bold" if bold else "normal")
        if multiline:
            kw.update(multiline=True, width=width or 600)
        self.shadow = pyglet.text.Label("", color=(0, 0, 0, 200), **kw)
        self.main = pyglet.text.Label("", color=(255, 255, 255, 255), **kw)

    def set(self, text, x, y, color=None):
        if self.main.text != text:
            self.main.text = text
            self.shadow.text = text
        self.main.x, self.main.y = x, y
        self.shadow.x, self.shadow.y = x + 1, y - 1
        if color:
            self.main.color = color

    def draw(self):
        self.shadow.draw()
        self.main.draw()


class Game(pyglet.window.Window):
    def __init__(self, seed=None, new_world=False, headless_test=False):
        config = None
        for samples in (4, 0):
            try:
                kw = dict(double_buffer=True, depth_size=24, major_version=3, minor_version=3)
                if samples:
                    kw.update(sample_buffers=1, samples=samples)
                config = pyglet.gl.Config(**kw)
                super().__init__(1280, 720, APP_NAME, resizable=True, config=config, vsync=True)
                break
            except Exception as e:  # noqa: BLE001
                config = None
                err = e
        if config is None:
            raise err
        self.set_minimum_size(640, 400)

        self.root = default_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self.save_path = self.root / "mxl_world.json"
        self.keys = key.KeyStateHandler()
        self.push_handlers(self.keys)

        # --- состояние игрока ---
        self.pos = np.array([0.5, 40.0, 0.5], np.float64)
        self.vel = np.zeros(3, np.float64)
        self.yaw = 0.0
        self.pitch = 0.0
        self.on_ground = False
        self.fly = False
        self.in_water = False
        self.head_water = False
        self.hotbar = list(DEFAULT_HOTBAR)
        self.sel = 0
        self.time_of_day = 0.30
        self.rd = 7
        self.held = set()
        self.last_action = 0.0
        self.last_space = 0.0
        self.mode = "play"
        self.exclusive = False
        self.show_debug = False
        self.toast_text, self.toast_until = "", 0.0
        self.name_until = 0.0
        self.pause_confirm = False
        self.autosave_at = time.time() + 60
        self.hint_until = time.time() + 14
        self.target = None
        self.fps = 0.0

        self.load_or_create(seed, new_world)
        self.init_gl()
        self.init_ui()
        self.meshes = {}
        self.offsets = sorted(((dx, dz, math.hypot(dx, dz)) for dx in range(-16, 17) for dz in range(-16, 17)),
                              key=lambda t: t[2])
        self.next_unload = 0.0

        # стартовая генерация вокруг игрока (синхронно, чтобы не провалиться)
        pcx, pcz = int(math.floor(self.pos[0])) >> 4, int(math.floor(self.pos[2])) >> 4
        for dx, dz, d in self.offsets:
            if d <= 3.2:
                self.world.ensure(pcx + dx, pcz + dz)
        for dx, dz, d in self.offsets:
            if d <= 2.2:
                self.mesh_chunk((pcx + dx, pcz + dz))
        if not self.loaded_player:
            self.unstick()

        pyglet.clock.schedule(self.update)
        if not headless_test:
            self.capture(True)

    # ---------- сохранение ----------
    def load_or_create(self, seed, new_world):
        data = None
        if self.save_path.exists() and not new_world and seed is None:
            try:
                data = json.loads(self.save_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                data = None
        self.loaded_player = False
        if data:
            self.seed = int(data["seed"])
            edits = {}
            for k, lst in data.get("edits", {}).items():
                cx, cz = map(int, k.split(","))
                edits[(cx, cz)] = {(a, b, c): d for a, b, c, d in lst}
            self.world = World(self.seed, edits)
            p = data.get("player", {})
            self.pos = np.array(p.get("pos", [0.5, 40, 0.5]), np.float64)
            self.yaw, self.pitch = p.get("yaw", 0.0), p.get("pitch", 0.0)
            self.fly = bool(p.get("fly", False))
            self.hotbar = [b if 0 < b < NBLOCKS and b != WATER else GRASS for b in data.get("hotbar", DEFAULT_HOTBAR)][:9]
            while len(self.hotbar) < 9:
                self.hotbar.append(GRASS)
            self.sel = int(data.get("sel", 0)) % 9
            self.time_of_day = float(data.get("time", 0.3))
            self.loaded_player = True
        else:
            self.seed = int(seed) if seed is not None else random.randint(1, 999_999)
            self.seed %= 1_000_003
            self.world = World(self.seed)
            x, y, z = find_spawn(self.seed)
            self.pos = np.array([x, y, z], np.float64)

    def save(self):
        try:
            edits = {f"{k[0]},{k[1]}": [[a, b, c, d] for (a, b, c), d in v.items()]
                     for k, v in self.world.edits.items() if v}
            data = {
                "seed": self.seed, "edits": edits, "hotbar": self.hotbar, "sel": self.sel,
                "time": self.time_of_day,
                "player": {"pos": [float(v) for v in self.pos], "yaw": self.yaw,
                           "pitch": self.pitch, "fly": self.fly},
            }
            tmp = self.save_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.save_path)
            return True
        except Exception as e:  # noqa: BLE001
            print("Не удалось сохранить мир:", e)
            return False

    def new_world(self):
        self.save_path.unlink(missing_ok=True)
        for m in self.meshes.values():
            for x in m:
                if x:
                    x.delete()
        self.meshes.clear()
        seed = random.randint(1, 999_999)
        self.seed = seed
        self.world = World(seed)
        x, y, z = find_spawn(seed)
        self.pos = np.array([x, y, z], np.float64)
        self.vel[:] = 0
        pcx, pcz = int(x) >> 4, int(z) >> 4
        for dx, dz, d in self.offsets:
            if d <= 3.2:
                self.world.ensure(pcx + dx, pcz + dz)
        self.unstick()
        self.time_of_day = 0.3
        self.mode = "play"
        self.capture(True)
        self.toast(f"Новый мир (зерно {seed})")

    # ---------- GL ----------
    def init_gl(self):
        self.prog = ShaderProgram(Shader(VS_WORLD, "vertex"), Shader(FS_WORLD, "fragment"))
        self.hud_prog = ShaderProgram(Shader(VS_HUD, "vertex"), Shader(FS_HUD, "fragment"))
        self.loc = {n: uloc(self.prog, n) for n in
                    ("mvp", "offset", "cam", "tex", "fog_color", "fog_start", "fog_end", "light", "cut")}
        self.hloc = {n: uloc(self.hud_prog, n) for n in ("screen", "tex")}

        atlas = np.flipud(make_atlas()).copy()
        tex = GLuint()
        glGenTextures(1, ctypes.byref(tex))
        glBindTexture(GL_TEXTURE_2D, tex.value)
        glPixelStorei(GL_UNPACK_ALIGNMENT, 1)
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, atlas.shape[1], atlas.shape[0], 0,
                     GL_RGBA, GL_UNSIGNED_BYTE, atlas.ctypes.data)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_NEAREST)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_NEAREST)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE)
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE)
        self.atlas_tex = tex.value

        # динамический VBO для HUD
        vao, vbo = GLuint(), GLuint()
        glGenVertexArrays(1, ctypes.byref(vao))
        glBindVertexArray(vao.value)
        glGenBuffers(1, ctypes.byref(vbo))
        glBindBuffer(GL_ARRAY_BUFFER, vbo.value)
        glEnableVertexAttribArray(0)
        glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 32, ctypes.c_void_p(0))
        glEnableVertexAttribArray(1)
        glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, 32, ctypes.c_void_p(8))
        glEnableVertexAttribArray(2)
        glVertexAttribPointer(2, 4, GL_FLOAT, GL_FALSE, 32, ctypes.c_void_p(16))
        self.hud_vao, self.hud_vbo = vao.value, vbo.value

        # динамический меш для неба (солнце/луна) и рамка выделения
        self.sky_mesh_vao, self.sky_vbo, self.sky_ebo = self._dyn_mesh(8, 12)
        self.box_vao, self.box_vbo = self._box_mesh()
        self.white_uv = tile_rect(T_WHITE, inset=False)
        self.white_uv = ((self.white_uv[0] + self.white_uv[2]) / 2, (self.white_uv[1] + self.white_uv[3]) / 2)

    def _dyn_mesh(self, nverts, nidx):
        vao, vbo, ebo = GLuint(), GLuint(), GLuint()
        glGenVertexArrays(1, ctypes.byref(vao))
        glBindVertexArray(vao.value)
        glGenBuffers(1, ctypes.byref(vbo))
        glBindBuffer(GL_ARRAY_BUFFER, vbo.value)
        glBufferData(GL_ARRAY_BUFFER, nverts * 24, None, GL_DYNAMIC_DRAW)
        for i, (sz, off) in enumerate(((3, 0), (2, 12), (1, 20))):
            glEnableVertexAttribArray(i)
            glVertexAttribPointer(i, sz, GL_FLOAT, GL_FALSE, 24, ctypes.c_void_p(off))
        glGenBuffers(1, ctypes.byref(ebo))
        glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, ebo.value)
        idx = np.array([0, 1, 2, 0, 2, 3, 4, 5, 6, 4, 6, 7], np.uint32)
        glBufferData(GL_ELEMENT_ARRAY_BUFFER, idx.nbytes, idx.ctypes.data, GL_STATIC_DRAW)
        return vao.value, vbo.value, ebo.value

    def _box_mesh(self):
        e = 0.003
        c = [(-e, -e, -e), (1 + e, -e, -e), (1 + e, -e, 1 + e), (-e, -e, 1 + e),
             (-e, 1 + e, -e), (1 + e, 1 + e, -e), (1 + e, 1 + e, 1 + e), (-e, 1 + e, 1 + e)]
        edges = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
                 (0, 4), (1, 5), (2, 6), (3, 7)]
        u, v = tile_rect(T_WHITE, inset=False)[0] + 0.01, tile_rect(T_WHITE, inset=False)[1] + 0.01
        data = []
        for a, b in edges:
            for p in (c[a], c[b]):
                data += [*p, u, v, 0.0]
        arr = np.array(data, np.float32)
        vao, vbo = GLuint(), GLuint()
        glGenVertexArrays(1, ctypes.byref(vao))
        glBindVertexArray(vao.value)
        glGenBuffers(1, ctypes.byref(vbo))
        glBindBuffer(GL_ARRAY_BUFFER, vbo.value)
        glBufferData(GL_ARRAY_BUFFER, arr.nbytes, arr.ctypes.data, GL_STATIC_DRAW)
        for i, (sz, off) in enumerate(((3, 0), (2, 12), (1, 20))):
            glEnableVertexAttribArray(i)
            glVertexAttribPointer(i, sz, GL_FLOAT, GL_FALSE, 24, ctypes.c_void_p(off))
        return vao.value, vbo.value

    # ---------- интерфейс ----------
    def init_ui(self):
        self.t_debug = Text(11, multiline=True, width=700)
        self.t_toast = Text(14, anchor_x="center")
        self.t_name = Text(14, anchor_x="center")
        self.t_hint = Text(11, anchor_x="center", multiline=True, width=900)
        self.t_title = Text(30, anchor_x="center", anchor_y="center", bold=True)
        self.t_menu = Text(11, anchor_x="center", multiline=True, width=620)
        self.t_btn = [Text(14, anchor_x="center", anchor_y="center") for _ in range(3)]
        self.t_inv = Text(16, anchor_x="center")
        self.t_invname = Text(12, anchor_x="center")
        self.buttons = []

    HINT = ("WASD — ходьба   Пробел — прыжок   Ctrl — бег   Shift — красться\n"
            "ЛКМ — сломать   ПКМ — поставить   СКМ — взять блок   1–9 / колесо — слот\n"
            "E — инвентарь   F (или двойной пробел) — полёт   Esc — пауза")

    def toast(self, text, secs=2.5):
        self.toast_text, self.toast_until = text, time.time() + secs

    def capture(self, on):
        self.exclusive = on
        self.set_exclusive_mouse(on)

    def hotbar_geometry(self):
        size, gap = 46, 4
        total = 9 * size + 8 * gap
        x0 = (self.width - total) // 2
        return x0, 12, size, gap

    # ---------- HUD ----------
    def hud_quad(self, out, pts, uvs, col):
        (p0, p1, p2, p3), (q0, q1, q2, q3) = pts, uvs
        for p, q in ((p0, q0), (p1, q1), (p2, q2), (p0, q0), (p2, q2), (p3, q3)):
            out.extend((p[0], p[1], q[0], q[1], col[0], col[1], col[2], col[3]))

    def hud_rect(self, out, x, y, w, h, col):
        u, v = self.white_uv
        self.hud_quad(out, ((x, y), (x + w, y), (x + w, y + h), (x, y + h)), ((u, v),) * 4, col)

    def hud_icon(self, out, block, cx, cy, size, alpha=1.0):
        t_top, _, t_side = FACE_TILE[block]
        u = size * 0.5
        w = 0.866 * u
        tu0, tv0, tu1, tv1 = tile_rect(t_top, inset=False)
        self.hud_quad(out, ((cx - w, cy + .5 * u), (cx, cy), (cx + w, cy + .5 * u), (cx, cy + u)),
                      ((tu0, tv1), (tu0, tv0), (tu1, tv0), (tu1, tv1)), (1, 1, 1, alpha))
        su0, sv0, su1, sv1 = tile_rect(t_side, inset=False)
        self.hud_quad(out, ((cx - w, cy + .5 * u), (cx - w, cy - .5 * u), (cx, cy - u), (cx, cy)),
                      ((su0, sv1), (su0, sv0), (su1, sv0), (su1, sv1)), (.78, .78, .78, alpha))
        self.hud_quad(out, ((cx, cy), (cx, cy - u), (cx + w, cy - .5 * u), (cx + w, cy + .5 * u)),
                      ((su0, sv1), (su0, sv0), (su1, sv0), (su1, sv1)), (.55, .55, .55, alpha))

    def build_hud(self):
        out = []
        W, H = self.width, self.height
        cx, cy = W // 2, H // 2
        if self.mode == "play":
            for (x, y, w, h) in ((cx - 10, cy - 1, 20, 2), (cx - 1, cy - 10, 2, 20)):
                self.hud_rect(out, x - 1, y - 1, w + 2, h + 2, (0, 0, 0, 0.55))
            for (x, y, w, h) in ((cx - 9, cy - 1, 18, 2), (cx - 1, cy - 9, 2, 18)):
                self.hud_rect(out, x, y, w, h, (1, 1, 1, 0.9))
        if self.head_water:
            self.hud_rect(out, 0, 0, W, H, (0.1, 0.3, 0.75, 0.35))
        # хотбар
        x0, y0, size, gap = self.hotbar_geometry()
        for i, b in enumerate(self.hotbar):
            x = x0 + i * (size + gap)
            if i == self.sel:
                self.hud_rect(out, x - 3, y0 - 3, size + 6, size + 6, (1, 1, 1, 0.95))
            self.hud_rect(out, x, y0, size, size, (0.08, 0.08, 0.1, 0.72))
            self.hud_icon(out, b, x + size / 2, y0 + size / 2 - 1, size * 0.7)
        if self.mode == "pause":
            self.hud_rect(out, 0, 0, W, H, (0, 0, 0, 0.62))
            bw, bh = 280, 44
            self.buttons = []
            for i in range(3):
                bx, by = cx - bw // 2, cy - 30 - i * (bh + 12)
                self.buttons.append((bx, by, bw, bh))
                self.hud_rect(out, bx - 2, by - 2, bw + 4, bh + 4, (1, 1, 1, 0.25))
                self.hud_rect(out, bx, by, bw, bh, (0.13, 0.15, 0.2, 0.95))
        elif self.mode == "inv":
            self.hud_rect(out, 0, 0, W, H, (0, 0, 0, 0.5))
            cols = 8
            rows = (len(INVENTORY) + cols - 1) // cols
            cell = 56
            pw, ph = cols * cell + 24, rows * cell + 84
            px, py = cx - pw // 2, cy - ph // 2 + 20
            self.hud_rect(out, px - 3, py - 3, pw + 6, ph + 6, (1, 1, 1, 0.25))
            self.hud_rect(out, px, py, pw, ph, (0.1, 0.12, 0.16, 0.96))
            self.inv_cells = []
            mx, my = self._mouse
            self.hover = None
            for i, b in enumerate(INVENTORY):
                r, c = divmod(i, cols)
                x = px + 12 + c * cell
                y = py + ph - 60 - (r + 1) * cell
                self.inv_cells.append((x, y, cell - 4, b))
                hov = x <= mx < x + cell - 4 and y <= my < y + cell - 4
                if hov:
                    self.hover = b
                self.hud_rect(out, x, y, cell - 4, cell - 4, (0.3, 0.34, 0.42, 0.95) if hov else (0.18, 0.2, 0.26, 0.95))
                self.hud_icon(out, b, x + (cell - 4) / 2, y + (cell - 4) / 2 - 1, (cell - 4) * 0.72)
            self.inv_panel = (px, py, pw, ph)
        return out

    def draw_hud(self):
        verts = self.build_hud()
        glDisable(GL_DEPTH_TEST)
        glDisable(GL_CULL_FACE)
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        self.hud_prog.use()
        glUniform2f(self.hloc["screen"], float(self.width), float(self.height))
        glActiveTexture(GL_TEXTURE0)
        glBindTexture(GL_TEXTURE_2D, self.atlas_tex)
        glUniform1i(self.hloc["tex"], 0)
        arr = np.array(verts, np.float32)
        glBindVertexArray(self.hud_vao)
        glBindBuffer(GL_ARRAY_BUFFER, self.hud_vbo)
        glBufferData(GL_ARRAY_BUFFER, arr.nbytes, arr.ctypes.data, GL_DYNAMIC_DRAW)
        glDrawArrays(GL_TRIANGLES, 0, arr.size // 8)
        self.hud_prog.stop()
        glBindVertexArray(0)

        W, H = self.width, self.height
        now = time.time()
        x0, y0, size, gap = self.hotbar_geometry()
        if self.mode == "play":
            if now < self.name_until:
                self.t_name.set(NAMES[self.hotbar[self.sel]], W // 2, y0 + size + 12)
                self.t_name.draw()
            if now < self.toast_until:
                self.t_toast.set(self.toast_text, W // 2, H - 70)
                self.t_toast.draw()
            if now < self.hint_until:
                self.t_hint.set(self.HINT, W // 2 - 450, H - 18)
                self.t_hint.main.anchor_x = self.t_hint.shadow.anchor_x = "left"
                self.t_hint.draw()
        if self.show_debug:
            px, py, pz = self.pos
            tod = self.time_of_day % 1.0
            hh = int((tod * 24 + 6) % 24)
            mm = int(((tod * 24 + 6) % 1) * 60)
            tgt = ""
            if self.target:
                tb = self.world.get(*self.target[0])
                tgt = f"\nНаведён: {NAMES.get(tb, tb)} {self.target[0]}"
            self.t_debug.set(
                f"{APP_NAME} {APP_VERSION}   FPS: {self.fps:.0f}\n"
                f"XYZ: {px:.1f} {py:.1f} {pz:.1f}   чанк: {int(math.floor(px)) >> 4}, {int(math.floor(pz)) >> 4}\n"
                f"Зерно: {self.seed}   время: {hh:02d}:{mm:02d}   дальность: {self.rd}\n"
                f"Чанков: {len(self.world.chunks)} (мешей {len(self.meshes)})   полёт: {'да' if self.fly else 'нет'}"
                f"{tgt}", 8, H - 16)
            self.t_debug.draw()
        if self.mode == "pause":
            self.t_title.set("ПАУЗА", W // 2, H // 2 + 150)
            self.t_title.draw()
            labels = ["Продолжить", "Новый мир" if not self.pause_confirm else "Точно? Нажмите ещё раз", "Сохранить и выйти"]
            for t, b, text in zip(self.t_btn, self.buttons, labels):
                t.set(text, b[0] + b[2] // 2, b[1] + b[3] // 2)
                t.draw()
            self.t_menu.set(self.HINT + "\nF3 — отладка   F2 — скриншот   F11 — полный экран   − / = — дальность прорисовки",
                            W // 2, H // 2 - 170)
            self.t_menu.main.anchor_y = self.t_menu.shadow.anchor_y = "top"
            self.t_menu.draw()
        elif self.mode == "inv":
            px, py, pw, ph = self.inv_panel
            self.t_inv.set("Инвентарь — выберите блок для выбранного слота", W // 2, py + ph - 34)
            self.t_inv.draw()
            if self.hover:
                self.t_invname.set(NAMES[self.hover], W // 2, py - 22)
                self.t_invname.draw()

    # ---------- небо ----------
    def sky_state(self):
        tod = self.time_of_day % 1.0
        ang = tod * 2 * math.pi
        sh = math.sin(ang)
        day = min(1.0, max(0.0, (sh + 0.15) / 0.4))
        day = day * day * (3 - 2 * day)
        sky = lerp3((0.015, 0.025, 0.07), (0.52, 0.74, 1.0), day)
        edge = max(0.0, 1.0 - abs(sh) / 0.22)
        if edge > 0:
            sky = lerp3(sky, (0.95, 0.5, 0.25), edge * 0.55)
        amb = 0.27 + 0.73 * day
        light = (amb * (0.75 + 0.25 * day), amb * (0.8 + 0.2 * day), min(1.0, amb * (1.1 - 0.1 * day) + 0.04 * (1 - day)))
        sun_dir = np.array([math.cos(ang), math.sin(ang), 0.25])
        sun_dir /= np.linalg.norm(sun_dir)
        return sky, light, sun_dir, day

    def draw_celestial(self, eye, sun_dir, vp):
        data = []
        for d, tile, size in ((sun_dir, T_SUN, 26.0), (-sun_dir, T_MOON, 20.0)):
            if d[1] < -0.15:
                data.append(None)
                continue
            c = eye + d * 300.0
            right = np.cross(d, (0, 1, 0))
            right /= np.linalg.norm(right)
            up = np.cross(right, d)
            u0, v0, u1, v1 = tile_rect(tile, inset=False)
            q = [c - right * size - up * size, c + right * size - up * size,
                 c + right * size + up * size, c - right * size + up * size]
            uv = [(u0, v0), (u1, v0), (u1, v1), (u0, v1)]
            data.append([(*q[i], *uv[i], 1.0) for i in range(4)])
        verts = []
        for d in data:
            verts.extend(d if d else [(0.0,) * 6] * 4)
        arr = np.array(verts, np.float32)
        glBindVertexArray(self.sky_mesh_vao)
        glBindBuffer(GL_ARRAY_BUFFER, self.sky_vbo)
        glBufferData(GL_ARRAY_BUFFER, arr.nbytes, arr.ctypes.data, GL_DYNAMIC_DRAW)
        glDrawElements(GL_TRIANGLES, 12, GL_UNSIGNED_INT, ctypes.c_void_p(0))

    # ---------- отрисовка ----------
    def on_resize(self, width, height):
        super().on_resize(width, height)

    def eye_pos(self):
        return self.pos + np.array([0.0, EYE, 0.0])

    def forward(self):
        cp = math.cos(self.pitch)
        return np.array([-math.sin(self.yaw) * cp, math.sin(self.pitch), -math.cos(self.yaw) * cp])

    def on_draw(self):
        fbw, fbh = self.get_framebuffer_size()
        glViewport(0, 0, fbw, fbh)
        sky, light, sun_dir, day = self.sky_state()
        eye = self.eye_pos()
        underwater = self.head_water
        fog_color = (0.08, 0.22, 0.5) if underwater else sky
        glClearColor(fog_color[0], fog_color[1], fog_color[2], 1.0)
        glClear(GL_COLOR_BUFFER_BIT | GL_DEPTH_BUFFER_BIT)

        f = self.forward()
        aspect = max(0.1, self.width / max(1, self.height))
        fov = math.radians(78 if not self.keys[key.LCTRL] else 84)
        mvp = perspective(fov, aspect, 0.06, 700.0) @ look_at(eye, eye + f)
        mvp_buf = (GLfloat * 16)(*mvp.flatten())

        L = self.loc
        self.prog.use()
        glActiveTexture(GL_TEXTURE0)
        glBindTexture(GL_TEXTURE_2D, self.atlas_tex)
        glUniform1i(L["tex"], 0)
        glUniformMatrix4fv(L["mvp"], 1, GL_TRUE, mvp_buf)
        glUniform3f(L["cam"], *[float(v) for v in eye])
        glUniform3f(L["offset"], 0.0, 0.0, 0.0)

        # солнце и луна
        glDisable(GL_DEPTH_TEST)
        glDisable(GL_CULL_FACE)
        glUniform3f(L["fog_color"], *fog_color)
        glUniform1f(L["fog_start"], 5000.0)
        glUniform1f(L["fog_end"], 6000.0)
        glUniform3f(L["light"], 1.0, 1.0, 1.0)
        glUniform1f(L["cut"], 0.5)
        if not underwater:
            self.draw_celestial(eye, sun_dir, mvp)

        glEnable(GL_DEPTH_TEST)
        glEnable(GL_CULL_FACE)
        glCullFace(GL_BACK)
        glFrontFace(GL_CCW)
        fog_end = 16.0 if underwater else self.rd * CH - 6.0
        glUniform1f(L["fog_start"], 0.0 if underwater else fog_end * 0.55)
        glUniform1f(L["fog_end"], fog_end if not underwater else 22.0)
        glUniform3f(L["light"], *light)

        pcx, pcz = int(math.floor(eye[0])) >> 4, int(math.floor(eye[2])) >> 4
        vis = []
        for (kx, kz), (op, wt) in self.meshes.items():
            if abs(kx - pcx) > self.rd or abs(kz - pcz) > self.rd:
                continue
            cxw, czw = kx * CH + 8.0, kz * CH + 8.0
            v = (cxw - eye[0]) * f[0] + (40 - eye[1]) * f[1] + (czw - eye[2]) * f[2]
            if v < -34.0 and (abs(kx - pcx) > 1 or abs(kz - pcz) > 1):
                continue
            vis.append((kx, kz, op, wt))

        glUniform1f(L["cut"], 0.5)
        for kx, kz, op, wt in vis:
            if op:
                glUniform3f(L["offset"], float(kx * CH), 0.0, float(kz * CH))
                op.draw()

        # рамка выделения
        if self.target and self.mode == "play":
            bx, by, bz = self.target[0]
            glUniform3f(L["offset"], float(bx), float(by), float(bz))
            glBindVertexArray(self.box_vao)
            glDrawArrays(GL_LINES, 0, 24)

        # вода
        glEnable(GL_BLEND)
        glBlendFunc(GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA)
        glDisable(GL_CULL_FACE)
        glUniform1f(L["cut"], 0.01)
        for kx, kz, op, wt in vis:
            if wt:
                glUniform3f(L["offset"], float(kx * CH), 0.0, float(kz * CH))
                wt.draw()
        glDisable(GL_BLEND)
        self.prog.stop()
        glBindVertexArray(0)

        self.draw_hud()

    # ---------- чанки ----------
    def mesh_chunk(self, key_):
        old = self.meshes.pop(key_, None)
        if old:
            for m in old:
                if m:
                    m.delete()
        pad = self.world.padded(*key_)
        op, wt = build_mesh(pad)
        self.meshes[key_] = (Mesh(*op) if op else None, Mesh(*wt) if wt else None)

    def stream(self, budget=0.007):
        t0 = time.perf_counter()
        pcx, pcz = int(math.floor(self.pos[0])) >> 4, int(math.floor(self.pos[2])) >> 4
        R = self.rd
        ch = self.world.chunks
        for dx, dz, d in self.offsets:
            if d > R + 1.5:
                break
            k = (pcx + dx, pcz + dz)
            if k not in ch:
                self.world.ensure(*k)
            elif d <= R + 0.5 and k not in self.meshes and self.world.neighbors_ready(*k):
                self.mesh_chunk(k)
            else:
                continue
            if time.perf_counter() - t0 > budget:
                break
        now = time.time()
        if now > self.next_unload:
            self.next_unload = now + 1.5
            for k in list(self.meshes):
                if max(abs(k[0] - pcx), abs(k[1] - pcz)) > R + 2:
                    for m in self.meshes.pop(k):
                        if m:
                            m.delete()
            for k in list(ch):
                if max(abs(k[0] - pcx), abs(k[1] - pcz)) > R + 3:
                    del ch[k]

    # ---------- физика ----------
    def collides(self, x, y, z):
        w = self.world
        for bx in range(int(math.floor(x - HW)), int(math.floor(x + HW)) + 1):
            for bz in range(int(math.floor(z - HW)), int(math.floor(z + HW)) + 1):
                for by in range(int(math.floor(y)), int(math.floor(y + PH - 1e-6)) + 1):
                    if w.solid(bx, by, bz):
                        return True
        return False

    def move_axis(self, axis, delta):
        if delta == 0:
            return
        steps = max(1, int(math.ceil(abs(delta) / 0.35)))
        step = delta / steps
        p = self.pos
        for _ in range(steps):
            p[axis] += step
            if self.collides(p[0], p[1], p[2]):
                half = PH if (axis == 1 and step > 0) else (0.0 if axis == 1 else HW)
                if step > 0:
                    edge = p[axis] + half
                    p[axis] = math.floor(edge) - half - 1e-4
                else:
                    edge = p[axis] - (0.0 if axis == 1 else HW)
                    p[axis] = math.floor(edge) + 1 + (0.0 if axis == 1 else HW) + 1e-4
                if axis == 1 and step < 0:
                    self.on_ground = True
                self.vel[axis] = 0.0
                return

    def unstick(self):
        p = self.pos
        for _ in range(HEIGHT):
            if not self.collides(p[0], p[1], p[2]):
                break
            p[1] += 1.0

    def update_player(self, dt):
        k = self.keys
        fwd = np.array([-math.sin(self.yaw), 0.0, -math.cos(self.yaw)])
        right = np.array([math.cos(self.yaw), 0.0, -math.sin(self.yaw)])
        wish = fwd * (k[key.W] - k[key.S]) + right * (k[key.D] - k[key.A])
        ln = np.linalg.norm(wish)
        if ln > 0:
            wish /= ln

        px, py, pz = self.pos
        self.in_water = self.world.get(int(math.floor(px)), int(math.floor(py + 0.4)), int(math.floor(pz))) == WATER
        self.head_water = self.world.get(int(math.floor(px)), int(math.floor(py + EYE)), int(math.floor(pz))) == WATER

        sprint = k[key.LCTRL] and k[key.W]
        if self.fly:
            speed = 22.0 if k[key.LCTRL] else 11.0
            target = wish * speed
            self.vel[0] += (target[0] - self.vel[0]) * min(1.0, 10 * dt)
            self.vel[2] += (target[2] - self.vel[2]) * min(1.0, 10 * dt)
            vy = (1 if k[key.SPACE] else 0) - (1 if k[key.LSHIFT] else 0)
            self.vel[1] += (vy * 9.0 - self.vel[1]) * min(1.0, 10 * dt)
        else:
            speed = 4.4
            if sprint:
                speed = 6.6
            if k[key.LSHIFT]:
                speed = 1.6
            if self.in_water:
                speed *= 0.6
            target = wish * speed
            acc = 11.0 if self.on_ground else (5.0 if not self.in_water else 4.0)
            self.vel[0] += (target[0] - self.vel[0]) * min(1.0, acc * dt)
            self.vel[2] += (target[2] - self.vel[2]) * min(1.0, acc * dt)
            if self.in_water:
                self.vel[1] -= 9.0 * dt
                self.vel[1] *= max(0.0, 1.0 - 2.5 * dt)
                if k[key.SPACE]:
                    self.vel[1] = min(self.vel[1] + 22.0 * dt, 3.6)
            else:
                self.vel[1] -= 28.0 * dt
                self.vel[1] = max(self.vel[1], -60.0)
                if k[key.SPACE] and self.on_ground:
                    self.vel[1] = 8.6
        self.on_ground = False
        self.move_axis(0, self.vel[0] * dt)
        self.move_axis(2, self.vel[2] * dt)
        self.move_axis(1, self.vel[1] * dt)
        if self.fly and self.on_ground and not k[key.SPACE]:
            pass
        if self.pos[1] < -10:
            self.pos[1] = HEIGHT
            self.vel[:] = 0

    # ---------- действия с блоками ----------
    def raycast(self):
        o = self.eye_pos()
        d = self.forward()
        x, y, z = (int(math.floor(v)) for v in o)
        step = [1 if v > 0 else -1 for v in d]
        inf = float("inf")
        tdelta = [abs(1.0 / v) if v != 0 else inf for v in d]
        cell = [x, y, z]
        tmax = []
        for i in range(3):
            if d[i] == 0:
                tmax.append(inf)
            else:
                nb = cell[i] + (1 if d[i] > 0 else 0)
                tmax.append((nb - o[i]) / d[i])
        prev = None
        w = self.world
        while True:
            b = w.get(cell[0], cell[1], cell[2])
            if b not in (AIR, WATER):
                return tuple(cell), prev
            axis = tmax.index(min(tmax))
            if tmax[axis] > REACH:
                return None
            prev = tuple(cell)
            cell[axis] += step[axis]
            tmax[axis] += tdelta[axis]

    def player_overlaps(self, bx, by, bz):
        px, py, pz = self.pos
        return (bx < px + HW and bx + 1 > px - HW and bz < pz + HW and bz + 1 > pz - HW
                and by < py + PH and by + 1 > py)

    def edit(self, x, y, z, b):
        touched = self.world.set_block(x, y, z, b)
        if touched:
            for k in touched:
                if k in self.meshes or k in self.world.chunks:
                    if self.world.neighbors_ready(*k):
                        self.mesh_chunk(k)

    def do_action(self, button):
        hit = self.raycast()
        if not hit:
            return
        (x, y, z), prev = hit
        if button == mouse.LEFT:
            if self.world.get(x, y, z) != BEDROCK:
                self.edit(x, y, z, AIR)
        elif button == mouse.RIGHT and prev:
            px, py, pz = prev
            if 0 <= py < HEIGHT and not self.player_overlaps(px, py, pz):
                self.edit(px, py, pz, self.hotbar[self.sel])
        elif button == mouse.MIDDLE:
            b = self.world.get(x, y, z)
            if b in INVENTORY:
                if b in self.hotbar:
                    self.sel = self.hotbar.index(b)
                else:
                    self.hotbar[self.sel] = b
                self.name_until = time.time() + 1.8

    # ---------- главный цикл ----------
    def update(self, dt):
        dt = min(dt, 0.05)
        if dt > 0:
            self.fps = self.fps * 0.9 + (1.0 / dt) * 0.1 if self.fps else 1.0 / dt
        if self.mode == "play":
            self.time_of_day += dt / DAY_LEN
            self.update_player(dt)
            self.target = self.raycast()
            now = time.time()
            if self.held and now - self.last_action > 0.2:
                self.last_action = now
                for b in self.held:
                    self.do_action(b)
        self.stream()
        if time.time() > self.autosave_at:
            self.autosave_at = time.time() + 60
            self.save()

    # ---------- ввод ----------
    _mouse = (0, 0)

    def on_mouse_motion(self, x, y, dx, dy):
        self._mouse = (x, y)
        if self.mode == "play" and self.exclusive:
            self.yaw -= dx * 0.0022
            self.pitch = max(-math.radians(89.5), min(math.radians(89.5), self.pitch + dy * 0.0022))

    def on_mouse_drag(self, x, y, dx, dy, buttons, modifiers):
        self.on_mouse_motion(x, y, dx, dy)

    def on_mouse_press(self, x, y, button, modifiers):
        self._mouse = (x, y)
        if self.mode == "play":
            if not self.exclusive:
                self.capture(True)
                return
            if button in (mouse.LEFT, mouse.RIGHT, mouse.MIDDLE):
                self.do_action(button)
                self.held.add(button)
                self.last_action = time.time() + 0.15
        elif self.mode == "pause" and button == mouse.LEFT:
            for i, (bx, by, bw, bh) in enumerate(self.buttons):
                if bx <= x < bx + bw and by <= y < by + bh:
                    self.pause_click(i)
                    break
        elif self.mode == "inv" and button == mouse.LEFT:
            for (cx_, cy_, s, b) in getattr(self, "inv_cells", []):
                if cx_ <= x < cx_ + s and cy_ <= y < cy_ + s:
                    self.hotbar[self.sel] = b
                    self.name_until = time.time() + 1.8
                    return
            x0, y0, size, gap = self.hotbar_geometry()
            for i in range(9):
                bx = x0 + i * (size + gap)
                if bx <= x < bx + size and y0 <= y < y0 + size:
                    self.sel = i

    def on_mouse_release(self, x, y, button, modifiers):
        self.held.discard(button)

    def on_mouse_scroll(self, x, y, sx, sy):
        if self.mode in ("play", "inv"):
            self.sel = (self.sel - int(math.copysign(1, sy))) % 9 if sy else self.sel
            self.name_until = time.time() + 1.8

    def pause_click(self, i):
        if i == 0:
            self.set_mode("play")
        elif i == 1:
            if self.pause_confirm:
                self.pause_confirm = False
                self.new_world()
            else:
                self.pause_confirm = True
        else:
            self.save()
            self.close()

    def set_mode(self, mode):
        self.mode = mode
        self.held.clear()
        self.pause_confirm = False
        self.capture(mode == "play")
        if mode == "play":
            self.hint_until = 0

    def on_key_press(self, symbol, modifiers):
        if symbol == key.ESCAPE:
            self.set_mode("pause" if self.mode == "play" else "play")
            if self.mode == "play":
                self.save()
            return
        if symbol == key.E:
            if self.mode == "play":
                self.set_mode("inv")
            elif self.mode == "inv":
                self.set_mode("play")
            return
        if symbol == key.F3:
            self.show_debug = not self.show_debug
        elif symbol == key.F11:
            self.set_fullscreen(not self.fullscreen)
        elif symbol == key.F2:
            path = self.root / f"screenshot_{time.strftime('%Y%m%d_%H%M%S')}.png"
            pyglet.image.get_buffer_manager().get_color_buffer().save(str(path))
            self.toast(f"Скриншот: {path.name}")
        if self.mode != "play":
            return
        if symbol == key.F:
            self.fly = not self.fly
            self.vel[1] = 0
            self.toast("Полёт: включён (Пробел/Shift — вверх/вниз)" if self.fly else "Полёт: выключен")
        elif symbol == key.SPACE:
            now = time.time()
            if now - self.last_space < 0.28:
                self.fly = not self.fly
                self.vel[1] = 0
                self.toast("Полёт: включён" if self.fly else "Полёт: выключен")
            self.last_space = now
        elif key._1 <= symbol <= key._9:
            self.sel = symbol - key._1
            self.name_until = time.time() + 1.8
        elif symbol in (key.MINUS, key.NUM_SUBTRACT):
            self.rd = max(3, self.rd - 1)
            self.toast(f"Дальность прорисовки: {self.rd}")
        elif symbol in (key.EQUAL, key.PLUS, key.NUM_ADD):
            self.rd = min(14, self.rd + 1)
            self.toast(f"Дальность прорисовки: {self.rd}")

    def on_deactivate(self):
        if self.mode == "play":
            self.set_mode("pause")

    def on_close(self):
        self.save()
        super().on_close()


# --------------------------------------------------------------------------

def main():
    args = sys.argv[1:]
    if "--help" in args or "-h" in args:
        print(__doc__)
        return
    seed = None
    if "--seed" in args:
        try:
            seed = int(args[args.index("--seed") + 1])
        except (IndexError, ValueError):
            print("Использование: --seed ЧИСЛО")
            return
    Game(seed=seed, new_world="--new" in args)
    pyglet.app.run()


if __name__ == "__main__":
    main()
