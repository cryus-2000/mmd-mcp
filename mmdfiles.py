"""Minimal readers for VMD (motion) and PMX (model) files: names and frame ranges only."""
import struct


def _sjis(b):
    return b.split(b"\0", 1)[0].decode("cp932", errors="replace")


def read_vmd(path):
    d = open(path, "rb").read()
    o = 30
    model = _sjis(d[o:o + 20]); o += 20
    out = dict(model_name=model, bones={}, morphs={}, camera_keys=0, light_keys=0, last_frame=0)

    def count():
        nonlocal o
        if o + 4 > len(d):
            return 0
        n = struct.unpack_from("<I", d, o)[0]; o += 4
        return n
    n = count()
    for _ in range(n):
        name = _sjis(d[o:o + 15]); fr = struct.unpack_from("<I", d, o + 15)[0]; o += 111
        out["bones"][name] = out["bones"].get(name, 0) + 1
        out["last_frame"] = max(out["last_frame"], fr)
    n = count()
    for _ in range(n):
        name = _sjis(d[o:o + 15]); fr = struct.unpack_from("<I", d, o + 15)[0]; o += 23
        out["morphs"][name] = out["morphs"].get(name, 0) + 1
        out["last_frame"] = max(out["last_frame"], fr)
    n = count()
    for _ in range(n):
        fr = struct.unpack_from("<I", d, o)[0]; o += 61
        out["last_frame"] = max(out["last_frame"], fr)
    out["camera_keys"] = n
    n = count()
    for _ in range(n):
        fr = struct.unpack_from("<I", d, o)[0]; o += 28
    out["light_keys"] = n
    return out


def read_pmx(path):
    d = open(path, "rb").read()
    assert d[:4] == b"PMX ", "not a PMX file"
    o = 8
    nglob = d[o]; o += 1
    g = list(d[o:o + nglob]); o += nglob
    enc = "utf-16-le" if g[0] == 0 else "utf-8"
    addv, vsz, tsz, msz, bsz, msz2, rsz = g[1], g[2], g[3], g[4], g[5], g[6], g[7]

    def text():
        nonlocal o
        n = struct.unpack_from("<i", d, o)[0]; o += 4
        s = d[o:o + n].decode(enc, errors="replace"); o += n
        return s

    def i32():
        nonlocal o
        v = struct.unpack_from("<i", d, o)[0]; o += 4
        return v
    name = text(); name_en = text(); comment = text(); text()
    nv = i32()
    for _ in range(nv):
        o += 32 + 16 * addv
        w = d[o]; o += 1
        o += {0: bsz, 1: 2 * bsz + 4, 2: 4 * bsz + 16, 3: 2 * bsz + 4 + 36, 4: 4 * bsz + 16}[w]
        o += 4
    nf = i32()
    o += nf * vsz  # faces
    for _ in range(i32()):  # textures
        text()
    nmat = i32()
    materials = []
    for _ in range(nmat):
        materials.append(text()); text()
        o += 16 + 12 + 4 + 12 + 1 + 16 + 4 + 2 * tsz + 1
        toon_shared = d[o]; o += 1
        o += 1 if toon_shared else tsz
        text(); o += 4
    bones = []
    for _ in range(i32()):
        bones.append(text()); text()
        o += 12 + bsz + 4
        flag = struct.unpack_from("<H", d, o)[0]; o += 2
        o += bsz if flag & 0x1 else 12
        if flag & 0x300:
            o += bsz + 4
        if flag & 0x400:
            o += 12
        if flag & 0x800:
            o += 24
        if flag & 0x2000:
            o += 4
        if flag & 0x20:
            o += bsz + 4 + 4
            for _ in range(i32()):
                o += bsz
                lim = d[o]; o += 1
                if lim:
                    o += 24
    morphs = []
    for _ in range(i32()):
        morphs.append(text()); text()
        o += 1
        t = d[o]; o += 1
        n = i32()
        size = {0: msz2 + 4, 1: vsz + 12, 2: bsz + 28, 3: vsz + 16, 4: vsz + 16, 5: vsz + 16,
                6: vsz + 16, 7: vsz + 16, 8: msz + 113, 9: msz2 + 4, 10: rsz + 25}[t]
        o += n * size
    return dict(name=name, name_en=name_en, comment=comment, vertices=nv, materials=materials,
                bones=bones, morphs=morphs)


def check_motion(vmd, pmx):
    """Which bones/morphs the motion drives that the model lacks."""
    m, p = read_vmd(vmd), read_pmx(pmx)
    mb = set(p["bones"]); mm = set(p["morphs"])
    return dict(
        motion_last_frame=m["last_frame"],
        missing_bones={b: n for b, n in m["bones"].items() if b not in mb},
        missing_morphs={b: n for b, n in m["morphs"].items() if b not in mm},
        bones_driven=len(m["bones"]), morphs_driven=len(m["morphs"]))
