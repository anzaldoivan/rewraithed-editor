"""Rewraithed level editor: a Blender panel around the leveldump tools.

Open a unit from the game, edit its geometry, textures and objects in Blender,
and install the result into the port's mods folder, from one panel in the 3D
view's sidebar (N key, "Rewraithed" tab). See editor/blender/README.md.

The work is done by the command-line tools in editor/leveldump, run with
Blender's own Python, so nothing else needs installing.
"""

bl_info = {
    "name": "Rewraithed level editor",
    "author": "rewraithed",
    "version": (0, 5, 0),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar > Rewraithed",
    "description": "Edit Soul Reaver prototype levels for the rewraithed PC port",
    "category": "Import-Export",
}

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time

import bpy
import bpy.utils.previews
from bpy.app.handlers import persistent
from bpy.props import (BoolProperty, IntVectorProperty, CollectionProperty, EnumProperty, FloatProperty, IntProperty,
                       StringProperty)
from mathutils import Vector

LOG_NAME = "Rewraithed log"
SCALE = 0.01
INTRO = re.compile(r"^intro_(\d+)_(.+)$")

# what each kind of object looks like: colour, and the library's icon and label
KINDS = [
    ("creature", (0.85, 0.12, 0.08), "GHOST_ENABLED", "Creatures"),
    ("boss", (0.62, 0.18, 0.9), "OUTLINER_OB_ARMATURE", "Bosses"),
    ("object", (0.95, 0.62, 0.12), "OBJECT_DATA", "Objects"),
    ("effect", (0.92, 0.92, 0.92), "LIGHT_POINT", "Effects"),
    ("start", (0.15, 0.9, 0.25), "ARMATURE_DATA", "Raziel's start"),
    ("marker", (0.6, 0.6, 0.6), "EMPTY_SINGLE_ARROW", "Markers"),
]
KIND_COLOUR = {k: c for k, c, _, _ in KINDS}
KIND_ICON = {k: i for k, _, i, _ in KINDS}
# every special ability, Reaver and glyph (the debug menu's three "ALL" entries, DEBUG.c)
ALL_ABILITIES = 0x3F | 0x3FC00 | 0x01FC0000
MARKERS = {"marker", "campath"}       # the unit's own path and camera markers: not in the library


# --- settings ---------------------------------------------------------------

def _addon_key():
    return __package__ or __name__


def _prefs():
    addon = bpy.context.preferences.addons.get(_addon_key())
    return addon.preferences if addon else None


def _bundle_dir():
    """The editor's folder when it runs as Rewraithed Editor, the port's own
    build of Blender: <game folder>/editor/blender/blender.exe, with
    editor/rewraithed-editor.txt; else "". Its game folder and tools are
    then found without the preferences."""
    d = os.path.dirname(os.path.dirname(os.path.abspath(bpy.app.binary_path)))
    return d if os.path.isfile(os.path.join(d, "rewraithed-editor.txt")) else ""


def _game_dir():
    p = _prefs()
    if p and p.game_dir:
        return bpy.path.abspath(p.game_dir)
    return os.path.dirname(_bundle_dir()) if _bundle_dir() else ""


# The games' discs next to the exes, as the launcher's Game Version uses them:
# the US release's in disc (rewraithed.exe), then the July 14 prototype's in
# proto/1999-07-14, where Load Earlier Areas unpacks it (rewraithed-jly14.exe)
RETAIL_NAME = "Legacy of Kain - Soul Reaver (v1.1)"
DISC_FOLDERS = (("disc",), "rewraithed.exe"), (("proto", "1999-07-14"), "rewraithed-jly14.exe")


def _image_in(folder):
    """The disc image in a folder: the US release's by name, else any .bin/.img/.iso."""
    if not os.path.isdir(folder):
        return ""
    names = sorted(os.listdir(folder), key=lambda n: (not n.startswith(RETAIL_NAME), n.lower()))
    for name in names:
        if os.path.splitext(name)[1].lower() in (".img", ".bin", ".iso") and not name.lower().endswith(".img.bin"):
            return os.path.join(folder, name)
    return ""


def _found_disc():
    """(disc image, the exe that plays it) of the first game found next to the exes."""
    for parts, exe in DISC_FOLDERS:
        image = _image_in(os.path.join(_game_dir(), *parts))
        if image:
            return image, exe
    return "", "rewraithed.exe"


def _disc_path():
    p = _prefs()
    if p and p.disc_path:
        return bpy.path.abspath(p.disc_path)
    return _found_disc()[0]


def _game_exe():
    """The game the editor plays: the one of the disc it reads. A disc set in
    the preferences is the US release's unless it is in proto/1999-07-14."""
    p = _prefs()
    if p and p.disc_path:
        folder = os.path.basename(os.path.dirname(os.path.abspath(bpy.path.abspath(p.disc_path)))).lower()
        return "rewraithed-jly14.exe" if folder == "1999-07-14" else "rewraithed.exe"
    return _found_disc()[1]


def _tools_dir():
    p = _prefs()
    if p and p.tools_dir:
        return bpy.path.abspath(p.tools_dir)
    # Rewraithed Editor: editor/leveldump; from the repository: editor/blender/
    # next to editor/leveldump/
    for root in (_bundle_dir(), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        here = os.path.join(root, "leveldump") if root else ""
        if here and os.path.isfile(os.path.join(here, "levelpatch.py")):
            return here
    return ""


MAIN = "MAIN"          # the port's own game: the disc it plays (Retail, or the July 14 prototype)
LOST = "LOST"          # the Lost Levels, as the launcher's Load Lost Levels converted them (lost/)


def _main_mods_dir():
    return os.path.join(_game_dir(), "mods")


def _proto_dir(*parts):
    return os.path.join(_game_dir(), "proto", *parts)


def _lost_dir(*parts):
    return os.path.join(_game_dir(), "lost", *parts)


def _lost_ready():
    """The launcher converted the Lost Levels (lost/index.txt)."""
    return bool(_game_dir()) and os.path.isfile(_lost_dir("index.txt"))


def _lost_units():
    """The Lost Levels' units: lost/kain2/area/<area>/bin/<unit>.drm."""
    units = []
    root = _lost_dir("kain2", "area")
    if not os.path.isdir(root):
        return units
    for area in os.listdir(root):
        bin_dir = os.path.join(root, area, "bin")
        if os.path.isdir(bin_dir):
            units += [f[:-4].lower() for f in os.listdir(bin_dir)
                      if f.lower().endswith(".drm") and re.fullmatch(r"[a-z]+[0-9]+", f[:-4].lower())]
    return units


def _proto_versions():
    """Dates of the prototypes whose maps the launcher extracted in a level
    format the game loads (proto/<date>/areas/index.txt, "format 1")."""
    out = []
    root = _proto_dir()
    if not _game_dir() or not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        index = os.path.join(root, name, "areas", "index.txt")
        if os.path.isfile(index):
            try:
                with open(index) as f:
                    if any(line.strip() == "format 1" for line in f):
                        out.append(name)
            except OSError:
                pass
    return out


def _proto_units(date):
    """[(unit, startable)] of a prototype, from its index."""
    units = []
    try:
        with open(_proto_dir(date, "areas", "index.txt")) as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0] == "unit":
                    units.append((parts[1].lower(), len(parts) < 3 or parts[2] != "0"))
    except OSError:
        pass
    return units


def _ver():
    """The game version the editor works on: the open unit's, else the one picked."""
    s = bpy.context.scene
    if s.rewr_open_unit:
        return s.get("rewr_open_version", MAIN)
    return s.rewr_version


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _ver_label(v):
    """As the launcher writes them (earlier_date_text): "Jun 18, 1999"."""
    if v == MAIN:
        return "Retail" if _game_exe() == "rewraithed.exe" else "July 14 game"
    if v == LOST:
        return "Lost Levels"
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", v)
    if m and 1 <= int(m.group(2)) <= 12:
        return "%s %d, %s" % (MONTHS[int(m.group(2)) - 1], int(m.group(3)), m.group(1))
    return v


def _mods_dir():
    """Where edits of this version's units go: the mods folder, or a prototype's
    own (proto/<date>/mods, which the game reads before that prototype's maps),
    or the Lost Levels' (lost/mods, read before them)."""
    v = _ver()
    if v == LOST:
        return _lost_dir("mods")
    return _main_mods_dir() if v == MAIN else _proto_dir(v, "mods")


def _layers():
    """--layer arguments: a prototype's maps, then the mods folder (the order
    the game serves them in when that prototype is loaded)."""
    v = _ver()
    if v == MAIN:
        return []
    if v == LOST:
        return ["--layer", _lost_dir(), "--layer", _main_mods_dir()]
    return ["--layer", _proto_dir(v, "areas"), "--layer", _main_mods_dir()]


def _work_dir(*parts):
    return os.path.join(_game_dir(), "editor-work", *parts)


def _unit_work(*parts):
    v = _ver()
    if v == LOST:
        return _work_dir("lost", *parts)
    return _work_dir(*parts) if v == MAIN else _work_dir("proto-" + v, *parts)


def _setup_problem():
    if not _game_dir() or not os.path.isdir(_game_dir()):
        return "Set the game folder (the one with rewraithed.exe) in the add-on's preferences"
    if not _disc_path() or not os.path.isfile(_disc_path()):
        return "Set the disc image (the Retail .bin in <game folder>/disc) in the add-on's preferences"
    if not os.path.isfile(os.path.join(_game_dir(), _game_exe())):
        return "The game folder has no %s (for the disc %s)" % (_game_exe(), os.path.basename(_disc_path()))
    if not _tools_dir() or not os.path.isfile(os.path.join(_tools_dir(), "levelpatch.py")):
        return "Set the editor's leveldump folder in the add-on's preferences"
    return None


class RewraithedPreferences(bpy.types.AddonPreferences):
    bl_idname = _addon_key()

    game_dir: StringProperty(name="Game folder", subtype="DIR_PATH",
                             description="The folder with rewraithed.exe (its mods folder is written); "
                                         "empty in Rewraithed Editor: the one it is in")
    disc_path: StringProperty(name="Disc image", subtype="FILE_PATH",
                              description="The game's disc image; empty: the Retail one in <game folder>/disc "
                                          "(or the July 14 prototype's in proto/1999-07-14)")
    tools_dir: StringProperty(name="Editor tools", subtype="DIR_PATH",
                              description="editor/leveldump in the rewraithed repository; "
                                          "empty: found next to this add-on (or in Rewraithed Editor's folder)")

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "game_dir")
        col.prop(self, "disc_path")
        col.prop(self, "tools_dir")
        problem = _setup_problem()
        col.label(text=problem or "Ready", icon="ERROR" if problem else "CHECKMARK")


# --- running the tools --------------------------------------------------------

def _python():
    exe = sys.executable
    if exe and os.path.basename(exe).lower().startswith("python"):
        return exe
    # older Blender builds: sys.executable is blender itself
    for root, _, files in os.walk(os.path.dirname(bpy.app.binary_path)):
        for f in files:
            if f.lower() in ("python.exe", "python3.exe", "python3"):
                return os.path.join(root, f)
    return "python"


def _log(text, clear=False):
    t = bpy.data.texts.get(LOG_NAME) or bpy.data.texts.new(LOG_NAME)
    if clear:
        t.clear()
    t.write(text if text.endswith("\n") else text + "\n")
    print(text)


def _run(tool, *args):
    """Run editor/leveldump/<tool>.py; returns (exit code, output)."""
    cmd = [_python(), os.path.join(_tools_dir(), tool + ".py")] + [str(a) for a in args]
    _log("> " + " ".join(os.path.basename(c) if i < 2 else c for i, c in enumerate(cmd)))
    flags = 0x08000000 if os.name == "nt" else 0          # CREATE_NO_WINDOW
    r = subprocess.run(cmd, cwd=_tools_dir(), capture_output=True, text=True, creationflags=flags)
    out = (r.stdout or "") + (r.stderr or "")
    _log(out.rstrip() or "(no output)")
    if r.returncode:
        _log("exit code %d" % r.returncode)
    return r.returncode, out


def _problems(out):
    """Lines of a tool's output that need the user's attention."""
    keys = ("CHECK FAILED", "not written", "OVER", "warning", "Traceback", "Error", "error:")
    return [ln.strip() for ln in out.splitlines() if any(k in ln for k in keys)]


# --- the scene ----------------------------------------------------------------

def _col_name(unit, part):
    return "%s %s" % (unit, part)


def _collection(scene, name, parent=None):
    c = bpy.data.collections.get(name)
    if c is None:
        c = bpy.data.collections.new(name)
    parent = parent or scene.collection
    if c.name not in [x.name for x in parent.children]:
        parent.children.link(c)
    return c


def _layer_collection(layer, name):
    def walk(lc):
        if lc.collection.name == name:
            return lc
        for ch in lc.children:
            r = walk(ch)
            if r:
                return r
        return None
    return walk(layer.layer_collection)


def _remove_collection(name):
    c = bpy.data.collections.get(name)
    if c is None:
        return
    for ch_name in [ch.name for ch in c.children]:
        _remove_collection(ch_name)
    for o in list(c.objects):
        bpy.data.objects.remove(o, do_unlink=True)
    bpy.data.collections.remove(c)


def _clear_editor_scene():
    # by name: removing a unit's collection removes its sub-collections too, and a
    # Python reference to one of those would then be dead
    for name in [c.name for c in bpy.data.collections if c.get("rewraithed")]:
        _remove_collection(name)
    for _ in range(3):
        bpy.data.orphans_purge(do_local_ids=True, do_linked_ids=True, do_recursive=True)


def _import_obj(path, collection, context, keep_names=False):
    lc = _layer_collection(context.view_layer, collection.name)
    context.view_layer.active_layer_collection = lc
    before = set(bpy.data.objects)
    bpy.ops.wm.obj_import(filepath=path, forward_axis="Y", up_axis="Z")
    new = [o for o in bpy.data.objects if o not in before]
    for o in new:
        for c in list(o.users_collection):
            if c != collection:
                c.objects.unlink(o)
        if o.name not in collection.objects:
            collection.objects.link(o)
        if keep_names:
            # the material and spectral files use the same object names, so
            # Blender gives the second set a ".001": remember the file's name
            o["rewr_name"] = re.sub(r"\.\d{3}$", "", o.name)
    return new


def _fingerprint(objects):
    h = hashlib.sha1()
    for o in sorted(objects, key=lambda o: o.name):
        h.update(o.name.encode())
        if o.type == "MESH":
            me = o.data
            h.update(str(len(me.vertices)).encode() + str(len(me.polygons)).encode())
            for v in me.vertices:
                co = o.matrix_world @ v.co
                h.update(("%.4f %.4f %.4f;" % tuple(co)).encode())
            for a in me.color_attributes:
                for d in a.data:
                    h.update(("%.3f %.3f %.3f;" % tuple(d.color[:3])).encode())
    return h.hexdigest()


def _export_obj(path, objects, context, materials, collection=None):
    if context.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    lc = _layer_collection(context.view_layer, collection.name) if collection else None
    was_hidden = lc.hide_viewport if lc else False
    if lc:
        lc.hide_viewport = False
    for o in context.view_layer.objects:
        o.select_set(False)
    hidden = []
    for o in objects:
        if o.hide_get():
            o.hide_set(False)
            hidden.append(o)
        o.select_set(True)
    if objects:
        context.view_layer.objects.active = objects[0]
    # write the names the tools know (see _import_obj)
    renamed = []
    for o in objects:
        want = o.get("rewr_name")
        if want and o.name != want:
            other = bpy.data.objects.get(want)
            if other is not None:
                old = other.name
                other.name = want + "~"
                renamed.append((other, old))
            renamed.append((o, o.name))
            o.name = want
    bpy.ops.wm.obj_export(filepath=path, forward_axis="Y", up_axis="Z", export_selected_objects=True,
                          apply_modifiers=True, export_colors=True, export_uv=True, export_normals=False,
                          export_materials=materials, path_mode="ABSOLUTE",
                          export_triangulated_mesh=True)
    for o, old in renamed:
        o.name = old + "~~"
    for o, old in renamed:
        o.name = old
    for o in hidden:
        o.hide_set(True)
    if lc:
        lc.hide_viewport = was_hidden


