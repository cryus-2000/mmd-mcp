"""Read/modify MME effect mapping files (.emm, Version 3), keeping MME's layout.

Layout written by MME:
  [Object]            Pmd1 = model.pmx / Acs2 = stage.x   (keys numbered by load order)
  [Effect]            main tab:  Default = none, Pmd1 = x.fx, Pmd1[3] = subset.fx
  [Effect@TabName]    offscreen tabs: Owner = Acs1, Pmd1 = fx, Pmd1.show = false
Paths may be relative to the MMD folder (UserFile\\...).
"""
import os, re

ENCODINGS = ("utf-8-sig", "cp932", "utf-16")


def emm_path(pmm):
    return os.path.splitext(pmm)[0] + ".emm"


def load(path):
    raw = open(path, "rb").read()
    for enc in ENCODINGS:
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sections, order, cur = {}, [], None
    for line in txt.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^\[(.+)\]$", s)
        if m:
            cur = m.group(1)
            sections.setdefault(cur, [])
            order.append(cur)
            continue
        if cur and "=" in s:
            k, v = s.split("=", 1)
            sections[cur].append([k.strip(), v.strip()])
    return dict(sections=sections, order=order, encoding=enc)


def save(doc, path):
    out = []
    for name in doc["order"]:
        out.append(f"[{name}]")
        for k, v in doc["sections"][name]:
            out.append(f"{k} = {v}")
        out.append("")
    data = "\r\n".join(out) + "\r\n"
    # MME 0.37 reads Shift-JIS; keep what the file used
    enc = doc.get("encoding", "cp932")
    with open(path, "wb") as f:
        f.write(data.encode("cp932" if enc == "utf-8-sig" else enc, errors="strict"))


def get(doc, sec, key):
    for k, v in doc["sections"].get(sec, []):
        if k == key:
            return v
    return None


def put(doc, sec, key, value):
    rows = doc["sections"].setdefault(sec, [])
    if sec not in doc["order"]:
        doc["order"].append(sec)
    for row in rows:
        if row[0] == key:
            row[1] = value
            return
    # keep subset/.show keys right after their object key
    base = re.split(r"[\[.]", key)[0]
    idx = max([i for i, r in enumerate(rows) if re.split(r"[\[.]", r[0])[0] == base], default=len(rows) - 1)
    rows.insert(idx + 1, [key, value])


def delete(doc, sec, key):
    rows = doc["sections"].get(sec, [])
    doc["sections"][sec] = [r for r in rows if r[0] != key]


def objects(doc):
    return {k: v for k, v in doc["sections"].get("Object", [])}


def tabs(doc):
    return ["Main" if s == "Effect" else s.split("@", 1)[1] for s in doc["order"] if s.startswith("Effect")]


def resolve_object(doc, obj):
    """obj: key like 'Pmd2' or a substring of the object's file path/name."""
    objs = objects(doc)
    if obj in objs:
        return obj
    hits = [k for k, v in objs.items() if obj.lower() in v.lower()]
    if len(hits) == 1:
        return hits[0]
    raise ValueError(f"object {obj!r} {'is ambiguous' if hits else 'not found'}; objects: {objs}")


def section_for(tab):
    return "Effect" if tab in ("", "Main", "main", "Effect") else f"Effect@{tab}"


def summary(doc):
    out = dict(objects=objects(doc), tabs={})
    for s in doc["order"]:
        if s.startswith("Effect"):
            out["tabs"]["Main" if s == "Effect" else s[7:]] = {k: v for k, v in doc["sections"][s]}
    return out
