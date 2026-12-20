#!/usr/bin/env python3
"""Every terrain texture of the game, as pictures to paint with.

A texture is the rectangle of a texture page a face uses, seen through its
colour table, cut out of the unit's video memory (its .crm). The same picture
in many units (an area's units share their textures) is kept once. Each one is
written as <hash>.png into the output folder, and index.json lists them:

    {"textures": [{"id": <hash>, "w": .., "h": .., "area": "city",
                   "units": ["city9", ...], "faces": <how many faces use it>}],
     "units": <units read>}

The editor paints with them: a picture from another unit is a new image for
the unit it is painted in (levelpatch places it into that unit's video memory).

    python texcatalog.py --disc KAIN2.img --units catalog.json --out <folder>
"""

import argparse
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import disc  # noqa: E402
import textures  # noqa: E402
from level import parse_level  # noqa: E402

MIN_SIZE = 8        # smaller rectangles are slivers of a texture, not textures


def face_rects(level):
    """{(tpage, clut, u0, v0, u1, v1): faces} of the unit's textured faces."""
    entries = textures.texture_entries(level)
    out = {}
    for f in level.terrain.faces:
        tex = textures.face_texture(level, entries, f)
        if tex is None:
            continue
        tpage, clut, uvs = tex
        us, vs = [u for u, _ in uvs], [v for _, v in uvs]
        r = (tpage, clut, min(us), min(vs), max(us), max(vs))
        if r[4] - r[2] + 1 < MIN_SIZE or r[5] - r[3] + 1 < MIN_SIZE:
            continue
        out[r] = out.get(r, 0) + 1
    # a rectangle inside another of the same page and colours is part of that texture
    keep = {}
    for r, n in out.items():
        outer = [o for o in out if o != r and o[:2] == r[:2] and o[2] <= r[2] and o[3] <= r[3]
                 and o[4] >= r[4] and o[5] >= r[5]]
        if outer:
            big = max(outer, key=lambda o: (o[4] - o[2]) * (o[5] - o[3]))
            keep[big] = keep.get(big, 0) + n
        else:
            keep[r] = keep.get(r, 0) + n
    return keep


def raw_key(vram, r):
    """A hash of the rectangle's texels and its colour table as they are in video memory."""
    tpage, clut, u0, v0, u1, v1 = r
    mode = (tpage >> 7) & 3
    per = {0: 4, 1: 2}.get(mode, 1)
    tx, ty = (tpage & 15) * 64, ((tpage >> 4) & 1) * 256
    h = hashlib.sha1()
    h.update(bytes((mode,)) + (u0 % per).to_bytes(1, "little") + (u1 - u0).to_bytes(2, "little"))
    for v in range(v0, v1 + 1):
        base = (ty + v) * textures.VRAM_W + tx
        row = vram[base + u0 // per: base + u1 // per + 1]
        h.update(b"".join(x.to_bytes(2, "little") for x in row))
    cx, cy = (clut & 63) * 16, clut >> 6
    n = {0: 16, 1: 256}.get(mode, 0)
    pal = vram[cy * textures.VRAM_W + cx: cy * textures.VRAM_W + cx + n]
    h.update(b"".join(x.to_bytes(2, "little") for x in pal))
    return h.hexdigest()[:16]


def cut(vram, r):
    """(w, h, RGBA bytes) of the rectangle."""
    tpage, clut, u0, v0, u1, v1 = r
    mode = (tpage >> 7) & 3
    tx, ty = (tpage & 15) * 64, ((tpage >> 4) & 1) * 256
    cx, cy = (clut & 63) * 16, clut >> 6
    pal = [bytes(textures._rgba(vram[cy * textures.VRAM_W + cx + i])) for i in range({0: 16, 1: 256}.get(mode, 0))]
    w, h = u1 - u0 + 1, v1 - v0 + 1
    out = bytearray()
    for v in range(v0, v1 + 1):
        base = (ty + v) * textures.VRAM_W + tx
        for u in range(u0, u1 + 1):
            if mode == 0:
                out += pal[(vram[base + (u >> 2)] >> ((u & 3) * 4)) & 15]
            elif mode == 1:
                out += pal[(vram[base + (u >> 1)] >> ((u & 1) * 8)) & 255]
            else:
                out += bytes(textures._rgba(vram[base + u]))
    return w, h, bytes(out)


def area_of(unit):
    return re.sub(r"\d+$", "", unit)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--disc", required=True)
    ap.add_argument("--units", required=True, help="the object catalog (objcatalog.py), for its list of units")
    ap.add_argument("--out", required=True, help="folder for the pictures and index.json")
    args = ap.parse_args(argv)

    with open(args.units) as f:
        units = json.load(f)["units"]
    bf = disc.BigFile(args.disc)
    os.makedirs(args.out, exist_ok=True)
    found = {}
    done = 0
    for unit in units:
        try:
            level = parse_level(bf.read_level(unit))
            crm = bf.read_file(disc.level_path(unit).replace(".drm", ".crm"), unit)
        except Exception as ex:           # a unit the disc can't give: skip it
            print("%s: skipped (%s)" % (unit, ex))
            continue
        vram = textures.build_vram(level, crm)
        for r, n in face_rects(level).items():
            key = raw_key(vram, r)
            e = found.get(key)
            if e is None:
                w, h, rgba = cut(vram, r)
                if not any(rgba[3::4]):           # all see-through
                    continue
                textures.write_png(os.path.join(args.out, key + ".png"), w, h, rgba)
                e = found[key] = {"id": key, "w": w, "h": h, "area": area_of(unit), "units": [], "faces": 0}
            if unit not in e["units"]:
                e["units"].append(unit)
            e["faces"] += n
        done += 1
    cat = sorted(found.values(), key=lambda e: (e["area"], -e["faces"], e["id"]))
    with open(os.path.join(args.out, "index.json"), "w") as f:
        json.dump({"textures": cat, "units": done}, f, separators=(",", ":"))
    print("%d textures from %d units -> %s" % (len(cat), done, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