def _game_look(material):
    """Draw a material the way the game does: texture times vertex colour
    (128 = unchanged, so times 2), unlit, sharp texels, palette colour 0 clear.
    Only the node setup changes; the material's name, which the tools read, stays."""
    material.use_nodes = True
    nt = material.node_tree
    img = next((n.image for n in nt.nodes if n.type == "TEX_IMAGE" and n.image), None)
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (900, 0)
    vcol = nt.nodes.new("ShaderNodeVertexColor")      # the mesh's active colour attribute
    vcol.location = (-300, -250)
    lit = nt.nodes.new("ShaderNodeMix")
    lit.data_type = "RGBA"
    lit.blend_type = "MULTIPLY"
    lit.inputs[0].default_value = 1.0
    lit.location = (100, 0)
    twice = nt.nodes.new("ShaderNodeMix")
    twice.data_type = "RGBA"
    twice.blend_type = "MULTIPLY"
    twice.inputs[0].default_value = 1.0
    twice.inputs[7].default_value = (2.0, 2.0, 2.0, 1.0)
    twice.location = (300, 0)
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.location = (500, 0)
    nt.links.new(lit.outputs[2], twice.inputs[6])
    nt.links.new(twice.outputs[2], emit.inputs["Color"])
    nt.links.new(vcol.outputs["Color"], lit.inputs[7])
    if img is not None:
        tex = nt.nodes.new("ShaderNodeTexImage")
        tex.image = img
        tex.interpolation = "Closest"
        tex.location = (-300, 100)
        nt.links.new(tex.outputs["Color"], lit.inputs[6])
        clear = nt.nodes.new("ShaderNodeBsdfTransparent")
        clear.location = (500, 150)
        mix = nt.nodes.new("ShaderNodeMixShader")
        mix.location = (700, 0)
        nt.links.new(tex.outputs["Alpha"], mix.inputs[0])
        nt.links.new(clear.outputs[0], mix.inputs[1])
        nt.links.new(emit.outputs[0], mix.inputs[2])
        nt.links.new(mix.outputs[0], out.inputs["Surface"])
        if hasattr(material, "surface_render_method"):
            material.surface_render_method = "DITHERED"
        else:
            material.blend_method = "CLIP"
    else:
        lit.inputs[6].default_value = (1.0, 1.0, 1.0, 1.0)
        nt.links.new(emit.outputs[0], out.inputs["Surface"])
    material.use_backface_culling = False


def _show_textured(context, objects):
    """Material preview in every 3D view, colours as they are, and the view on the unit."""
    scene = context.scene
    try:
        scene.view_settings.view_transform = "Standard"   # the default (AgX/Filmic) washes colours out
        scene.view_settings.look = "None"
    except TypeError:
        pass
    screen = context.screen
    if screen is None:
        return
    for area in screen.areas:
        if area.type != "VIEW_3D":
            continue
        space = area.spaces.active
        space.shading.type = "MATERIAL"
        space.clip_end = max(space.clip_end, 2000.0)      # a unit is a few hundred metres across
        region = next((r for r in area.regions if r.type == "WINDOW"), None)
        if region is not None and objects:
            for o in context.view_layer.objects:
                o.select_set(False)
            for o in objects:
                if o.visible_get():
                    o.select_set(True)
            with context.temp_override(area=area, region=region):
                bpy.ops.view3d.view_selected()
            for o in objects:
                o.select_set(False)


def _set_realm(scene, realm):
    unit = scene.rewr_open_unit
    for part, show in (("material", realm == "MATERIAL"), ("spectral", realm == "SPECTRAL")):
        lc = _layer_collection(bpy.context.view_layer, _col_name(unit, part))
        if lc:
            lc.hide_viewport = not show
            lc.collection.hide_render = not show


def _realm_update(self, context):
    _set_realm(context.scene, self.rewr_realm)


# --- the object library ---------------------------------------------------------

_CATALOG = {"path": None, "mtime": None, "data": {"types": {}, "units": []}}


def _catalog_path():
    return _work_dir("catalog.json")


