# Rewraithed level editor for Blender

A panel in Blender for editing the game's levels. You open a unit (a piece of a level,
like `city9`), change it in Blender, and press **Install into the game**. The next
time the game loads that unit, it shows your version. Your changes go into the `mods`
folder next to `rewraithed.exe`; the game disc is never changed.

## Rewraithed Editor (no setup)

Rewraithed Editor is this editor ready to run, with no Blender of your own: an unchanged
portable Blender with the add-on already on, which opens with the **Rewraithed** tab
showing. Unzip its download into the game's folder, so that `rewraithed-editor.exe`
and its `editor` folder sit next to `rewraithed.exe`, then start
`rewraithed-editor.exe` (or the launcher's **Open Rewraithed Editor**). It finds the
game folder and its tools by itself; its Blender settings stay in
`editor/blender/portable`, apart from any Blender you have installed.

It is built by `tools/make_editor.ps1` in the rewraithed repository, from Blender's
official zip, the add-on, the application template in `app_template/rewraithed` and
`editor/leveldump`.

To use your own Blender instead, set it up as below.

## Setting it up (once)

1. Blender 4.2 or newer (tested with 5.3).
2. *Edit > Preferences > Add-ons*, the arrow menu at the top right, **Install from Disk...**,
   and pick `editor/blender/rewraithed_editor.py`. Tick the add-on to turn it on.
3. Open the add-on's settings (the arrow next to its name) and fill in:
   * **Game folder**: the folder with `rewraithed.exe` (for example `build/Debug`).
   * **Disc image**: the game's disc image. Leave it empty if the Retail one is in
     `<game folder>/disc/` (or, without it, the July 14 prototype's in
     `<game folder>/proto/1999-07-14/`, where the launcher's *Load Earlier Areas*
     unpacks it): the editor plays the game of the disc it reads.
   * **Editor tools**: the `editor/leveldump` folder of the repository.
   It says **Ready** when everything is found.
4. In the 3D view, press **N** and pick the **Rewraithed** tab.

## Editing a unit

### 1. Open it

**Game Version** picks whose units you edit: **Retail**, the port's own game (**July 14
game** when the disc is the July 14 prototype's), or one of the prototypes the launcher
extracted (*Load Earlier Areas*), by date, the July 14 prototype's (**Jul 14, 1999**)
among them, or the **Lost Levels** the launcher converted from Soul Reaver 1 & 2
Remastered (*Load Lost Levels*). The
unit box then lists that version's units, and **Play this unit** starts the game with
that prototype's maps (or the Lost Levels). Edits of a prototype's units go in its own
folder (`proto/<date>/mods`), and edits of the Lost Levels in `lost/mods`, so they never
mix with the main game's.

Click the unit box to pick from every unit in the game (type part of a name, like
`under`, to narrow the list), then press **Open**. This clears what the
editor loaded before, so unsaved Blender changes to the previous unit are lost. If you
already installed an edited version of the unit, that version opens, so your changes
build on each other.

The first time, it also reads every object type in the game for the library (a few
seconds).

You get three collections:

| collection | what it is |
|---|---|
| `city9 material` | the terrain as it looks in the material realm |
| `city9 spectral` | the same terrain in the spectral realm |
| `city9 objects` | enemies, objects and Raziel's start, each drawn as its model |

The **Material / Spectral** buttons switch which terrain you see. The unit opens
textured and lit the way the game draws it (each texture tinted by the vertex colours,
sharp pixels). If the textures disappear, switch the 3D view back to *Material
Preview* (the third sphere at the top right). Fly through with **Shift+`**
(W/A/S/D, mouse to look) or use the numpad keys for views from above.

Each object shows as its own model in its own colour, with its name in a box above
it (orange when selected; far away ones fade out, and **Labels** turns them off), and a
small pointer on the ground showing which way it faces. Raziel's start is green,
effects with nothing to see (flames, sounds, helpers) are white diamonds, and the
unit's path and camera markers are small grey diamonds. Some objects float a little
above the floor; that's where the game puts them, and they drop when they appear.

### 2. Change things

**Terrain, material realm** (`material` collection):
* Move vertices in Edit Mode (Tab) to reshape the ground and walls.
* Add or delete geometry: extrude, delete faces, add new pieces. New faces copy their
  texture from the face next to them.
* Change textures with the **Texture Brush** (*2. Textures*, or **Ctrl+T** in the
  3D view): pick a texture in the
  palette (every texture the unit's faces use, the most used first) or Ctrl+click a
  face to take its texture, then click or drag over faces to paint it. Each face (with
  the other half of its quad) gets the whole texture, laid flat on it, upright on
  walls; **Angle** turns it clockwise, 0 to 360 degrees; **R** adds 90. Esc or right click stops; Ctrl+Z
  undoes a whole painting session. Show the material realm to paint: the spectral
  realm draws the same textures.
* **All Textures** lists every texture of the game's units, by area. The game doesn't
  name its textures, so each is named after its area and numbered, the most used
  first (`under_001`); the list's filter finds a name or a unit that uses it. **Load the game's textures** cuts them out once (a few
  seconds, into `editor-work/textures`). One from another unit is added to this
  unit's video memory when you save, like a picture of your own; a unit has room for
  a limited number of them.
* Build with **Shapes** (*4. Shapes*), the way Quake-era editors build with brushes:
  block, slab, ramp, stairs, corner, pillar, column, pyramid, spike, arch, doorway
  and curve (a quarter pipe). Pick one, set its size in game units (100 = 1 m; each
  shape starts at a sensible size) and its **Angle**, then **Place Shapes** and click
  the ground, a wall or a ceiling: the shape is outlined under the mouse, stands on
  floors, backs onto walls and hangs from ceilings; **R** turns it 90 degrees, Esc or
  right click stops, Ctrl+Z undoes a whole placing session. It becomes part of the
  terrain it was placed on, with the texture brush's texture (else the one of the face
  it stands on) fitted to each face and that face's light. Save builds it in with
  collision, like any new geometry; the spectral realm gets it after the reload.
  **No bottom face** leaves out the side that sits on the ground.
* By hand: give faces one of the `tex_...` materials and move their UVs. For a new
  picture, use an ordinary material with an image texture (a PNG).
* Paint vertex colours (Vertex Paint mode) for lighting.

**Terrain, spectral realm** (`spectral` collection): move vertices and paint colours,
but don't add or delete anything here. If you added or deleted geometry in the
material realm, install that first; after the reload, the spectral realm has the new
geometry and you can shape it.

**Objects** (`objects` collection):
* Click an object, then **G** to move it and **R** to turn it. Turning only goes
  around the vertical axis, the way the game turns them.
* **X** deletes it.
* **Shift+D** copies it, with all its settings.

**The object library** (*3. Objects*) lists every object type in the game (375 of
them), with how many the game has. Pick a kind at the top (creatures, bosses,
objects, effects, Raziel's start) or type part of a name in the search box at the
bottom of the list. Hovering over a type says where the game uses it; clicking it
shows a picture of its model below the list. To place one:

1. **Shift+right-click** on the ground where you want it; this puts the 3D cursor
   (the red and white ring) there.
2. **Double-click** the type in the list, or right-click it and pick **Add ... at the
   3D cursor**. It appears standing on the floor, selected, so **G** and **R** move
   and turn it straight away.

A type the unit doesn't have yet is copied, with its files, from a unit that has one
when you install. It keeps its behaviour, but not its patrol route.

**Snapping**, below the library:
* **Grid**: moving snaps to a grid (set its size: 0.5 m is 50 game units) and turning
  goes in 15 degree steps. Works in Edit Mode on the terrain too.
* **Surface**: a moved object sticks to the floor or wall under the mouse.
* **Off**: move freely.
* **Drop to floor** stands the selected objects on the terrain under them.
* **Ctrl+Z** undoes the last thing you did, including adding an object or opening a
  unit.
* The refresh button reads the list of object types again; you only need it after
  installing units with types the game didn't have there before.

Rules that keep the level loading:
* Don't rename or join objects in the `material` and `spectral` collections.
* Don't leave holes: the game can crash when Raziel walks into a gap in the walls or
  floor.
* Keep portals (the `portal...` objects, the doorways to other units) where they are.

### 4. Into the game

* **Install into the game** writes the unit, checks it, and reloads it in Blender.
  Problems show at the bottom of the window and in the **Rewraithed log** text
  (**Show log**). A unit that fails its checks is not written.
* **Check object memory**: every kind of enemy or object near a unit needs its own
  share of a small piece of video memory, shared with the units next to it. When it
  runs out, enemies show with scrambled textures. Install already runs this check and
  warns you; a message like "city19 ... OVER, no room for hunter" means there are too
  many *different kinds* nearby. More of a kind already there costs nothing.
* **Play this unit** starts the game in the unit. The buttons below it start it in the
  material realm, give Raziel every ability, Reaver and glyph (**All abilities**:
  swimming is needed for some units, such as `city20` in the material realm), skip every cutscene (**No cutscenes**), or write a memory log (`vram.log`).
  Starting in a unit needs Raziel's start in it. Not every original unit has one
  (`city19` and `city20` don't), so add one from the library (*Raziel's start*), or
  walk in from a neighbour.
* **Back to the original** deletes your version of the unit, so the game uses the
  disc's again.

## Where things are

* Your edited units: `<game folder>/mods/kain2/area/<area>/bin/<unit>.drm` (and `.crm`
  for textures). Object files copied for new enemies go to `mods/kain2/object/`. A
  prototype's edits: `<game folder>/proto/<date>/mods/`, and the Lost Levels':
  `<game folder>/lost/mods/`, laid out the same way.
* The editor's working files: `<game folder>/editor-work/` (safe to delete).
* Back up the `mods` folder to keep a version of your work, and empty it to go back to
  the original game.

## What it can't do yet

* Make new doorways between existing units (the command-line tool `units.py` can;
  see `../leveldump/README.md`). **New** makes a new unit, on its own or behind a
  doorway into an existing one.
* Edit what enemies do (patrols, scripts). Enemies from the library keep their
  behaviour but have no patrol route.
* Show objects with their textures (they're drawn in one colour each).
* Turn or move a whole unit.
