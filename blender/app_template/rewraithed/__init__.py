"""Rewraithed Editor: the application template its Blender starts with.

rewraithed-editor.exe (next to the game) runs editor/blender/blender.exe
with --app-template rewraithed. Blender keeps its whole interface; this
template only turns the Rewraithed add-on on (it is in the portable
Blender's own add-ons, so there is nothing to install), shows the splash
(splash.png here), and opens each new or loaded file with the 3D view's
sidebar on the Rewraithed tab. The add-on finds the game folder and its
tools from where the editor is (rewraithed_editor._bundle_dir).
"""

import addon_utils
import bpy
from bpy.app.handlers import persistent

ADDON = "rewraithed_editor"
TAB = "Rewraithed"


def _show_tab():
    """Every 3D view's sidebar open, on the Rewraithed tab."""
    wm = bpy.context.window_manager
    for window in wm.windows if wm else ():
        for area in window.screen.areas:
            if area.type != "VIEW_3D":
                continue
            area.spaces.active.show_region_ui = True
            for region in area.regions:
                if region.type == "UI":
                    try:
                        region.active_panel_category = TAB
                    except (AttributeError, TypeError, ValueError):
                        pass
    return None


@persistent
def _on_load(_):
    # the sidebar's tabs exist once the window has drawn
    bpy.app.timers.register(_show_tab, first_interval=0.2)


def register():
    loaded, enabled = addon_utils.check(ADDON)
    if not enabled:
        # templates register before the add-ons' folders are on Python's path
        bpy.utils.refresh_script_paths()
        addon_utils.enable(ADDON, default_set=True, persistent=True)
    if _on_load not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load)
    bpy.app.timers.register(_show_tab, first_interval=0.5)


def unregister():
    if _on_load in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load)