def _load_catalog(rebuild=False):
    """Every object type in the game (objcatalog.py), built once into the work
    folder; fills the library list."""
    path = _catalog_path()
    if rebuild or not os.path.isfile(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _run("objcatalog", "--disc", _disc_path(), "--mods", _main_mods_dir(), "--out", path)
    if not _read_catalog():
        return _CATALOG["data"]
    _fill_library(bpy.context.scene)
    return _CATALOG["data"]


def _read_catalog():
    path = _catalog_path()
    if not os.path.isfile(path):
        return False
    mtime = os.path.getmtime(path)
    if _CATALOG["path"] != path or _CATALOG["mtime"] != mtime:
        with open(path) as f:
            _CATALOG.update(path=path, mtime=mtime, data=json.load(f))
    return True


def _types():
    if _CATALOG["path"] is None and _game_dir():
        try:
            _read_catalog()            # e.g. after reopening a saved .blend
        except (OSError, ValueError):
            pass
    return _CATALOG["data"].get("types", {})


def _kind(typ):
    if typ in MARKERS:
        return "marker"
    e = _types().get(typ)
    return e["kind"] if e else "object"


def _fill_library(scene):
    order = {k: i for i, (k, _, _, _) in enumerate(KINDS)}
    lib = scene.rewr_library
    lib.clear()
    for typ, e in sorted(_types().items(), key=lambda kv: (order.get(kv[1]["kind"], 9), kv[0])):
        it = lib.add()
        it.name = typ
        it.kind = e["kind"]
        it.count = e["count"]
    scene.rewr_library_index = min(scene.rewr_library_index, max(len(lib) - 1, 0))
    _fill_units(scene)


def _fill_units(scene):
    """The unit box's list: the units of the version picked."""
    units = scene.rewr_units
    units.clear()
    v = scene.rewr_version
    if v == MAIN:
        names = _CATALOG["data"].get("units", [])
    elif v == LOST:
        names = _lost_units()
    else:
        names = [u for u, _ in _proto_units(v)]
    for u in sorted(set(names), key=_natural):
        units.add().name = u
    have = {u.name for u in units}
    if have and scene.rewr_unit not in have:
        start = [u for u, ok in _proto_units(v) if ok] if v not in (MAIN, LOST) else []
        scene.rewr_unit = next((u for u in ("under1", "city9") if u in have), (start or sorted(have, key=_natural))[0])


_VERSION_ITEMS = []      # kept alive: Blender doesn't copy dynamic enum items


def _version_items(self, context):
    items = [(MAIN, _ver_label(MAIN), "The port's own game (its disc in the game folder's disc folder)")]
    for d in _proto_versions():
        items.append((d, _ver_label(d), "The maps of the %s prototype, as the launcher extracted them "
                                       "(proto/%s/areas)" % (_ver_label(d), d)))
    if _lost_ready():
        items.append((LOST, _ver_label(LOST), "The areas Soul Reaver 1 & 2 Remastered brings back, as the "
                                              "launcher's Load Lost Levels converted them (lost)"))
    _VERSION_ITEMS[:] = items
    return _VERSION_ITEMS


def _version_update(self, context):
    _fill_units(context.scene)


def _natural(name):
    """city2 before city10"""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


# --- thumbnails -------------------------------------------------------------------

_PREVIEWS = {"coll": None}
THUMB = 128


def _previews():
    if _PREVIEWS["coll"] is None:
        _PREVIEWS["coll"] = bpy.utils.previews.new()
    return _PREVIEWS["coll"]


def _render_thumb(verts, faces, colour, size=THUMB):
    """The model seen from the front right and a little above, flat shaded:
    RGBA floats, bottom row first (as Blender's previews want them)."""
    import numpy as np
    V = np.asarray(verts, dtype=np.float64)
    F = np.asarray(faces, dtype=np.int64)
    a, e = math.radians(-35), math.radians(18)
    x = V[:, 0] * math.cos(a) - V[:, 1] * math.sin(a)
    y = V[:, 0] * math.sin(a) + V[:, 1] * math.cos(a)
    sy = V[:, 2] * math.cos(e) + y * math.sin(e)
    depth = y * math.cos(e) - V[:, 2] * math.sin(e)          # the camera is at -Y: smaller is nearer
    span = max(x.max() - x.min(), sy.max() - sy.min(), 1e-6)
    k = (size * 0.9) / span
    px = (x - (x.max() + x.min()) / 2) * k + size / 2
    py = (sy - (sy.max() + sy.min()) / 2) * k + size / 2
    P = np.stack([px, py, depth], axis=1)
    img = np.zeros((size, size, 4))
    zbuf = np.full((size, size), np.inf)
    light = np.array([0.4, -0.75, 0.55])
    light /= np.linalg.norm(light)
    view = np.stack([x, y, V[:, 2]], axis=1)
    for f in F:
        p0, p1, p2 = P[f[0]], P[f[1]], P[f[2]]
        n = np.cross(view[f[1]] - view[f[0]], view[f[2]] - view[f[0]])
        ln = np.linalg.norm(n)
        d = (p1[1] - p2[1]) * (p0[0] - p2[0]) + (p2[0] - p1[0]) * (p0[1] - p2[1])
        if ln == 0 or abs(d) < 1e-9:
            continue
        shade = 0.35 + 0.65 * abs(float(np.dot(n / ln, light)))
        x0 = int(max(0, math.floor(min(p0[0], p1[0], p2[0]))))
        x1 = int(min(size - 1, math.ceil(max(p0[0], p1[0], p2[0]))))
        y0 = int(max(0, math.floor(min(p0[1], p1[1], p2[1]))))
        y1 = int(min(size - 1, math.ceil(max(p0[1], p1[1], p2[1]))))
        if x1 < x0 or y1 < y0:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        w0 = ((p1[1] - p2[1]) * (gx - p2[0]) + (p2[0] - p1[0]) * (gy - p2[1])) / d
        w1 = ((p2[1] - p0[1]) * (gx - p2[0]) + (p0[0] - p2[0]) * (gy - p2[1])) / d
        w2 = 1 - w0 - w1
        inside = (w0 >= -1e-6) & (w1 >= -1e-6) & (w2 >= -1e-6)
        z = w0 * p0[2] + w1 * p1[2] + w2 * p2[2]
        sub = zbuf[y0:y1 + 1, x0:x1 + 1]
        win = inside & (z < sub)
        sub[win] = z[win]
        img[y0:y1 + 1, x0:x1 + 1][win] = (colour[0] * shade, colour[1] * shade, colour[2] * shade, 1.0)
    return img.ravel()


def _model_preview(typ):
    """icon_id of the type's thumbnail, or 0 if it has no model to show."""
    key = "model " + typ
    pc = _previews()
    if key in pc:
        return pc[key].icon_id
    m = (_types().get(typ) or {}).get("model")
    if not m or len(m["faces"]) < 2:
        return 0
    try:
        pixels = _render_thumb(m["verts"], m["faces"], _type_colour(typ))
    except Exception as ex:                # never break the panel over a thumbnail
        print("rewraithed: no thumbnail for %s: %s" % (typ, ex))
        return 0
    pv = pc.new(key)
    pv.image_size = (THUMB, THUMB)
    pv.image_pixels_float = pixels
    return pv.icon_id


def _play_icon():
    """A green play triangle for the Play button."""
    pc = _previews()
    if "play" not in pc:
        n = 32
        px = []
        for y in range(n):
            for x in range(n):
                inside = 7 <= x <= 26 and abs(y - 15.5) <= (26 - x) * 0.6
                px += (0.2, 0.85, 0.3, 1.0) if inside else (0.0, 0.0, 0.0, 0.0)
        pv = pc.new("play")
        pv.image_size = (n, n)
        pv.image_pixels_float = px
    return pc["play"].icon_id


def _type_colour(typ):
    """Raziel green, effects white, markers grey; every other type its own colour."""
    kind = _kind(typ)
    if kind in ("start", "effect", "marker"):
        return KIND_COLOUR[kind]
    import colorsys
    import zlib
    h = zlib.crc32(typ.encode())
    hue = (h % 1000) / 1000.0
    if 0.22 < hue < 0.42:          # keep clear of Raziel's green
        hue = 0.42 + (hue - 0.22) * 1.5
    return colorsys.hsv_to_rgb(hue % 1.0, 0.55 + (h >> 10) % 30 / 100.0, 0.95)


def _type_material(typ):
    kind = _kind(typ)
    name = "rewr %s" % (kind if kind in ("start", "effect", "marker") else typ)
    m = bpy.data.materials.get(name)
    if m is None:
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        bsdf = next((n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
        col = tuple(_type_colour(typ)) + (1.0,)
        if bsdf is not None:
            bsdf.inputs["Base Color"].default_value = col
            bsdf.inputs["Roughness"].default_value = 0.8
            # a little glow, so dark corners don't hide them
            if "Emission Color" in bsdf.inputs:
                bsdf.inputs["Emission Color"].default_value = col
                bsdf.inputs["Emission Strength"].default_value = 0.25
        m.diffuse_color = col
    return m


def _type_mesh(typ):
    """The type's model (its first model in its rest pose), with a pointer on the
    ground in front of it; a small diamond for things with nothing to see."""
    name = "rewr model %s" % typ
    me = bpy.data.meshes.get(name)
    if me is not None:
        return me
    kind = _kind(typ)
    e = _types().get(typ) or {}
    m = e.get("model")
    verts, faces = [], []
    if m and len(m["faces"]) >= 2:
        verts = [(x * SCALE, y * SCALE, z * SCALE) for x, y, z in m["verts"]]
        faces = [tuple(f) for f in m["faces"]]
        front = min(0.0, min(v[1] for v in verts))
        size = 1.0
    else:
        r, h = (0.12, 0.12) if kind == "marker" else (0.25, 0.3)
        verts = [(r, 0, h), (-r, 0, h), (0, r, h), (0, -r, h), (0, 0, h + r), (0, 0, h - r)]
        faces = [(0, 2, 4), (2, 1, 4), (1, 3, 4), (3, 0, 4), (2, 0, 5), (1, 2, 5), (3, 1, 5), (0, 3, 5)]
        front = -r
        size = 0.5 if kind == "marker" else 1.0
    # models face -Y: the pointer shows where the object looks
    b = len(verts)
    verts += [(0, front - 0.7 * size, 0.02), (-0.25 * size, front - 0.15 * size, 0.02),
              (0.25 * size, front - 0.15 * size, 0.02)]
    faces.append((b, b + 2, b + 1))
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    me.materials.append(_type_material(typ))
    return me


def _make_intro(collection, typ, uid, pos, yaw):
    o = bpy.data.objects.new(typ, _type_mesh(typ))
    collection.objects.link(o)
    o.location = pos
    o.rotation_euler = (0.0, 0.0, yaw)
    o["rewr_type"] = typ
    o["rewr_uid"] = uid
    o["rewr_pos"] = tuple(pos)
    o.lock_rotation = (True, True, False)       # the game keeps their tilt; turn them around Z
    o.lock_scale = (True, True, True)
    o.show_name = False          # _draw_labels draws a clearer one
    o.color = tuple(_type_colour(typ)) + (1.0,)
    return o


def _read_intros_obj(path):
    """[(UniqueID, type, position, yaw)] from leveldump's intros OBJ: each arrow's
    first vertex is the position, its second the tip (rotation 0 points along +Y)."""
    objs, cur = [], None
    with open(path) as f:
        for line in f:
            if line.startswith("o "):
                cur = [line[2:].strip(), []]
                objs.append(cur)
            elif line.startswith("v ") and cur is not None and len(cur[1]) < 2:
                cur[1].append(tuple(float(v) for v in line.split()[1:4]))
    out = []
    for name, v in objs:
        m = INTRO.match(name)
        if m and len(v) == 2:
            dx, dy = v[1][0] - v[0][0], v[1][1] - v[0][1]
            # types are matched without case ("Hunter" in one unit, "hunter" in another)
            out.append((int(m.group(1)), m.group(2).lower(), v[0], math.atan2(-dx, dy)))
    return out


def _write_intros_obj(path, objects):
    """The objects as levelpatch.py reads intros: "intro_<UniqueID>_<type>" for the
    unit's own (a copy of one gets a ".001": a new intro copied from it, which
    keeps the original's settings), "intro_new_<type>" for one from the library."""
    keep = {}
    for o in objects:
        uid = int(o.get("rewr_uid", 0))
        if uid:
            orig = Vector(o.get("rewr_pos", (0, 0, 0)))
            d = (o.matrix_world.translation - orig).length
            if uid not in keep or d < keep[uid][0]:
                keep[uid] = (d, o)
    dups = {}
    lines = ["# intros written by the rewraithed Blender add-on"]
    for o in objects:
        typ = o["rewr_type"]
        uid = int(o.get("rewr_uid", 0))
        if uid and keep[uid][1] is o:
            name = "intro_%d_%s" % (uid, typ)
        elif uid:
            dups[uid] = dups.get(uid, 0) + 1
            name = "intro_%d_%s.%03d" % (uid, typ, dups[uid])
        else:
            name = "intro_new_%s" % typ
        p = o.matrix_world.translation
        a = o.matrix_world.to_euler("XYZ").z
        tip = p + Vector((-math.sin(a), math.cos(a), 0.0)) * 0.6
        lines += ["o " + name, "v %.4f %.4f %.4f" % tuple(p), "v %.4f %.4f %.4f" % tuple(tip)]
    with open(path, "w", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def _drop_to_floor(context, o):
    """Put the object on the visible terrain under it; False if there is none."""
    origin = o.matrix_world.translation + Vector((0, 0, 0.5))
    best = None
    for t in context.view_layer.objects:
        if not t.get("rewr_terrain") or t.type != "MESH" or not t.visible_get():
            continue
        inv = t.matrix_world.inverted()
        lo = inv @ origin
        ld = (inv.to_3x3() @ Vector((0, 0, -1))).normalized()
        hit, loc, _, _ = t.ray_cast(lo, ld, distance=500.0)
        if hit:
            z = (t.matrix_world @ loc).z
            if best is None or z > best:
                best = z
    if best is None:
        return False
    o.location.z = best
    return True


def _apply_snap(context):
    s = context.scene
    ts = s.tool_settings
    if s.rewr_snap == "OFF":
        ts.use_snap = False
    elif s.rewr_snap == "GRID":
        ts.use_snap = True
        ts.snap_elements = {"INCREMENT"}
        ts.use_snap_grid_absolute = True
        ts.use_snap_translate = ts.use_snap_rotate = True
        ts.snap_angle_increment_3d = math.radians(15)
    else:
        ts.use_snap = True
        ts.snap_elements = {"FACE_PROJECT"}
        ts.use_snap_align_rotation = False
        ts.use_snap_translate = True
    screen = context.screen
    for area in (screen.areas if screen else []):
        if area.type == "VIEW_3D":
            ov = area.spaces.active.overlay
            ov.grid_scale = s.rewr_grid
            ov.grid_subdivisions = 1


def _snap_update(self, context):
    _apply_snap(context)


# --- labels -----------------------------------------------------------------------

LABEL_NEAR, LABEL_FAR = 30.0, 60.0        # metres from the view: full, then fading out
_LABELS = {"handle": None}
_KEYMAPS = []


def _redraw_views(self=None, context=None):
    for w in bpy.context.window_manager.windows:
        for a in w.screen.areas:
            if a.type == "VIEW_3D":
                a.tag_redraw()


def _draw_labels():
    """A dark box with the type's name above each object, framed in its colour
    (orange when selected). Far ones fade out; markers only show when selected."""
    import blf
    import gpu
    from bpy_extras.view3d_utils import location_3d_to_region_2d
    from gpu_extras.batch import batch_for_shader
    ctx = bpy.context
    s = ctx.scene
    if s is None or not s.rewr_open_unit or not s.rewr_labels:
        return
    col = bpy.data.collections.get(_col_name(s.rewr_open_unit, "objects"))
    region, rv3d = ctx.region, ctx.region_data
    if col is None or region is None or rv3d is None:
        return
    eye = rv3d.view_matrix.inverted().translation
    ui = ctx.preferences.system.ui_scale
    font = 0
    blf.size(font, 12 * ui)
    _, text_h = blf.dimensions(font, "Mg")
    pad = 4 * ui
    items = []
    for o in col.objects:
        typ = o.get("rewr_type")
        if not typ or not o.visible_get():
            continue
        sel = o.select_get()
        if _kind(typ) == "marker" and not sel:
            continue
        top = max(v[2] for v in o.bound_box) + 0.2
        at = o.matrix_world @ Vector((0.0, 0.0, top))
        dist = (at - eye).length if rv3d.is_perspective else 0.0
        if dist > LABEL_FAR and not sel:
            continue
        p = location_3d_to_region_2d(region, rv3d, at)
        if p is None:
            continue
        alpha = 1.0 if sel or dist <= LABEL_NEAR else 1.0 - (dist - LABEL_NEAR) / (LABEL_FAR - LABEL_NEAR)
        items.append((sel, -dist, typ, p, alpha))
    if not items:
        return
    items.sort(key=lambda t: (t[0], t[1]))        # far ones first, selected on top
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    for sel, _, typ, p, alpha in items:
        w, _ = blf.dimensions(font, typ)
        x0, x1 = p.x - w / 2 - pad, p.x + w / 2 + pad
        y0, y1 = p.y, p.y + text_h + 2 * pad
        quad = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        shader.bind()
        shader.uniform_float("color", (0.04, 0.04, 0.05, 0.8 * alpha))
        batch_for_shader(shader, "TRIS", {"pos": quad}, indices=((0, 1, 2), (2, 3, 0))).draw(shader)
        edge = (1.0, 0.55, 0.1) if sel else tuple(_type_colour(typ))
        shader.uniform_float("color", edge + (alpha,))
        batch_for_shader(shader, "LINE_STRIP", {"pos": quad + [quad[0]]}).draw(shader)
        blf.position(font, x0 + pad, y0 + pad + text_h * 0.15, 0)
        blf.color(font, 1.0, 1.0, 1.0, alpha)
        blf.draw(font, typ)
    gpu.state.blend_set("NONE")


def _state_hash(scene):
    """A hash of the open unit as it is in the scene: its realms' meshes (positions,
    triangles, colours, UVs, materials) and its objects (type, place, turn)."""
    import array
    unit = scene.rewr_open_unit
    h = hashlib.sha1()
    for part in ("material", "spectral", "objects"):
        col = bpy.data.collections.get(_col_name(unit, part))
        if col is None:
            continue
        for o in sorted(col.all_objects, key=lambda o: o.name):
            h.update(o.name.encode())
            h.update(str(o.get("rewr_type", "")).encode())
            for row in o.matrix_world:
                h.update(array.array("f", row).tobytes())
            if o.type != "MESH":
                continue
            if o.mode == "EDIT":
                o.update_from_editmode()
            me = o.data
            for seq, attr, n in ((me.vertices, "co", 3), (me.loops, "vertex_index", 1),
                                 (me.polygons, "material_index", 1)):
                buf = array.array("i" if attr != "co" else "f", [0]) * (len(seq) * n)
                seq.foreach_get(attr, buf)
                h.update(buf.tobytes())
            for a in me.color_attributes:
                buf = array.array("f", [0.0]) * (len(a.data) * 4)
                a.data.foreach_get("color", buf)
                h.update(buf.tobytes())
            for uv in me.uv_layers:
                buf = array.array("f", [0.0]) * (len(uv.data) * 2)
                uv.data.foreach_get("uv", buf)
                h.update(buf.tobytes())
    return h.hexdigest()


# whether the open unit differs from how it was opened (or last saved): the
# scene's edits are hashed a moment after they stop, so dragging stays smooth
_CHANGED = {"unit": None, "changed": False}


def _unit_changed(scene):
    return bool(scene.rewr_open_unit) and _CHANGED["unit"] == scene.rewr_open_unit and _CHANGED["changed"]


def _recheck_changes():
    scene = bpy.context.scene
    if scene is None or not scene.rewr_open_unit:
        _CHANGED.update(unit=None, changed=False)
        return None
    try:
        changed = _state_hash(scene) != scene.get("rewr_fp_open")
    except (ReferenceError, RuntimeError):
        return None
    if changed != _CHANGED["changed"] or _CHANGED["unit"] != scene.rewr_open_unit:
        _CHANGED.update(unit=scene.rewr_open_unit, changed=changed)
        _redraw_views()
    return None


def _mark_opened(scene):
    """What was just opened (or saved and opened again) is the unchanged state."""
    scene["rewr_fp_open"] = _state_hash(scene)
    _CHANGED.update(unit=scene.rewr_open_unit, changed=False)


@persistent
def _on_edit(scene=None, *_):
    if bpy.app.timers.is_registered(_recheck_changes):
        bpy.app.timers.unregister(_recheck_changes)
    bpy.app.timers.register(_recheck_changes, first_interval=0.3)


def open_unit(context, unit, version=None):
    """Export `unit` (as it is now in the game: the mods folder's copy if
    there) and load it into the scene. Returns (ok, message)."""
    scene = context.scene
    unit = unit.strip().lower()
    old_version = scene.get("rewr_open_version", MAIN)
    scene["rewr_open_version"] = version = scene.rewr_version if version is None else version
    out_dir = _unit_work(unit)
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)
    code, out = _run("leveldump", "--disc", _disc_path(), "--mods", _mods_dir(), *_layers(), unit, "--obj", out_dir)
    if code or not os.path.isfile(os.path.join(out_dir, unit + "_material.obj")):
        scene["rewr_open_version"] = old_version
        return False, "Could not open %s (see the %s text)" % (unit, LOG_NAME)

    _load_catalog()
    _clear_editor_scene()
    root = _collection(scene, "Rewraithed: " + unit)
    root["rewraithed"] = True
    cols = {}
    for part in ("material", "spectral", "objects"):
        c = _collection(scene, _col_name(unit, part), root)
        c["rewraithed"] = True
        cols[part] = c
    terrain = _import_obj(os.path.join(out_dir, unit + "_material.obj"), cols["material"], context, True)
    terrain += _import_obj(os.path.join(out_dir, unit + "_spectral.obj"), cols["spectral"], context, True)
    terrain_mats = set()
    for o in terrain:
        o["rewr_terrain"] = True
        terrain_mats.update(s.material for s in o.material_slots if s.material)
    for m in terrain_mats:
        _game_look(m)

    intros = []
    path = os.path.join(out_dir, unit + "_intros.obj")
    if os.path.isfile(path):
        intros = _read_intros_obj(path)
    for uid, typ, pos, yaw in intros:
        _make_intro(cols["objects"], typ, uid, pos, yaw)

    scene.rewr_open_unit = unit
    scene["rewr_unit_types"] = ",".join(sorted({typ for _, typ, _, _ in intros}))
    scene["rewr_fp_material"] = _fingerprint(cols["material"].objects)
    scene["rewr_fp_spectral"] = _fingerprint(cols["spectral"].objects)
    _set_realm(scene, scene.rewr_realm)
    _apply_snap(context)
    _show_textured(context, list(cols["material"].objects))
    _PAGE_PIXELS.clear()
    _fill_textures(scene)
    if _read_texcat() and not len(scene.rewr_game_textures):
        _fill_game_textures(scene)
    _mark_opened(scene)
    in_mods = os.path.isfile(os.path.join(_mods_dir(), *_level_path(unit).split("\\")))
    return True, "Opened %s, %s (%s)" % (unit, _ver_label(version),
                                         "your edited version" if in_mods else "as the game has it")


def _level_path(unit, ext="drm"):
    area = re.match(r"[a-z]+", unit).group(0)
    return "kain2\\area\\%s\\bin\\%s.%s" % (area, unit, ext)


# --- operators ----------------------------------------------------------------

class _ToolOperator:
    def _ready(self):
        problem = _setup_problem()
        if problem:
            self.report({"ERROR"}, problem)
            return False
        return True


class REWR_OT_open_unit(_ToolOperator, bpy.types.Operator):
    """Load a unit into Blender: its edited version from the mods folder if there is one,
    else the disc's. Replaces what the editor loaded before (unsaved Blender edits are lost)"""
    bl_idname = "rewraithed.open_unit"
    bl_label = "Open unit"
    bl_options = {"UNDO"}        # Ctrl+Z must not step back past unrecorded changes

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        unit = context.scene.rewr_unit.strip().lower()
        if not re.fullmatch(r"[a-z]+[0-9]+", unit):
            self.report({"ERROR"}, "A unit name is letters then a number, e.g. city9")
            return {"CANCELLED"}
        _log("Opening %s" % unit, clear=True)
        ok, msg = open_unit(context, unit)
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


def _version_of_file(path):
    """(version, unit) of a unit's .drm in the game folder, by where it is:
    mods (MAIN), proto/<date>/mods or proto/<date>/areas, lost (LOST); else None."""
    name = os.path.splitext(os.path.basename(path))[0].lower()
    if not re.fullmatch(r"[a-z]+[0-9]+", name):
        return None
    try:
        rel = os.path.relpath(os.path.abspath(path), os.path.abspath(_game_dir()))
    except ValueError:            # another drive
        return None
    parts = [p.lower() for p in rel.split(os.sep)]
    if parts[0] == "mods":
        return MAIN, name
    if parts[0] == "lost" and _lost_ready():
        return LOST, name
    if len(parts) > 3 and parts[0] == "proto" and parts[2] in ("mods", "areas") \
            and parts[1] in _proto_versions():
        return parts[1], name
    return None


class REWR_OT_open_file(_ToolOperator, bpy.types.Operator):
    """Open a unit's .drm from the game folder: an edited one in a mods folder (mods,
    proto/<date>/mods, lost/mods) or a prototype's map. Its game version comes from where it is"""
    bl_idname = "rewraithed.open_file"
    bl_label = "Open File"
    bl_options = {"UNDO"}        # Ctrl+Z must not step back past unrecorded changes

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    filter_glob: StringProperty(default="*.drm", options={"HIDDEN"})

    def invoke(self, context, event):
        if not self._ready():
            return {"CANCELLED"}
        start = _mods_dir()
        self.filepath = (start if os.path.isdir(start) else _game_dir()) + os.sep
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        found = _version_of_file(self.filepath)
        if found is None:
            self.report({"ERROR"}, "Pick a unit's .drm in the game folder: mods, proto/<date>/mods, "
                                   "proto/<date>/areas or lost")
            return {"CANCELLED"}
        version, unit = found
        s = context.scene
        s.rewr_version = version          # refills the unit list
        s.rewr_unit = unit
        _log("Opening %s (%s)" % (self.filepath, _ver_label(version)), clear=True)
        ok, msg = open_unit(context, unit, version)
        if ok:
            # the game (and so the editor) takes a mods folder's copy before a prototype's map
            used = os.path.join(_mods_dir(), *_level_path(unit).split("\\"))
            if os.path.isfile(used) and os.path.normcase(os.path.abspath(used)) != \
                    os.path.normcase(os.path.abspath(self.filepath)):
                self.report({"WARNING"}, "%s; it has an edited copy in %s, which is what opened "
                                         "(Back to the original removes it)" % (msg, used))
                return {"FINISHED"}
        self.report({"INFO"} if ok else {"ERROR"}, msg)
        return {"FINISHED"} if ok else {"CANCELLED"}


# --- textures: the palette and the brush ----------------------------------------------
#
# A face's texture is its material (tex_<tpage>_<clut>: one 256x256 texture page
# with its colour table) and its UVs (u / 256, 1 - v / 256 in that page). Save
# writes whatever the faces have (levelpatch rebuilds the unit when a face's
# material or UVs changed). A texture here is a material and the rectangle of the
# page a face uses; the brush lays it over each face it paints, flat on the
# face's plane, filling the rectangle once (a quad's two triangles together).

PAGE = 256
TEX_ICON = 32


def _terrain_meshes(scene):
    """The material realm's terrain objects (their textures are the unit's)."""
    col = bpy.data.collections.get(_col_name(scene.rewr_open_unit, "material")) if scene.rewr_open_unit else None
    return [o for o in col.all_objects if o.type == "MESH"] if col else []


GAME_PREFIX = "game_"      # a material for a texture of the game's catalog (a picture of its own)


def _page_image(material):
    """The picture of a texture material (a unit's page, or a catalog texture), else None."""
    if material is None or not material.name.startswith(("tex_", GAME_PREFIX)) or not material.node_tree:
        return None
    return next((n.image for n in material.node_tree.nodes if n.type == "TEX_IMAGE" and n.image), None)


def _texel_scale(material_name):
    """(x, y): UV 1.0 in texels. A page's UV is texel / 256; a picture's spans its
    first to its last texel (levelpatch places it so)."""
    m = bpy.data.materials.get(material_name)
    if m is not None and m.name.startswith(GAME_PREFIX):
        img = _page_image(m)
        if img is not None and img.size[0] > 1:
            return img.size[0] - 1, img.size[1] - 1
    return PAGE, PAGE


def _face_rect(me, uv, poly, scale=(PAGE, PAGE)):
    """The texels a face's UVs span: (u0, v0, u1, v1), v from the picture's top."""
    sx, sy = scale
    us, vs = [], []
    for li in poly.loop_indices:
        u, v = uv.data[li].uv
        us.append(max(0, min(sx, int(round(u * sx)))))
        vs.append(max(0, min(sy, int(round((1.0 - v) * sy)))))
    return min(us), min(vs), max(us), max(vs)


def _uv_box(material_name, rect):
    """(u at left, u at right, v at bottom, v at top) in Blender's UVs, for a texel rectangle."""
    sx, sy = _texel_scale(material_name)
    u0, v0, u1, v1 = rect
    return u0 / sx, u1 / sx, 1.0 - v1 / sy, 1.0 - v0 / sy


def _tex_key(material_name, rect):
    return "%s %d %d %d %d" % ((material_name,) + tuple(rect))


def _fill_textures(scene):
    """The palette: every texture the unit's faces use, the most used first."""
    count, first = {}, {}
    for o in _terrain_meshes(scene):
        me = o.data
        uv = me.uv_layers.active
        if uv is None:
            continue
        slots = o.material_slots
        for poly in me.polygons:
            m = slots[poly.material_index].material if poly.material_index < len(slots) else None
            if _page_image(m) is None:
                continue
            r = _face_rect(me, uv, poly, _texel_scale(m.name))
            if r[2] - r[0] < 2 or r[3] - r[1] < 2:      # a sliver of a texture, not one to paint with
                continue
            k = _tex_key(m.name, r)
            count[k] = count.get(k, 0) + 1
            first.setdefault(k, (m.name, r))
    keep = scene.rewr_textures[scene.rewr_texture_index].name if \
        0 <= scene.rewr_texture_index < len(scene.rewr_textures) else None
    scene.rewr_textures.clear()
    for k in sorted(count, key=lambda k: (-count[k], k)):
        it = scene.rewr_textures.add()
        it.name = k
        it.material, it.rect = first[k]
        it.count = count[k]
    names = [it.name for it in scene.rewr_textures]
    scene.rewr_texture_index = names.index(keep) if keep in names else 0


def _add_texture(scene, material_name, rect):
    """The palette entry for that texture (added if new): its index."""
    k = _tex_key(material_name, rect)
    for i, it in enumerate(scene.rewr_textures):
        if it.name == k:
            return i
    it = scene.rewr_textures.add()
    it.name = k
    it.material, it.rect, it.count = material_name, rect, 0
    return len(scene.rewr_textures) - 1


_PAGE_PIXELS = {}


def _texture_icon(material_name, rect):
    """icon_id of a texture's picture (its rectangle of the page), 0 if none."""
    key = "tex " + _tex_key(material_name, rect)
    pc = _previews()
    if key in pc:
        return pc[key].icon_id
    img = _page_image(bpy.data.materials.get(material_name))
    if img is None or img.size[0] == 0:
        return 0
    if material_name.startswith(GAME_PREFIX) and img.filepath:
        return pc.load(key, bpy.path.abspath(img.filepath), "IMAGE").icon_id
    import array
    w, h = img.size
    px = _PAGE_PIXELS.get(img.name)
    if px is None or len(px) != w * h * 4:
        px = array.array("f", [0.0]) * (w * h * 4)
        img.pixels.foreach_get(px)
        _PAGE_PIXELS[img.name] = px
    u0, v0, u1, v1 = rect
    out = []
    n = TEX_ICON
    for y in range(n):                       # bottom row first
        tv = v1 - (v1 - v0 + 1) * (y + 0.5) / n
        iy = min(h - 1, max(0, int((PAGE - 1 - tv) * h / PAGE)))
        for x in range(n):
            tu = u0 + (u1 - u0 + 1) * (x + 0.5) / n
            ix = min(w - 1, max(0, int(tu * w / PAGE)))
            o = (iy * w + ix) * 4
            a = px[o + 3]
            out += (px[o], px[o + 1], px[o + 2], 1.0) if a > 0.5 else (0.15, 0.15, 0.15, 1.0)
    pv = pc.new(key)
    pv.image_size = (n, n)
    pv.image_pixels_float = out
    return pv.icon_id


def _texcat_dir():
    return _work_dir("textures")


_TEXCAT = {"index": None, "areas": []}


def _read_texcat():
    """The game's texture catalog (texcatalog.py), or None if it isn't built."""
    if _TEXCAT["index"] is None:
        path = os.path.join(_texcat_dir(), "index.json")
        if not os.path.isfile(path):
            return None
        with open(path) as f:
            idx = json.load(f)["textures"]
        # the game doesn't name its textures (a face points at a rectangle of video
        # memory): each gets one from its area, numbered the most used first
        n = {}
        for e in sorted(idx, key=lambda e: (e["area"], -e["faces"], e["id"])):
            n[e["area"]] = n.get(e["area"], 0) + 1
            e["name"] = "%s_%03d" % (e["area"], n[e["area"]])
        _TEXCAT["index"] = idx
    return _TEXCAT["index"]


_AREA_ITEMS = []        # kept alive: Blender doesn't copy dynamic enum items


def _area_items(self, context):
    idx = _read_texcat() or []
    count = {}
    for e in idx:
        count[e["area"]] = count.get(e["area"], 0) + 1
    items = [("ALL", "Every area (%d)" % len(idx), "Every texture of the game")]
    items += [(a, "%s (%d)" % (a, count[a]), "The textures of the %s units" % a) for a in sorted(count)]
    _AREA_ITEMS[:] = items
    return _AREA_ITEMS


def _fill_game_textures(scene):
    lst = scene.rewr_game_textures
    lst.clear()
    area = scene.rewr_tex_area if _read_texcat() else "ALL"
    for e in _read_texcat() or []:
        if area != "ALL" and e["area"] != area:
            continue
        it = lst.add()
        it.name = e["id"]
        it.label = e["name"]
        it.area = e["area"]
        it.size = (e["w"], e["h"])
        it.faces = e["faces"]
        it.units = ", ".join(e["units"][:6]) + (" and %d more" % (len(e["units"]) - 6) if len(e["units"]) > 6 else "")
    scene.rewr_game_texture_index = min(scene.rewr_game_texture_index, max(0, len(lst) - 1))


def _tex_area_update(self, context):
    _fill_game_textures(context.scene)


def _tex_source_update(self, context):
    if self.rewr_tex_source == "GAME" and not len(self.rewr_game_textures) and _read_texcat():
        _fill_game_textures(self)


def _game_material(tex_id):
    """The material painting a catalog texture: its picture, drawn the game's way.
    Save places the picture into the unit's video memory."""
    name = GAME_PREFIX + tex_id
    m = bpy.data.materials.get(name)
    if m is not None:
        return m
    path = os.path.join(_texcat_dir(), tex_id + ".png")
    if not os.path.isfile(path):
        return None
    img = bpy.data.images.load(path, check_existing=True)
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    tex = m.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = img
    _game_look(m)
    m["rewr_picture"] = path          # written into the exported .mtl (_add_pictures)
    return m


def _add_pictures(obj_path):
    """The exported .mtl names the catalog textures' pictures (map_Kd), so levelpatch
    places them: Blender's exporter only finds a picture through a Principled BSDF,
    and these materials draw the game's way."""
    mtl = os.path.splitext(obj_path)[0] + ".mtl"
    if not os.path.isfile(mtl):
        return
    with open(mtl) as f:
        lines = f.read().splitlines()
    out, cur = [], None
    for ln in lines:
        if ln.startswith("newmtl "):
            cur = bpy.data.materials.get(ln[7:].strip())
        elif ln.startswith(("map_Kd ", "map_d ")) and cur is not None and cur.get("rewr_picture"):
            continue
        out.append(ln)
        if ln.startswith("newmtl ") and cur is not None and cur.get("rewr_picture"):
            out.append("map_Kd %s" % cur["rewr_picture"])
    with open(mtl, "w", newline="\n") as f:
        f.write("\n".join(out) + "\n")


def _brush(scene):
    """(material name, UV box, what it is) of the brush, or None."""
    if scene.rewr_tex_source == "GAME":
        lst = scene.rewr_game_textures
        if not (0 <= scene.rewr_game_texture_index < len(lst)):
            return None
        it = lst[scene.rewr_game_texture_index]
        m = _game_material(it.name)
        if m is None:
            return None
        return m.name, (0.0, 1.0, 0.0, 1.0), it.label
    lst = scene.rewr_textures
    if not (0 <= scene.rewr_texture_index < len(lst)):
        return None
    it = lst[scene.rewr_texture_index]
    return it.material, _uv_box(it.material, tuple(it.rect)), it.material


class REWR_OT_load_game_textures(_ToolOperator, bpy.types.Operator):
    """Cut every texture of the game's units out of their video memory, once (a few
    seconds), to paint with"""
    bl_idname = "rewraithed.load_game_textures"
    bl_label = "Load the game's textures"

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        _load_catalog()                       # its list of units
        context.window.cursor_set("WAIT")
        _log("Loading the game's textures", clear=True)
        code, out = _run("texcatalog", "--disc", _disc_path(), "--units", _catalog_path(), "--out", _texcat_dir())
        context.window.cursor_set("DEFAULT")
        _TEXCAT["index"] = None
        if code or _read_texcat() is None:
            self.report({"ERROR"}, "The game's textures couldn't be loaded (see the %s text)" % LOG_NAME)
            return {"CANCELLED"}
        _fill_game_textures(context.scene)
        self.report({"INFO"}, "%d textures of the game" % len(_read_texcat()))
        return {"FINISHED"}


class _Painter:
    """Lays the brush's texture on faces of the terrain objects."""

    def __init__(self, scene):
        self.scene = scene
        self.edges = {}                      # object name -> {edge key: [polygon index]}

    def _edge_map(self, o):
        m = self.edges.get(o.name)
        if m is None:
            m = {}
            for poly in o.data.polygons:
                for ek in poly.edge_keys:
                    m.setdefault(ek, []).append(poly.index)
            self.edges[o.name] = m
        return m

    def quad_mate(self, o, poly):
        """The triangle that makes a quad with `poly`: across its longest edge, in its plane."""
        me = o.data
        if len(poly.vertices) != 3:
            return None
        best, length = None, -1.0
        for a, b in poly.edge_keys:
            d = (me.vertices[a].co - me.vertices[b].co).length
            if d > length:
                best, length = (a, b), d
        for pi in self._edge_map(o).get(best, []):
            if pi != poly.index:
                other = me.polygons[pi]
                if other.normal.dot(poly.normal) > 0.999 and len(other.vertices) == 3:
                    return other
        return None

    def paint(self, o, poly, material_name, box, angle):
        """`angle`: radians the texture turns clockwise on the face; it is fitted to the
        face's extent along the turned directions, so it always covers the face."""
        from mathutils import Vector
        me = o.data
        mat = bpy.data.materials.get(material_name)
        if mat is None:
            return False
        slot = next((i for i, sl in enumerate(o.material_slots) if sl.material == mat), None)
        if slot is None:
            me.materials.append(mat)
            slot = len(o.material_slots) - 1
        uv = me.uv_layers.active or me.uv_layers.new(name="UVMap")
        polys = [poly]
        mate = self.quad_mate(o, poly)
        if mate is not None:
            polys.append(mate)
        mw = o.matrix_world
        n = (mw.to_3x3() @ poly.normal).normalized()
        up = Vector((0.0, 0.0, 1.0))
        right = Vector((1.0, 0.0, 0.0)) if abs(n.z) > 0.99 else up.cross(n).normalized()
        vaxis = n.cross(right).normalized()
        ca, sa = math.cos(angle), math.sin(angle)
        right, vaxis = ca * right - sa * vaxis, ca * vaxis + sa * right
        pts = {}
        for p in polys:
            for li in p.loop_indices:
                co = mw @ me.vertices[me.loops[li].vertex_index].co
                pts[li] = (co.dot(right), co.dot(vaxis))
        s0, s1 = min(a for a, _ in pts.values()), max(a for a, _ in pts.values())
        t0, t1 = min(b for _, b in pts.values()), max(b for _, b in pts.values())
        ua, ub, vb, vt = box
        for li, (a, b) in pts.items():
            sx = (a - s0) / (s1 - s0) if s1 > s0 else 0.0
            ty = (b - t0) / (t1 - t0) if t1 > t0 else 0.0
            uv.data[li].uv = (ua + sx * (ub - ua), vb + ty * (vt - vb))
        for p in polys:
            p.material_index = slot
        me.update()
        return True


def _ray_terrain(context, event, terrain):
    """(object, polygon) of the material terrain under the mouse, or None."""
    hit = _ray_hit(context, event, terrain)
    return hit[:2] if hit else None


def _ray_hit(context, event, terrain):
    """(object, polygon, world point, world normal) of the material terrain under the mouse, or None."""
    from bpy_extras import view3d_utils
    region, rv3d = context.region, context.region_data
    xy = (event.mouse_region_x, event.mouse_region_y)
    origin = view3d_utils.region_2d_to_origin_3d(region, rv3d, xy)
    direction = view3d_utils.region_2d_to_vector_3d(region, rv3d, xy)
    depsgraph = context.evaluated_depsgraph_get()
    for _ in range(16):                      # through objects that aren't terrain
        hit, loc, nrm, index, obj, _m = context.scene.ray_cast(depsgraph, origin, direction)
        if not hit:
            return None
        obj = obj.original
        if obj.name in terrain and 0 <= index < len(obj.data.polygons):
            return obj, obj.data.polygons[index], loc, nrm
        origin = loc + direction * 0.001
    return None


# --- shapes: brushes to build with ---------------------------------------------------
#
# Solid pieces in the spirit of a Quake-era editor's brushes: blocks, ramps, stairs,
# pillars, arches... Each is made in a unit box (x and y from -0.5 to 0.5, z from 0
# to 1), sized in game units and turned about the vertical, and added to the
# terrain mesh it is placed on: Save builds it into the unit like any new geometry
# (it gets collision, and the spectral realm gets it after the reload). Its faces
# take the texture brush's texture (else the one of the face it stands on), fitted
# to each face, and that face's light.

SHAPES = [
    # key, name, default size (w, d, h), description
    ("BLOCK", "Block", (512, 512, 512), "A box"),
    ("SLAB", "Slab", (1024, 1024, 64), "A thin box: a platform, a ledge, a floor tile"),
    ("WEDGE", "Ramp", (512, 1024, 512), "A wedge rising towards +Y"),
    ("STAIRS", "Stairs", (512, 1024, 512), "Steps rising towards +Y"),
    ("CORNER", "Corner", (512, 512, 512), "A triangular block for bevelled corners"),
    ("PILLAR", "Pillar", (256, 256, 1024), "An eight-sided pillar"),
    ("COLUMN", "Column", (256, 256, 1024), "A round (sixteen-sided) column"),
    ("PYRAMID", "Pyramid", (512, 512, 512), "A four-sided pyramid"),
    ("SPIKE", "Spike", (128, 128, 384), "A pointed eight-sided cone"),
    ("ARCH", "Arch", (1024, 256, 1024), "A wall piece with a round-topped opening"),
    ("DOORWAY", "Doorway", (1024, 256, 1024), "A wall piece with a square opening"),
    ("QPIPE", "Curve", (512, 512, 512), "A quarter pipe: a ramp curving up towards +Y"),
]
STAIR_STEPS = 4


def _extrude_x(profile):
    """A prism along x: `profile` [(y, z)] around its outline."""
    n = len(profile)
    verts = [(-0.5, y, z) for y, z in profile] + [(0.5, y, z) for y, z in profile]
    faces = [list(range(n)), list(range(n, 2 * n))]
    faces += [[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
    return verts, faces


def _extrude_z(outline):
    """A prism up z: `outline` [(x, y)] around its base."""
    n = len(outline)
    verts = [(x, y, 0.0) for x, y in outline] + [(x, y, 1.0) for x, y in outline]
    faces = [list(range(n)), list(range(n, 2 * n))]
    faces += [[i, (i + 1) % n, n + (i + 1) % n, n + i] for i in range(n)]
    return verts, faces


def _cone(outline, apex=(0.0, 0.0, 1.0)):
    n = len(outline)
    verts = [(x, y, 0.0) for x, y in outline] + [apex]
    faces = [list(range(n))] + [[i, (i + 1) % n, n] for i in range(n)]
    return verts, faces


def _ring(sides, r=0.5, turn=0.0):
    return [(r * math.cos(turn + 2 * math.pi * i / sides), r * math.sin(turn + 2 * math.pi * i / sides))
            for i in range(sides)]


def _frame(inner):
    """A wall piece (x across, z up, y through) around an opening `inner`: [(x, z)]
    from the bottom left up and over to the bottom right. Each inner point is paired
    with the point of the outer edge straight out from the opening's middle."""
    cz = max(z for _, z in inner) * 0.5
    outer = []
    for x, z in inner:
        if z <= 0.0:
            outer.append((0.5 if x > 0 else -0.5, 0.0))
            continue
        dx, dz = x, z - cz
        t = min(0.5 / abs(dx) if dx else 1e9, (1.0 - cz) / dz if dz > 0 else 1e9)
        ox, oz = dx * t, cz + dz * t
        outer.append((max(-0.5, min(0.5, ox)), max(0.0, min(1.0, oz))))
    n = len(inner)
    verts = []
    for y in (-0.5, 0.5):
        verts += [(x, y, z) for x, z in inner] + [(x, y, z) for x, z in outer]
    fi, fo, bi, bo = 0, n, 2 * n, 3 * n
    faces = []
    for i in range(n - 1):
        faces.append([fi + i, fi + i + 1, fo + i + 1, fo + i])          # front
        faces.append([bi + i, bo + i, bo + i + 1, bi + i + 1])          # back
        faces.append([fi + i, bi + i, bi + i + 1, fi + i + 1])          # inside the opening
        faces.append([fo + i, fo + i + 1, bo + i + 1, bo + i])          # outside
    faces.append([fi, fo, bo, bi])                                      # the feet
    faces.append([fi + n - 1, bi + n - 1, bo + n - 1, fo + n - 1])
    return verts, faces


def _shape_mesh(kind, steps=STAIR_STEPS):
    """(verts, faces) of a shape in its unit box; the faces' winding is fixed later."""
    if kind in ("BLOCK", "SLAB"):
        return _extrude_x([(-0.5, 0.0), (0.5, 0.0), (0.5, 1.0), (-0.5, 1.0)])
    if kind == "WEDGE":
        return _extrude_x([(-0.5, 0.0), (0.5, 0.0), (0.5, 1.0)])
    if kind == "STAIRS":
        prof = [(-0.5, 0.0), (0.5, 0.0)]
        for k in range(steps, 0, -1):
            prof += [(-0.5 + k / steps, k / steps), (-0.5 + (k - 1) / steps, k / steps)]
        prof[-1:] = [(-0.5, 1.0 / steps)]
        return _extrude_x(prof)
    if kind == "QPIPE":
        prof = [(-0.5, 0.0), (0.5, 0.0), (0.5, 1.0)]
        for i in range(1, 8):            # the curve from the top edge down to the front
            a = math.pi / 2 * i / 8
            prof.append((0.5 - math.sin(a), 1.0 - math.cos(a)))
        return _extrude_x(prof)
    if kind == "CORNER":
        return _extrude_z([(-0.5, -0.5), (0.5, -0.5), (-0.5, 0.5)])
    if kind == "PILLAR":
        return _extrude_z(_ring(8, turn=math.pi / 8))
    if kind == "COLUMN":
        return _extrude_z(_ring(16))
    if kind == "PYRAMID":
        return _cone([(-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5)])
    if kind == "SPIKE":
        return _cone(_ring(8, turn=math.pi / 8))
    if kind == "ARCH":
        w, h = 0.3, 0.5
        inner = [(-w, 0.0), (-w, h)]
        inner += [(-w * math.cos(math.pi * i / 8), h + w * math.sin(math.pi * i / 8) * (0.35 / w))
                  for i in range(1, 8)]
        inner += [(w, h), (w, 0.0)]
        return _frame(inner)
    if kind == "DOORWAY":
        return _frame([(-0.3, 0.0), (-0.3, 0.75), (0.3, 0.75), (0.3, 0.0)])
    raise ValueError(kind)


def _shape_bmesh(kind, steps):
    """A bmesh of the shape in its unit box, faces facing out."""
    import bmesh
    verts, faces = _shape_mesh(kind, steps)
    bm = bmesh.new()
    bv = [bm.verts.new(v) for v in verts]
    for f in faces:
        try:
            bm.faces.new([bv[i] for i in f])
        except ValueError:          # a repeated face
            pass
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return bm


_SHAPE_ITEMS = []


def _shape_icon(kind):
    key = "shape " + kind
    pc = _previews()
    if key not in pc:
        bm = _shape_bmesh(kind, STAIR_STEPS)
        bmesh_tris = bm.calc_loop_triangles()
        verts = [tuple(v.co) for v in bm.verts]
        bm.verts.index_update()
        tris = [[l.vert.index for l in t] for t in bmesh_tris]
        bm.free()
        try:
            px = _render_thumb([(x, y, z - 0.5) for x, y, z in verts], tris, (0.75, 0.68, 0.55))
        except Exception as ex:
            print("rewraithed: no thumbnail for %s: %s" % (kind, ex))
            return 0
        pv = pc.new(key)
        pv.image_size = (THUMB, THUMB)
        pv.image_pixels_float = px
    return pc[key].icon_id


def _shape_items(self, context):
    _SHAPE_ITEMS[:] = [(k, name, desc, _shape_icon(k), i) for i, (k, name, _, desc) in enumerate(SHAPES)]
    return _SHAPE_ITEMS


def _shape_update(self, context):
    size = next(sz for k, _, sz, _ in SHAPES if k == self.rewr_shape)
    self.rewr_shape_size = size


def _shape_world(scene, loc, normal):
    """(matrix from the unit box to the world, base point) for a shape placed at `loc`
    on a surface facing `normal`: standing on floors, against walls, hanging from ceilings."""
    from mathutils import Matrix, Vector
    w, d, h = (c * SCALE for c in scene.rewr_shape_size)
    base = Vector(loc)
    if normal.z < -0.5:                     # a ceiling: hang from it
        base.z -= h
    elif normal.z < 0.5:                    # a wall: stand against it
        flat = Vector((normal.x, normal.y, 0.0)).normalized()
        base += flat * (max(w, d) * 0.5)
    if scene.rewr_snap == "GRID":
        g = scene.rewr_grid
        base.x, base.y = round(base.x / g) * g, round(base.y / g) * g
    m = Matrix.Translation(base) @ Matrix.Rotation(-scene.rewr_shape_angle, 4, "Z") @ \
        Matrix.Diagonal((w, d, h, 1.0))
    return m


def _place_shape(scene, o, poly, matrix):
    """Add the shape into terrain object `o`; returns its new face count."""
    import bmesh
    from mathutils import Vector
    me = o.data
    # its texture: the brush's, else the face it stands on
    brush = _brush(scene)
    if brush is None:
        m = o.material_slots[poly.material_index].material if poly.material_index < len(o.material_slots) else None
        uv = me.uv_layers.active
        if _page_image(m) is None or uv is None:
            return 0
        rect = _face_rect(me, uv, poly, _texel_scale(m.name))
        brush = (m.name, _uv_box(m.name, rect), m.name)
    mat = bpy.data.materials.get(brush[0])
    slot = next((i for i, sl in enumerate(o.material_slots) if sl.material == mat), None)
    if slot is None:
        me.materials.append(mat)
        slot = len(o.material_slots) - 1
    # its light: the face's colour
    colour = (0.5, 0.5, 0.5, 1.0)
    attr = me.color_attributes.active_color or (me.color_attributes[0] if len(me.color_attributes) else None)
    if attr is not None:
        if attr.domain == "POINT":
            cs = [attr.data[v].color for v in poly.vertices]
        else:
            cs = [attr.data[li].color for li in poly.loop_indices]
        colour = tuple(sum(c[k] for c in cs) / len(cs) for k in range(3)) + (1.0,)

    shape = _shape_bmesh(scene.rewr_shape, scene.rewr_shape_steps)
    to_local = o.matrix_world.inverted() @ matrix
    bm = bmesh.new()
    bm.from_mesh(me)
    uvl = bm.loops.layers.uv.active or bm.loops.layers.uv.new("UVMap")
    col = None
    if attr is not None:
        layers = {("POINT", "FLOAT_COLOR"): bm.verts.layers.float_color,
                  ("POINT", "BYTE_COLOR"): bm.verts.layers.color,
                  ("CORNER", "FLOAT_COLOR"): bm.loops.layers.float_color,
                  ("CORNER", "BYTE_COLOR"): bm.loops.layers.color}.get((attr.domain, attr.data_type))
        if layers is not None:
            col = (attr.domain, layers.get(attr.name))
    new_v = {}
    for v in shape.verts:
        nv = bm.verts.new(to_local @ v.co)
        new_v[v] = nv
        if col and col[0] == "POINT" and col[1] is not None:
            nv[col[1]] = colour
    mw = o.matrix_world
    ua, ub, vb, vt = brush[1]
    added = 0
    for f in shape.faces:
        if f.normal.z < -0.99 and all(v.co.z < 1e-6 for v in f.verts) and scene.rewr_shape_skip_base:
            continue                       # the bottom, on the floor: never seen
        nf = bm.faces.new([new_v[v] for v in f.verts])
        nf.material_index = slot
        # the texture fitted to the face, upright on walls
        n = (matrix.to_3x3() @ f.normal).normalized()
        up = Vector((0.0, 0.0, 1.0))
        right = Vector((1.0, 0.0, 0.0)) if abs(n.z) > 0.99 else up.cross(n).normalized()
        vaxis = n.cross(right).normalized()
        pts = [(mw @ l.vert.co) for l in nf.loops]
        ss = [p.dot(right) for p in pts]
        ts = [p.dot(vaxis) for p in pts]
        s0, s1, t0, t1 = min(ss), max(ss), min(ts), max(ts)
        for l, a, b in zip(nf.loops, ss, ts):
            sx = (a - s0) / (s1 - s0) if s1 > s0 else 0.0
            ty = (b - t0) / (t1 - t0) if t1 > t0 else 0.0
            l[uvl].uv = (ua + sx * (ub - ua), vb + ty * (vt - vb))
            if col and col[0] == "CORNER" and col[1] is not None:
                l[col[1]] = colour
        added += 1
    shape.free()
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    me.update()
    return added


_SHAPE_PREVIEW = {"lines": None, "handle": None}


def _draw_shape_preview():
    import gpu
    from gpu_extras.batch import batch_for_shader
    lines = _SHAPE_PREVIEW["lines"]
    if not lines:
        return
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    gpu.state.blend_set("ALPHA")
    gpu.state.depth_test_set("NONE")
    gpu.state.line_width_set(2.0)
    shader.bind()
    shader.uniform_float("color", (1.0, 0.75, 0.2, 0.9))
    batch_for_shader(shader, "LINES", {"pos": lines}).draw(shader)
    gpu.state.line_width_set(1.0)
    gpu.state.blend_set("NONE")


def _shape_lines(scene, matrix):
    bm = _shape_bmesh(scene.rewr_shape, scene.rewr_shape_steps)
    out = []
    for e in bm.edges:
        out += [tuple(matrix @ e.verts[0].co), tuple(matrix @ e.verts[1].co)]
    bm.free()
    return out


class REWR_OT_shape_tool(bpy.types.Operator):
    """Build with shapes: click the ground, a wall or a ceiling to place the shape
    picked (outlined under the mouse); R turns it 90 degrees; Esc or right click to stop"""
    bl_idname = "rewraithed.shape_tool"
    bl_label = "Place Shapes"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D" and bool(context.scene.rewr_open_unit)

    def _status(self, context):
        s = context.scene
        name = next(n for k, n, _, _ in SHAPES if k == s.rewr_shape)
        b = _brush(s)
        context.area.header_text_set("Place Shapes (%s, %dx%dx%d at %d°, %s): click to place | R: turn 90° | "
                                     "Esc / right click: done" % (
                                         name, *s.rewr_shape_size, round(math.degrees(s.rewr_shape_angle)),
                                         b[2] if b else "the texture under it"))

    def invoke(self, context, event):
        s = context.scene
        if s.rewr_realm != "MATERIAL":
            self.report({"ERROR"}, "Show the material realm: shapes are built there (the spectral realm "
                                   "gets them after Save)")
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        self.terrain = {o.name for o in _terrain_meshes(s)}
        if not self.terrain:
            self.report({"ERROR"}, "The unit has no terrain to build on")
            return {"CANCELLED"}
        self.placed = 0
        self.hit = None
        if _SHAPE_PREVIEW["handle"] is None:
            _SHAPE_PREVIEW["handle"] = bpy.types.SpaceView3D.draw_handler_add(
                _draw_shape_preview, (), "WINDOW", "POST_VIEW")
        context.window.cursor_modal_set("CROSSHAIR")
        self._status(context)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def _finish(self, context):
        _SHAPE_PREVIEW["lines"] = None
        if _SHAPE_PREVIEW["handle"] is not None:
            bpy.types.SpaceView3D.draw_handler_remove(_SHAPE_PREVIEW["handle"], "WINDOW")
            _SHAPE_PREVIEW["handle"] = None
        context.window.cursor_modal_restore()
        context.area.header_text_set(None)
        context.area.tag_redraw()
        if self.placed:
            _fill_textures(context.scene)
        self.report({"INFO"}, "Placed %d shape(s)" % self.placed)

    def _hover(self, context, event):
        self.hit = _ray_hit(context, event, self.terrain)
        if self.hit is None:
            _SHAPE_PREVIEW["lines"] = None
        else:
            _SHAPE_PREVIEW["lines"] = _shape_lines(context.scene, _shape_world(context.scene, self.hit[2], self.hit[3]))
        context.area.tag_redraw()

    def modal(self, context, event):
        if context.area is None:
            return {"FINISHED"}
        if event.type in REWR_OT_texture_brush.NAVIGATE:
            return {"PASS_THROUGH"}
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            self._finish(context)
            return {"FINISHED"}
        r = context.region
        if not (0 <= event.mouse_region_x < r.width and 0 <= event.mouse_region_y < r.height):
            _SHAPE_PREVIEW["lines"] = None
            return {"PASS_THROUGH"}
        if event.type == "R" and event.value == "PRESS":
            s = context.scene
            s.rewr_shape_angle = math.radians((round(math.degrees(s.rewr_shape_angle)) + 90) % 360)
            self._status(context)
            self._hover(context, event)
            return {"RUNNING_MODAL"}
        if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"}:
            self._hover(context, event)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            self._hover(context, event)
            if self.hit is not None:
                o, poly, loc, nrm = self.hit
                if _place_shape(context.scene, o, poly, _shape_world(context.scene, loc, nrm)):
                    self.placed += 1
                else:
                    self.report({"WARNING"}, "Pick a texture first (the face there has none)")
                self.terrain = {x.name for x in _terrain_meshes(context.scene)}
                self._hover(context, event)
            return {"RUNNING_MODAL"}
        return {"PASS_THROUGH"} if event.type not in {"LEFTMOUSE"} else {"RUNNING_MODAL"}



class REWR_OT_texture_brush(bpy.types.Operator):
    """Retexture faces by clicking them: click or drag to paint the palette's texture,
    Ctrl+click a face to take its texture, R to turn it, Esc or right click to stop"""
    bl_idname = "rewraithed.texture_brush"
    bl_label = "Texture Brush"
    bl_options = {"REGISTER", "UNDO"}

    NAVIGATE = {"MIDDLEMOUSE", "WHEELUPMOUSE", "WHEELDOWNMOUSE", "WHEELINMOUSE", "WHEELOUTMOUSE",
                "TRACKPADPAN", "TRACKPADZOOM", "MOUSEROTATE", "NDOF_MOTION",
                "NUMPAD_0", "NUMPAD_1", "NUMPAD_2", "NUMPAD_3", "NUMPAD_4", "NUMPAD_5", "NUMPAD_6",
                "NUMPAD_7", "NUMPAD_8", "NUMPAD_9", "NUMPAD_PERIOD", "NUMPAD_PLUS", "NUMPAD_MINUS",
                "HOME", "F"}

    @classmethod
    def poll(cls, context):
        return context.area is not None and context.area.type == "VIEW_3D" and bool(context.scene.rewr_open_unit)

    def _status(self, context):
        s = context.scene
        b = _brush(s)
        what = ("%s at %d°" % (b[2], round(math.degrees(s.rewr_brush_angle)))) if b else "no texture picked"
        context.area.header_text_set("Texture Brush (%s): click or drag to paint | Ctrl+click: take a face's "
                                     "texture | R: turn | Esc / right click: done" % what)

    def invoke(self, context, event):
        s = context.scene
        if s.rewr_realm != "MATERIAL":
            self.report({"ERROR"}, "Show the material realm: textures are painted there (the spectral "
                                   "realm draws the same ones)")
            return {"CANCELLED"}
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        self.terrain = {o.name for o in _terrain_meshes(s)}
        if not self.terrain:
            self.report({"ERROR"}, "The unit has no terrain to paint")
            return {"CANCELLED"}
        if not len(s.rewr_textures):
            _fill_textures(s)
        self.painter = _Painter(s)
        self.painting = False
        self.last = None
        self.painted = 0
        context.window.cursor_modal_set("PAINT_BRUSH")
        self._status(context)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def _finish(self, context):
        context.window.cursor_modal_restore()
        context.area.header_text_set(None)
        if self.painted:
            _fill_textures(context.scene)        # the counts
        self.report({"INFO"}, "Painted %d face(s)" % self.painted)

    def _inside(self, context, event):
        r = context.region
        return 0 <= event.mouse_region_x < r.width and 0 <= event.mouse_region_y < r.height

    def _pick(self, context, event):
        s = context.scene
        found = _ray_terrain(context, event, self.terrain)
        if found is None:
            return
        o, poly = found
        m = o.material_slots[poly.material_index].material if poly.material_index < len(o.material_slots) else None
        uv = o.data.uv_layers.active
        if _page_image(m) is None or uv is None:
            self.report({"WARNING"}, "That face has no texture to take")
            return
        polys = [poly]
        mate = self.painter.quad_mate(o, poly)
        if mate is not None and mate.material_index == poly.material_index:
            polys.append(mate)
        rects = [_face_rect(o.data, uv, p, _texel_scale(m.name)) for p in polys]
        rect = (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))
        s.rewr_tex_source = "UNIT"
        s.rewr_texture_index = _add_texture(s, m.name, rect)
        s.rewr_brush_angle = 0.0
        self._status(context)

    def _paint(self, context, event):
        s = context.scene
        brush = _brush(s)
        if brush is None:
            self.report({"WARNING"}, "Pick a texture first: in the list, or Ctrl+click a face")
            return
        found = _ray_terrain(context, event, self.terrain)
        if found is None:
            return
        o, poly = found
        if self.last == (o.name, poly.index):
            return
        self.last = (o.name, poly.index)
        if self.painter.paint(o, poly, brush[0], brush[1], s.rewr_brush_angle):
            self.painted += 1
            context.area.tag_redraw()

    def modal(self, context, event):
        if context.area is None:
            return {"FINISHED"}
        if event.type in self.NAVIGATE:
            return {"PASS_THROUGH"}
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            self._finish(context)
            return {"FINISHED"}
        if not self._inside(context, event):
            self.painting = False
            return {"PASS_THROUGH"}
        if event.type == "R" and event.value == "PRESS":
            a = round(math.degrees(context.scene.rewr_brush_angle)) + 90
            context.scene.rewr_brush_angle = math.radians(a % 360)
            self._status(context)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE":
            if event.value == "PRESS":
                if event.ctrl or event.alt:
                    self._pick(context, event)
                else:
                    self.painting = True
                    self.last = None
                    self._paint(context, event)
            elif event.value == "RELEASE":
                self.painting = False
            return {"RUNNING_MODAL"}
        if event.type == "MOUSEMOVE" and self.painting:
            self._paint(context, event)
            return {"RUNNING_MODAL"}
        return {"RUNNING_MODAL"} if event.type in {"MOUSEMOVE", "INBETWEEN_MOUSEMOVE"} else {"PASS_THROUGH"}


class REWR_OT_refresh_textures(bpy.types.Operator):
    """List again the textures the unit's faces use"""
    bl_idname = "rewraithed.refresh_textures"
    bl_label = "Refresh textures"

    def execute(self, context):
        _fill_textures(context.scene)
        return {"FINISHED"}


class REWR_TextureItem(bpy.types.PropertyGroup):
    material: StringProperty()
    rect: IntVectorProperty(size=4)
    count: IntProperty()


class REWR_GameTextureItem(bpy.types.PropertyGroup):
    label: StringProperty()
    area: StringProperty()
    size: IntVectorProperty(size=2)
    faces: IntProperty()
    units: StringProperty()


def _game_icon(tex_id):
    key = "game " + tex_id
    pc = _previews()
    if key not in pc:
        path = os.path.join(_texcat_dir(), tex_id + ".png")
        if not os.path.isfile(path):
            return 0
        pc.load(key, path, "IMAGE")
    return pc[key].icon_id


class REWR_UL_game_textures(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        row = layout.row()
        row.label(text=item.label, icon_value=_game_icon(item.name))
        sub = row.row()
        sub.alignment = "RIGHT"
        sub.label(text="%dx%d" % (item.size[0], item.size[1]))

    def filter_items(self, context, data, propname):
        # the filter searches the names, and the units that use a texture
        items = getattr(data, propname)
        flt = self.filter_name.lower()
        flags = [self.bitflag_filter_item if not flt or flt in it.label or flt in it.units else 0 for it in items]
        return flags, []


class REWR_UL_textures(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        u0, v0, u1, v1 = item.rect
        layout.label(text="%dx%d  %s" % (u1 - u0 + 1, v1 - v0 + 1, ("%d faces" % item.count) if item.count else "new"),
                     icon_value=_texture_icon(item.material, tuple(item.rect)))



class REWR_OT_add_object(_ToolOperator, bpy.types.Operator):
    """Put the object picked in the library at the 3D cursor (Shift+right click on the
    ground places the cursor), standing on the floor under it"""
    bl_idname = "rewraithed.add_object"
    bl_label = "Add at the 3D cursor"
    bl_options = {"REGISTER", "UNDO"}

    typ: StringProperty(name="Type", options={"SKIP_SAVE"})

    def execute(self, context):
        s = context.scene
        col = bpy.data.collections.get(_col_name(s.rewr_open_unit, "objects")) if s.rewr_open_unit else None
        if col is None:
            self.report({"ERROR"}, "Open a unit first")
            return {"CANCELLED"}
        typ = self.typ
        if not typ:
            if not 0 <= s.rewr_library_index < len(s.rewr_library):
                self.report({"ERROR"}, "Pick an object in the library first")
                return {"CANCELLED"}
            typ = s.rewr_library[s.rewr_library_index].name
        if context.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        o = _make_intro(col, typ, 0, s.cursor.location.copy(), 0.0)
        context.view_layer.update()
        on_floor = _drop_to_floor(context, o)
        for x in context.view_layer.objects:
            x.select_set(False)
        o.select_set(True)
        context.view_layer.objects.active = o
        self.report({"INFO"}, "Added %s%s; G moves it, R turns it" % (
            typ, "" if on_floor else " (no floor under the cursor)"))
        return {"FINISHED"}


_LAST_PICK = {"index": -1, "time": 0.0}
DOUBLE_CLICK = 0.45      # seconds


class REWR_OT_pick_type(bpy.types.Operator):
    """Pick an object type; double-click to add it at the 3D cursor"""
    bl_idname = "rewraithed.pick_type"
    bl_label = "Pick object type"
    bl_options = {"INTERNAL", "UNDO"}     # a double-click adds an object: one undo step

    library_index: IntProperty(options={"SKIP_SAVE"})

    @classmethod
    def description(cls, context, properties):
        lib = context.scene.rewr_library
        if not 0 <= properties.library_index < len(lib):
            return cls.__doc__
        typ = lib[properties.library_index].name
        e = _types().get(typ, {})
        units = sorted(e.get("units", {}).items(), key=lambda kv: -kv[1])
        where = ", ".join(u for u, _ in units[:5])
        if len(units) > 5:
            where += " and %d more units" % (len(units) - 5)
        return "%s: %d in the game, in %s.\nDouble-click to add one at the 3D cursor, or right-click" % (
            typ, e.get("count", 0), where)

    def execute(self, context):
        s = context.scene
        i = self.library_index
        now = time.monotonic()
        double = _LAST_PICK["index"] == i and now - _LAST_PICK["time"] < DOUBLE_CLICK
        s.rewr_library_index = i
        if double:
            _LAST_PICK.update(index=-1, time=0.0)     # a third click starts over
            if 0 <= i < len(s.rewr_library):
                bpy.ops.rewraithed.add_object("EXEC_DEFAULT", typ=s.rewr_library[i].name)
        else:
            _LAST_PICK.update(index=i, time=now)
        return {"FINISHED"}


def _list_context_menu(self, context):
    """Right-click on a library row: add that type."""
    op = getattr(context, "button_operator", None)
    if op is None or "library_index" not in op.bl_rna.properties:
        return
    lib = context.scene.rewr_library
    if not 0 <= op.library_index < len(lib):
        return
    typ = lib[op.library_index].name
    lay = self.layout
    lay.operator("rewraithed.add_object", text="Add %s at the 3D cursor" % typ, icon="ADD").typ = typ
    lay.separator()


class REWR_OT_drop_to_floor(bpy.types.Operator):
    """Stand the selected objects on the terrain under them (the realm you see)"""
    bl_idname = "rewraithed.drop_to_floor"
    bl_label = "Drop to floor"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        sel = [o for o in context.selected_objects if o.get("rewr_type")]
        if not sel:
            self.report({"ERROR"}, "Select one or more objects of the unit first")
            return {"CANCELLED"}
        missed = [o.name for o in sel if not _drop_to_floor(context, o)]
        if missed:
            self.report({"WARNING"}, "No floor under: " + ", ".join(missed))
        return {"FINISHED"}


class REWR_OT_refresh_library(_ToolOperator, bpy.types.Operator):
    """Read the list of every object type in the game again (after installing new units)"""
    bl_idname = "rewraithed.refresh_library"
    bl_label = "Refresh library"
    bl_options = {"UNDO"}        # Ctrl+Z must not step back past unrecorded changes

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        _log("Reading every object type in the game", clear=True)
        _load_catalog(rebuild=True)
        self.report({"INFO"}, "%d object types" % len(_types()))
        return {"FINISHED"}


def _save_unit(op, context, mods, layers, reload, target=""):
    """Build the edited unit (levelpatch) into the mods folder `mods`, starting from its
    copy there or in `layers`. `reload`: it is the game's folder, so open the result
    again. Returns (problems, geometry changed), or None (reported)."""
    scene = context.scene
    unit = scene.rewr_open_unit
    if not unit:
        op.report({"ERROR"}, "Open a unit first")
        return None
    work = _unit_work(unit)
    mat_col = bpy.data.collections.get(_col_name(unit, "material"))
    spec_col = bpy.data.collections.get(_col_name(unit, "spectral"))
    obj_col = bpy.data.collections.get(_col_name(unit, "objects"))
    if mat_col is None or obj_col is None:
        op.report({"ERROR"}, "The unit's collections are missing; open the unit again")
        return None
    _log("Saving %s%s" % (unit, "" if reload else " to " + target), clear=True)
    _load_catalog()

    edit_dir = os.path.join(work, "edited")
    os.makedirs(edit_dir, exist_ok=True)
    mat_obj = os.path.join(edit_dir, unit + "_material.obj")
    intros_obj = os.path.join(edit_dir, unit + "_intros.obj")
    _export_obj(mat_obj, [o for o in mat_col.all_objects if o.type == "MESH"], context, True, mat_col)
    _add_pictures(mat_obj)
    placed = [o for o in obj_col.all_objects if o.get("rewr_type")]
    if not placed:
        op.report({"ERROR"}, "The unit has no objects left; keep at least one")
        return None
    _write_intros_obj(intros_obj, placed)
    # an object type new to the unit is copied from a unit that has one
    have = set(scene.get("rewr_unit_types", "").split(","))
    templates = []
    for o in placed:
        e = _types().get(o["rewr_type"])
        if not o.get("rewr_uid") and o["rewr_type"] not in have and e and e.get("template") \
                and e["template"] != unit and e["template"] not in templates:
            templates.append(e["template"])

    spectral_changed = spec_col is not None and \
        _fingerprint(spec_col.objects) != scene.get("rewr_fp_spectral")
    material_changed = _fingerprint(mat_col.objects) != scene.get("rewr_fp_material")

    args = ["--disc", _disc_path(), unit, "--from-mods", "--install", mods, *layers,
            "--material-obj", mat_obj, "--map", os.path.join(work, unit + "_material.obj.map.json"),
            "--intros-obj", intros_obj]
    if templates:
        args += ["--intro-templates", ",".join(templates)]
        if _ver() != MAIN:          # the library's units are the main game's
            args += ["--template-mods", _main_mods_dir()]
    code, out = _run("levelpatch", *args)
    problems = _problems(out)
    if code or "not written" in out or "CHECK FAILED" in out:
        op.report({"ERROR"}, "Not saved: %s (see the %s text)" % (
            problems[0] if problems else "the tool failed", LOG_NAME))
        return None
    topology = "geometry:" in out

    if spectral_changed:
        if topology:
            problems.append("spectral changes skipped: the material geometry changed in the same "
                            "install; edit the spectral realm again after this reload")
        else:
            spec_obj = os.path.join(edit_dir, unit + "_spectral.obj")
            _export_obj(spec_obj, [o for o in spec_col.all_objects if o.type == "MESH"], context, False, spec_col)
            code, out2 = _run("levelpatch", "--disc", _disc_path(), unit, "--from-mods",
                              "--install", mods, *layers, "--spectral-obj", spec_obj,
                              "--spectral-map", os.path.join(work, unit + "_spectral.obj.map.json"))
            problems += _problems(out2)
            if code or "CHECK FAILED" in out2:
                op.report({"ERROR"}, "Material realm saved, spectral realm not (see the %s text)"
                            % LOG_NAME)
                if reload:
                    open_unit(context, unit, _ver())
                return None

    if reload:
        open_unit(context, unit, _ver())        # the next save needs fresh vertex maps
    return problems, material_changed or spectral_changed


class REWR_OT_install(_ToolOperator, bpy.types.Operator):
    """Save the edited unit where the game reads it: the mods folder of its game version
    (mods, proto/<date>/mods or lost/mods), checked, then opened again"""
    bl_idname = "rewraithed.install"
    bl_label = "Save"
    bl_options = {"UNDO"}        # Ctrl+Z must not step back past unrecorded changes

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        unit = context.scene.rewr_open_unit
        done = _save_unit(self, context, _mods_dir(), _layers(), True)
        if done is None:
            return {"CANCELLED"}
        problems, changed = done
        if problems:
            self.report({"WARNING"}, "Saved %s, with warnings: %s (see the %s text)" % (
                unit, problems[0], LOG_NAME))
        else:
            self.report({"INFO"}, "Saved %s into the game%s" % (unit, "" if changed else " (geometry unchanged)"))
        return {"FINISHED"}


class REWR_OT_save_as(_ToolOperator, bpy.types.Operator):
    """Save the edited unit as a .drm (and its .crm) somewhere else; the game's copy stays
    as it is. Object types new to the unit are not copied with it"""
    bl_idname = "rewraithed.save_as"
    bl_label = "Save As..."

    filepath: StringProperty(subtype="FILE_PATH", options={"SKIP_SAVE"})
    filter_glob: StringProperty(default="*.drm", options={"HIDDEN"})
    check_existing: BoolProperty(default=True, options={"HIDDEN"})

    def invoke(self, context, event):
        if not self._ready():
            return {"CANCELLED"}
        unit = context.scene.rewr_open_unit
        if not unit:
            self.report({"ERROR"}, "Open a unit first")
            return {"CANCELLED"}
        folder = context.scene.get("rewr_save_as_dir") or _game_dir()
        self.filepath = os.path.join(folder, unit + ".drm")
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        import tempfile
        if not self._ready():
            return {"CANCELLED"}
        unit = context.scene.rewr_open_unit
        path = self.filepath
        if not path.lower().endswith(".drm"):
            path += ".drm"
        scratch = tempfile.mkdtemp(prefix="rewraithed-save-")
        try:
            # built in a scratch mods folder over the game's: the game's copy is left alone
            done = _save_unit(self, context, scratch, ["--layer", _mods_dir(), *_layers()], False, path)
            if done is None:
                return {"CANCELLED"}
            problems, _ = done
            built = os.path.join(scratch, *_level_path(unit).split("\\"))
            if not os.path.isfile(built):
                self.report({"ERROR"}, "Not saved: the tool wrote no %s.drm (see the %s text)" % (unit, LOG_NAME))
                return {"CANCELLED"}
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            shutil.copyfile(built, path)
            crm = None
            for folder in (scratch, _mods_dir()):
                c = os.path.join(folder, *_level_path(unit, "crm").split("\\"))
                if os.path.isfile(c):
                    crm = c
                    break
            if crm:
                shutil.copyfile(crm, os.path.splitext(path)[0] + ".crm")
            _log("Saved %s%s" % (path, " and its .crm" if crm else ""))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        context.scene["rewr_save_as_dir"] = os.path.dirname(os.path.abspath(path))
        if problems:
            self.report({"WARNING"}, "Saved %s as %s, with warnings: %s (see the %s text)" % (
                unit, path, problems[0], LOG_NAME))
        else:
            self.report({"INFO"}, "Saved %s as %s%s" % (unit, path, " (and its .crm)" if crm else ""))
        return {"FINISHED"}


class REWR_OT_new_unit(_ToolOperator, bpy.types.Operator):
    """Make a new unit from nothing: a room with a Raziel start, on its own or behind a
    doorway cut into a wall of an existing unit (the main game's, a portal both ways),
    then open it"""
    bl_idname = "rewraithed.new_unit"
    bl_label = "New unit"

    name: StringProperty(name="Name", description="The new unit: an area name and a number, e.g. rewr1")
    connected: BoolProperty(name="Opens onto an existing unit",
                            description="Cut a doorway into a wall of an existing unit, with a portal both ways. "
                                        "Off: the unit stands alone (Play starts in it; nothing leads there)")
    connect: StringProperty(name="Opens onto", description="The existing unit whose wall gets the doorway")
    wall_y: IntProperty(name="Wall Y", description="The wall's Y, in game units (the wall faces -Y)")
    door_x0: IntProperty(name="Left X")
    door_x1: IntProperty(name="Right X")
    door_z0: IntProperty(name="Bottom Z")
    door_z1: IntProperty(name="Top Z")
    width: IntProperty(name="Width", default=4000, min=800, max=20000, description="The room's width (X)")
    depth: IntProperty(name="Depth", default=5000, min=800, max=20000, description="How far it goes (+Y)")
    height: IntProperty(name="Height", default=3000, min=400, max=10000, description="From the doorway's bottom")

    def invoke(self, context, event):
        if not self._ready():
            return {"CANCELLED"}
        if _ver() != MAIN:
            self.report({"ERROR"}, "New units are made in the main game (Game Version: %s)" % _ver_label(MAIN))
            return {"CANCELLED"}
        s = context.scene
        c = s.cursor.location / SCALE
        self.connect = s.rewr_open_unit or s.rewr_unit
        self.connected = bool(s.rewr_open_unit)
        self.wall_y = round(c.y)
        self.door_x0, self.door_x1 = round(c.x) - 320, round(c.x) + 320
        self.door_z0, self.door_z1 = round(c.z), round(c.z) + 1280
        return context.window_manager.invoke_props_dialog(self, width=420)

    def draw(self, context):
        lay = self.layout
        lay.prop(self, "name")
        lay.prop(self, "connected")
        if self.connected:
            lay.prop(self, "connect")
            col = lay.column(align=True)
            col.label(text="The doorway, in a wall facing -Y (from the 3D cursor:", icon="INFO")
            col.label(text="put it on the wall at the doorway's bottom middle first)")
            lay.prop(self, "wall_y")
            row = lay.row(align=True)
            row.prop(self, "door_x0")
            row.prop(self, "door_x1")
            row = lay.row(align=True)
            row.prop(self, "door_z0")
            row.prop(self, "door_z1")
            lay.label(text="The room behind it (game units; 100 = 1 m)")
        else:
            col = lay.column(align=True)
            col.label(text="A closed room on its own, nothing leading there:", icon="INFO")
            col.label(text="Play starts in it. Add a doorway later by making it again")
            lay.label(text="The room (game units; 100 = 1 m)")
        row = lay.row(align=True)
        row.prop(self, "width")
        row.prop(self, "depth")
        row.prop(self, "height")

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        name = self.name.strip().lower()
        connect = self.connect.strip().lower() if self.connected else ""
        if not re.fullmatch(r"[a-z]+[0-9]+", name) or (self.connected and not re.fullmatch(r"[a-z]+[0-9]+", connect)):
            self.report({"ERROR"}, "Unit names are letters then a number, e.g. rewr1")
            return {"CANCELLED"}
        if self.connected and (self.door_x1 - self.door_x0 < 200 or self.door_z1 - self.door_z0 < 400):
            self.report({"ERROR"}, "The doorway is too small (at least 200 wide and 400 high)")
            return {"CANCELLED"}
        if os.path.isfile(os.path.join(_main_mods_dir(), *_level_path(name).split("\\"))):
            self.report({"ERROR"}, "%s is already in the mods folder" % name)
            return {"CANCELLED"}
        where = ("opening onto %s" % connect) if connect else "on its own"
        _log("New unit %s, %s" % (name, where), clear=True)
        doorway = ["--connect", connect, "--wall-y", self.wall_y,
                   "--door", self.door_x0, self.door_z0, self.door_x1, self.door_z1] if connect else []
        code, out = _run("newunit", "--disc", _disc_path(), name, *doorway,
                         "--install", _main_mods_dir(), "--width", self.width, "--depth", self.depth,
                         "--height", self.height)
        if code or "not written" in out:
            problems = _problems(out)
            last = [ln for ln in out.strip().splitlines() if ln.strip()]
            self.report({"ERROR"}, "Not made: %s (see the %s text)" % (
                problems[0] if problems else (last[-1] if last else "the tool failed"), LOG_NAME))
            return {"CANCELLED"}
        s = context.scene
        s.rewr_version = MAIN
        s.rewr_unit = name
        ok, msg = open_unit(context, name, MAIN)
        if not ok:
            self.report({"ERROR"}, "Made %s in the mods folder, but %s" % (name, msg))
            return {"CANCELLED"}
        self.report({"INFO"}, "Made %s, %s; it is in the mods folder" % (name, where))
        return {"FINISHED"}


class REWR_OT_check_budget(_ToolOperator, bpy.types.Operator):
    """Check whether every object type near this unit gets video memory for its textures
    (as installed; install first to check your changes)"""
    bl_idname = "rewraithed.check_budget"
    bl_label = "Check object memory"

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        unit = context.scene.rewr_open_unit or context.scene.rewr_unit.strip().lower()
        _log("Object video memory near %s" % unit, clear=True)
        code, out = _run("vrambudget", "--disc", _disc_path(), "--install", _mods_dir(), *_layers(), unit)
        over = [ln for ln in out.splitlines() if "OVER" in ln]
        if over:
            self.report({"WARNING"}, over[0].strip())
        else:
            self.report({"INFO"}, "Every object type near %s fits" % unit)
        return {"FINISHED"}


class REWR_OT_launch(_ToolOperator, bpy.types.Operator):
    """Start the game in this unit"""
    bl_idname = "rewraithed.launch"
    bl_label = "Play this unit"

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        s = context.scene
        unit = s.rewr_open_unit or s.rewr_unit.strip().lower()
        cmd = [os.path.join(_game_dir(), _game_exe()), "-area", unit, "-skipmenu", "-skiplogos"]
        if _ver() == LOST:
            cmd += ["-earlierareas", "lost"]
        elif _ver() != MAIN:
            cmd += ["-earlierareas", _ver()]
        if s.rewr_play_material:
            cmd.append("-material")
        if s.rewr_play_abilities:
            cmd += ["-abilities", "0x%X" % ALL_ABILITIES]
        if s.rewr_play_skipcutscene:
            cmd.append("-skipcutscene")
        if s.rewr_play_vramlog:
            cmd.append("-vramlog")
        subprocess.Popen(cmd, cwd=_game_dir())
        self.report({"INFO"}, "Starting the game in %s" % unit)
        return {"FINISHED"}


class REWR_OT_revert(_ToolOperator, bpy.types.Operator):
    """Delete your edited version of this unit from the mods folder, so the game uses the disc's
    again (object files and other units' files stay)"""
    bl_idname = "rewraithed.revert"
    bl_label = "Back to the original"
    bl_options = {"UNDO"}        # Ctrl+Z must not step back past unrecorded changes

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        if not self._ready():
            return {"CANCELLED"}
        unit = context.scene.rewr_open_unit
        if not unit:
            self.report({"ERROR"}, "Open a unit first")
            return {"CANCELLED"}
        removed = []
        for ext in ("drm", "crm"):
            p = os.path.join(_mods_dir(), *_level_path(unit, ext).split("\\"))
            if os.path.isfile(p):
                os.remove(p)
                removed.append(os.path.basename(p))
        _log("Reverted %s: removed %s" % (unit, ", ".join(removed) or "nothing"), clear=True)
        open_unit(context, unit, _ver())
        self.report({"INFO"}, "%s is back to the disc's version" % unit if removed
                    else "%s had no edited version" % unit)
        return {"FINISHED"}


class REWR_OT_show_log(bpy.types.Operator):
    """Show what the tools printed"""
    bl_idname = "rewraithed.show_log"
    bl_label = "Show log"

    def execute(self, context):
        t = bpy.data.texts.get(LOG_NAME) or bpy.data.texts.new(LOG_NAME)
        area = None
        for a in context.screen.areas:
            if a.type == "TEXT_EDITOR":
                area = a
        if area is None:
            # open it in a new window
            bpy.ops.wm.window_new()
            area = bpy.context.window_manager.windows[-1].screen.areas[0]
            area.type = "TEXT_EDITOR"
        area.spaces[0].text = t
        return {"FINISHED"}


# --- panel ----------------------------------------------------------------------

class REWR_PT_panel(bpy.types.Panel):
    bl_label = "Rewraithed"
    bl_idname = "REWR_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Rewraithed"

    def draw(self, context):
        s = context.scene
        lay = self.layout
        problem = _setup_problem()
        if problem:
            lay.label(text=problem, icon="ERROR")
            lay.operator("preferences.addon_show", text="Open preferences").module = _addon_key()
            return

        box = lay.box()
        box.label(text="1. Unit", icon="WORLD")
        row = box.row(align=True)
        row.operator("rewraithed.new_unit", text="New", icon="FILE_NEW")
        row.operator("rewraithed.open_file", text="Open File", icon="FILEBROWSER")
        row = box.row(align=True)
        sub = row.row(align=True)
        sub.enabled = _unit_changed(s)          # nothing to save until it differs from what was opened
        sub.operator("rewraithed.install", text="Save", icon="FILE_TICK")
        sub = row.row(align=True)
        sub.enabled = bool(s.rewr_open_unit)
        sub.operator("rewraithed.save_as", text="Save As...", icon="EXPORT")
        box.separator()
        box.label(text="Load Pre-Existing")
        split = box.split(factor=0.38)
        split.label(text="Game Version:")
        split.prop(s, "rewr_version", text="")
        row = box.row(align=True)
        if len(s.rewr_units):
            row.prop_search(s, "rewr_unit", s, "rewr_units", text="", icon="WORLD")
        else:
            row.prop(s, "rewr_unit", text="")
        row.operator("rewraithed.open_unit", text="Open")
        if s.rewr_open_unit:
            box.label(text="Editing: %s (%s)" % (s.rewr_open_unit, _ver_label(_ver())))
            row = box.row(align=True)
            row.prop(s, "rewr_realm", expand=True)

        if s.rewr_open_unit:
            box = lay.box()
            box.label(text="2. Textures", icon="TEXTURE")
            box.row().prop(s, "rewr_tex_source", expand=True)
            if s.rewr_tex_source == "UNIT":
                box.template_list("REWR_UL_textures", "", s, "rewr_textures", s, "rewr_texture_index", rows=5)
                if 0 <= s.rewr_texture_index < len(s.rewr_textures):
                    it = s.rewr_textures[s.rewr_texture_index]
                    icon = _texture_icon(it.material, tuple(it.rect))
                    if icon:
                        box.template_icon(icon_value=icon, scale=5.0)
            elif _read_texcat() is None:
                box.operator("rewraithed.load_game_textures", icon="IMPORT")
            else:
                box.prop(s, "rewr_tex_area", text="Area")
                box.template_list("REWR_UL_game_textures", "", s, "rewr_game_textures", s,
                                  "rewr_game_texture_index", rows=6)
                if 0 <= s.rewr_game_texture_index < len(s.rewr_game_textures):
                    it = s.rewr_game_textures[s.rewr_game_texture_index]
                    icon = _game_icon(it.name)
                    if icon:
                        box.template_icon(icon_value=icon, scale=5.0)
                    row = box.row()
                    row.alignment = "CENTER"
                    row.label(text="%s  (%dx%d)" % (it.label, it.size[0], it.size[1]))
            row = box.row(align=True)
            row.operator("rewraithed.texture_brush", icon="BRUSH_DATA", text="Texture Brush (Ctrl+T)")
            row.prop(s, "rewr_brush_angle", text="Angle")
            row.operator("rewraithed.refresh_textures", text="", icon="FILE_REFRESH")
            col = box.column(align=True)
            col.label(text="Click or drag: paint", icon="INFO")
            col.label(text="Ctrl+click: take a face's texture", icon="BLANK1")
            col.label(text="R: turn 90°", icon="BLANK1")

            box = lay.box()
            box.label(text="3. Objects", icon="GHOST_ENABLED")
            box.prop(s, "rewr_lib_kind", text="")
            box.template_list("REWR_UL_library", "", s, "rewr_library", s, "rewr_library_index", rows=8)
            if 0 <= s.rewr_library_index < len(s.rewr_library):
                typ = s.rewr_library[s.rewr_library_index].name
                icon = _model_preview(typ)
                if icon:
                    box.template_icon(icon_value=icon, scale=7.0)
                else:
                    box.label(text="No model to show (an effect or helper)", icon="INFO")
                box.label(text="Double-click: add at the 3D cursor", icon="MOUSE_LMB_2X")
            row = box.row(align=True)
            row.label(text="Snap")
            row.prop(s, "rewr_snap", expand=True)
            if s.rewr_snap == "GRID":
                box.prop(s, "rewr_grid")
            row = box.row(align=True)
            row.prop(s, "rewr_labels", toggle=True, icon="SMALL_CAPS")
            row.operator("rewraithed.drop_to_floor", icon="TRIA_DOWN_BAR")
            row.operator("rewraithed.refresh_library", text="", icon="FILE_REFRESH")

            box = lay.box()
            box.label(text="4. Shapes", icon="MESH_CUBE")
            box.template_icon_view(s, "rewr_shape", show_labels=True, scale=5.0, scale_popup=4.0)
            row = box.row()
            row.alignment = "CENTER"
            row.label(text=next(n for k, n, _, _ in SHAPES if k == s.rewr_shape))
            col = box.column(align=True)
            col.prop(s, "rewr_shape_size", text="Size (W, D, H; 100 = 1 m)")
            if s.rewr_shape == "STAIRS":
                col.prop(s, "rewr_shape_steps")
            row = box.row(align=True)
            row.operator("rewraithed.shape_tool", icon="MESH_CUBE")
            row.prop(s, "rewr_shape_angle", text="Angle")
            box.prop(s, "rewr_shape_skip_base")
            col = box.column(align=True)
            col.label(text="Click: place (outlined under the mouse)", icon="INFO")
            col.label(text="It takes the texture brush's texture", icon="BLANK1")
            col.label(text="R: turn 90°", icon="BLANK1")

            box = lay.box()
            box.label(text="5. Into the game", icon="PLAY")
            box.operator("rewraithed.check_budget", icon="MEMORY")
            col = box.column(align=True)
            col.operator("rewraithed.launch", icon_value=_play_icon())
            row = col.row(align=True)
            row.prop(s, "rewr_play_material", toggle=True)
            row.prop(s, "rewr_play_abilities", toggle=True)
            row = col.row(align=True)
            row.prop(s, "rewr_play_skipcutscene", toggle=True)
            row.prop(s, "rewr_play_vramlog", toggle=True)
            row = box.row()
            row.alert = True                      # red: it throws your version away
            row.operator("rewraithed.revert", icon="LOOP_BACK")
        lay.operator("rewraithed.show_log", icon="TEXT")


class REWR_UnitItem(bpy.types.PropertyGroup):
    pass


class REWR_LibraryItem(bpy.types.PropertyGroup):
    kind: StringProperty()
    count: IntProperty()


class REWR_UL_library(bpy.types.UIList):
    """Every object type in the game; type in the search box to find one"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        split = layout.split(factor=0.8)
        name = split.row()
        name.alignment = "LEFT"
        op = name.operator("rewraithed.pick_type", text=item.name, icon=KIND_ICON.get(item.kind, "OBJECT_DATA"),
                           emboss=False)
        op.library_index = index
        count = split.row()
        count.alignment = "RIGHT"
        count.label(text="%d" % item.count)

    def filter_items(self, context, data, propname):
        items = getattr(data, propname)
        kind = context.scene.rewr_lib_kind
        want = self.filter_name.lower()
        flags = []
        for it in items:
            ok = (kind == "ALL" or it.kind == kind) and (not want or want in it.name.lower())
            flags.append(self.bitflag_filter_item if ok else 0)
        return flags, []


CLASSES = (RewraithedPreferences, REWR_UnitItem, REWR_LibraryItem, REWR_UL_library, REWR_TextureItem,
           REWR_UL_textures, REWR_GameTextureItem, REWR_UL_game_textures, REWR_OT_load_game_textures,
           REWR_OT_texture_brush, REWR_OT_refresh_textures, REWR_OT_shape_tool, REWR_OT_open_unit,
           REWR_OT_open_file, REWR_OT_pick_type, REWR_OT_add_object,
           REWR_OT_drop_to_floor, REWR_OT_refresh_library, REWR_OT_install, REWR_OT_save_as, REWR_OT_new_unit,
           REWR_OT_check_budget,
           REWR_OT_launch, REWR_OT_revert, REWR_OT_show_log, REWR_PT_panel)

SCENE_PROPS = ("rewr_version", "rewr_unit", "rewr_units", "rewr_open_unit", "rewr_realm", "rewr_library", "rewr_library_index",
               "rewr_lib_kind", "rewr_snap", "rewr_grid", "rewr_play_material", "rewr_play_abilities", "rewr_labels",
               "rewr_play_skipcutscene", "rewr_play_vramlog", "rewr_textures", "rewr_texture_index",
               "rewr_brush_angle", "rewr_tex_source", "rewr_tex_area", "rewr_game_textures",
               "rewr_game_texture_index", "rewr_shape", "rewr_shape_size", "rewr_shape_steps",
               "rewr_shape_angle", "rewr_shape_skip_base")


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    S = bpy.types.Scene
    S.rewr_unit = StringProperty(name="Unit", default="city9",
                                 description="Unit to open: click to pick from every unit in the game, or type to search")
    S.rewr_open_unit = StringProperty(name="Open unit")
    S.rewr_units = CollectionProperty(type=REWR_UnitItem)
    S.rewr_version = EnumProperty(name="Game Version", items=_version_items, update=_version_update,
                                  description="Which game's units to open: the port's own, a prototype's "
                                              "(extract them with the launcher's Load Earlier Areas) or the "
                                              "Lost Levels (the launcher's Load Lost Levels)")
    S.rewr_library = CollectionProperty(type=REWR_LibraryItem)
    S.rewr_library_index = IntProperty(name="Object type")
    S.rewr_textures = CollectionProperty(type=REWR_TextureItem)
    S.rewr_texture_index = IntProperty(name="Texture", description="The brush's texture")
    S.rewr_shape = EnumProperty(name="Shape", items=_shape_items, update=_shape_update,
                                description="The shape Place Shapes builds")
    S.rewr_shape_size = IntVectorProperty(name="Size", size=3, default=(512, 512, 512), min=16, max=20000,
                                          description="Width (X), depth (Y) and height (Z) in game units; 100 = 1 m")
    S.rewr_shape_steps = IntProperty(name="Steps", default=STAIR_STEPS, min=2, max=32)
    S.rewr_shape_angle = FloatProperty(name="Angle", subtype="ANGLE", unit="ROTATION", min=0.0,
                                       max=math.radians(360.0), step=100, precision=0,
                                       description="How far the shape turns about the vertical, clockwise seen "
                                                   "from above (0 to 360 degrees; R adds 90 while placing)")
    S.rewr_shape_skip_base = BoolProperty(name="No bottom face", default=True,
                                          description="Leave out a shape's bottom face (it stands on the ground "
                                                      "and is never seen); turn off for shapes in the air")
    S.rewr_tex_source = EnumProperty(
        name="Textures", update=_tex_source_update, items=[("UNIT", "This unit", "The textures this unit's faces use"),
                                ("GAME", "All Textures", "Every texture of the game's units: one from "
                                                       "elsewhere is added to this unit's video memory on Save")])
    S.rewr_tex_area = EnumProperty(name="Area", items=_area_items, update=_tex_area_update,
                                   description="Which area's textures to list")
    S.rewr_game_textures = CollectionProperty(type=REWR_GameTextureItem)
    S.rewr_game_texture_index = IntProperty(name="Texture", description="The brush's texture")
    S.rewr_brush_angle = FloatProperty(name="Angle", subtype="ANGLE", unit="ROTATION", min=0.0,
                                       max=math.radians(360.0), step=100, precision=0,
                                       description="How far the brush's texture turns, clockwise, from upright "
                                                   "(0 to 360 degrees; R adds 90 while painting)")
    S.rewr_lib_kind = EnumProperty(
        name="Show", description="Which kind of object the library lists",
        items=[("ALL", "Everything", "Every object type", "NONE", 0)] +
              [(k, label, label, icon, i + 1) for i, (k, _, icon, label) in enumerate(KINDS) if k != "marker"])
    S.rewr_snap = EnumProperty(
        name="Snap", update=_snap_update, default="GRID",
        items=[("OFF", "Off", "Move freely"),
               ("GRID", "Grid", "Moving snaps to the grid, turning to 15 degree steps"),
               ("SURFACE", "Surface", "Moving sticks to the ground and walls under the mouse")])
    S.rewr_grid = FloatProperty(name="Grid size (m)", default=0.5, min=0.05, max=10.0, update=_snap_update,
                                description="Grid spacing; 1 m is 100 game units")
    S.rewr_realm = EnumProperty(name="Realm", items=[("MATERIAL", "Material", "Show the material realm"),
                                                     ("SPECTRAL", "Spectral", "Show the spectral realm")],
                                update=_realm_update)
    S.rewr_play_material = BoolProperty(name="Material", description="Start in the material realm")
    S.rewr_play_abilities = BoolProperty(name="All abilities",
                                         description="Raziel starts with every ability, Reaver and glyph "
                                                     "(swimming, wall climbing, passing barriers...)")
    S.rewr_labels = BoolProperty(name="Labels", default=True, update=_redraw_views,
                                 description="Show each object's name in a box above it")
    S.rewr_play_skipcutscene = BoolProperty(
        name="No cutscenes",
        description="Skip every cutscene: scenes play out too fast to see (so doors, enemies and the rest "
                    "end up as the scene leaves them) and script-started movies are left out")
    S.rewr_play_vramlog = BoolProperty(name="Memory log",
                                       description="Log object video memory to vram.log next to the game")
    bpy.types.UI_MT_button_context_menu.prepend(_list_context_menu)
    bpy.app.handlers.load_post.append(_on_load)
    for hs in (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        hs.append(_on_edit)
    bpy.app.timers.register(_startup, first_interval=0.5)
    _LABELS["handle"] = bpy.types.SpaceView3D.draw_handler_add(_draw_labels, (), "WINDOW", "POST_PIXEL")
    # Ctrl+T: the texture brush, in Object Mode (Blender uses it only in Edit Mode, to triangulate)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc is not None:
        km = kc.keymaps.new(name="Object Mode", space_type="EMPTY")
        _KEYMAPS.append((km, km.keymap_items.new("rewraithed.texture_brush", "T", "PRESS", ctrl=True)))


def _fill_scene_lists():
    """The unit and library lists, from the game's object list (built the first time)."""
    if _setup_problem() is None and bpy.context.scene is not None:
        try:
            _load_catalog()
        except Exception as ex:
            print("rewraithed: could not read the object list: %s" % ex)


def _startup():
    _fill_scene_lists()
    return None          # once


@persistent
def _on_load(_):
    # a new or opened .blend has its own scene, without the lists
    bpy.app.timers.register(_startup, first_interval=0.1)


def unregister():
    for km, ki in _KEYMAPS:
        km.keymap_items.remove(ki)
    _KEYMAPS.clear()
    if _SHAPE_PREVIEW["handle"] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_SHAPE_PREVIEW["handle"], "WINDOW")
        _SHAPE_PREVIEW["handle"] = None
    if _LABELS["handle"] is not None:
        bpy.types.SpaceView3D.draw_handler_remove(_LABELS["handle"], "WINDOW")
        _LABELS["handle"] = None
    bpy.types.UI_MT_button_context_menu.remove(_list_context_menu)
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
    for hs in (bpy.app.handlers.depsgraph_update_post, bpy.app.handlers.undo_post, bpy.app.handlers.redo_post):
        if _on_edit in hs:
            hs.remove(_on_edit)
    if bpy.app.timers.is_registered(_recheck_changes):
        bpy.app.timers.unregister(_recheck_changes)
    if bpy.app.timers.is_registered(_startup):
        bpy.app.timers.unregister(_startup)
    if _PREVIEWS["coll"] is not None:
        bpy.utils.previews.remove(_PREVIEWS["coll"])
        _PREVIEWS["coll"] = None
    S = bpy.types.Scene
    for p in SCENE_PROPS:
        if hasattr(S, p):
            delattr(S, p)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)


if __name__ == "__main__":
    register()
