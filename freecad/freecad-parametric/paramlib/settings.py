"""Configuration: defaults, the configuration file and command line overrides."""

import json
import os
import sys

from .params import expand_values, normalize_parameters, split_derived

DEFAULT_SETTINGS = {
    "freecad": "~/AppImages/freecad.appimage",
    "freecadcmd": None,
    "document": "parametric.FCStd",
    "body": "Boomerang",
    "varset": "Vars",
    "output_dir": "output",
    "name_template": "{body}_{params}",
    "purge": False,
    "formats": ["stl"],
    "tolerance": 0.1,
    "render": False,
    "view": "top",
    "display_mode": "Flat Lines",
    "image_size": [1200, 900],
    "background": "White",
    "margin": 0.03,
    "montage": False,
    "same_scale": False,
    "tile_width": 400,
    "parameters": {},
}

# Keys whose values are paths, resolved relative to the config file.
PATH_KEYS = ("document", "output_dir")

MESH_FORMATS = ("stl", "obj", "ply", "off", "amf", "3mf")
CAD_FORMATS = ("step", "stp", "iges", "igs", "brep", "brp")
VIEWS = ("top", "bottom", "front", "rear", "left", "right", "iso")
DISPLAY_MODES = ("Flat Lines", "Shaded", "Wireframe", "Points")

CONFIG_HELP = """\
Configuration file (default: conf.json in the current directory)
================================================================

A JSON object. Every key is optional; command line switches override the
values from the file. Relative paths are resolved relative to the directory
containing the configuration file.

{
    "freecad":       "~/AppImages/freecad.appimage",  FreeCAD executable (GUI or AppImage)
    "freecadcmd":    null,                 headless executable; derived from "freecad" if null
    "document":      "parametric.FCStd",   FreeCAD document to load
    "body":          "Boomerang",          name or label of the object to export
    "varset":        "Vars",               name or label of the VarSet (or Spreadsheet)
    "output_dir":    "output",             where exported files and images go
    "name_template": "{body}_{params}",    output file name without extension
    "purge":         false,                empty the output directory before "variants" runs
    "formats":       ["stl"],              any of: stl obj ply off amf 3mf step iges brep
    "tolerance":     0.1,                  mesh tessellation tolerance in mm
    "render":        false,                also render a PNG image of every variant
    "view":          "top",                top bottom front rear left right iso
    "display_mode":  "Flat Lines",         Flat Lines, Shaded, Wireframe or Points
    "image_size":    [1200, 900],          width and height of rendered images
    "background":    "White",              background colour of rendered images
    "margin":        0.03,                 border around the part, as a fraction of the image size
    "montage":       false,                also make an overview image of all renders (implies "render")
    "tile_width":    400,                  width of each render in the overview image
    "same_scale":    false,                draw all variants at one scale, so that the largest
                                           fills its image; otherwise each fills its own
    "parameters": {
        "elbow_angle": {"min": 60, "max": 90, "step": 5},
        "arm_width":   [23, 27, 30],
        "thickness":   4
    }
}

Parameters
----------
"parameters" maps VarSet property names to the values to try. Every
combination (the cross product) of the values is computed. A value can be
  * a list of values:              [23, 27, 30]
  * a range:                       {"min": 60, "max": 90, "step": 5}
                                   (max is inclusive if reached by the steps;
                                   floats are allowed)
  * a single value:                4  or  "4 mm"
  * an expression:                 "= elbow_outer_radius - 30 mm"
                                   (a string starting with "="; the value is
                                   computed by FreeCAD from other properties)
Expressions use FreeCAD's syntax (units, functions such as min, max, sqrt,
references to any property of the document) and don't add combinations:
    "elbow_outer_radius": [80, 90, 100],
    "elbow_inner_radius": "= elbow_outer_radius - 30 mm"
gives three variants. {params} in file names contains only the varied
parameters; the computed value is available as {elbow_inner_radius}.
On the command line: -s 'elbow_inner_radius==elbow_outer_radius - 30 mm'.

A parameter set to a plain value replaces an expression the document may have
for it. "show" marks the properties that have one.

Use "./parametric.py show" to list the parameters available in the document,
or "./parametric.py show --template" to print a configuration skeleton.

The old list format is still accepted, both for the whole file and for the
"parameters" entry:
    [ ["elbow_angle", 60, 90, 5], ["arm_width", [23, 27, 30]] ]

Name template fields
--------------------
  {body}    lower-case label of the exported object, e.g. "boomerang"
  {params}  all parameters, e.g. "elbow_angle_60_arm_width_23"
  {index}   running number of the variant, starting at 0
  {<name>}  the value of an individual parameter, e.g. {elbow_angle}
            (for a derived parameter, the value FreeCAD computed)
"""


def load_config(path, required):
    if not os.path.exists(path):
        if required:
            sys.exit(f"error: configuration file {path!r} not found")
        return {}, os.getcwd()
    with open(path) as f:
        try:
            conf = json.load(f)
        except json.JSONDecodeError as e:
            sys.exit(f"error: {path}: {e}")
    if isinstance(conf, list):  # old format: only the parameter list
        conf = {"parameters": conf}
    unknown = set(conf) - set(DEFAULT_SETTINGS)
    if unknown:
        sys.exit(f"error: {path}: unknown keys {sorted(unknown)} "
                 "(see './parametric.py config-help')")
    return conf, os.path.dirname(os.path.abspath(path))


def build_settings(args):
    conf, base = load_config(args.config, required=args.config_given)
    settings = dict(DEFAULT_SETTINGS)
    settings.update(conf)
    for key in PATH_KEYS:
        settings[key] = os.path.join(base, os.path.expanduser(settings[key]))

    # Command line overrides.
    for key in ("freecad", "freecadcmd", "document", "body", "varset"):
        if getattr(args, key, None) is not None:
            settings[key] = getattr(args, key)
    for key in ("output_dir", "name_template", "formats", "tolerance",
                "view", "display_mode", "background", "image_size", "margin", "tile_width"):
        if getattr(args, key, None) is not None:
            settings[key] = getattr(args, key)
    if getattr(args, "render", False):
        settings["render"] = True
    if getattr(args, "montage", False):
        settings["montage"] = True
    if getattr(args, "same_scale", False):
        settings["same_scale"] = True
    if getattr(args, "purge", False):
        settings["purge"] = True
    if settings["montage"]:
        settings["render"] = True
    if settings["tile_width"] < 50:
        sys.exit(f"error: tile width must be at least 50 pixels, not {settings['tile_width']}")
    if getattr(args, "no_export", False):
        settings["formats"] = []

    try:
        params = normalize_parameters(settings["parameters"])
        for name, spec in getattr(args, "set", None) or []:
            params[name] = expand_values(name, spec)
        settings["parameters"], settings["derived"] = split_derived(params)
    except ValueError as e:
        sys.exit(f"error: {e}")

    for key in ("document", "output_dir"):
        settings[key] = os.path.abspath(os.path.expanduser(settings[key]))
    settings["formats"] = [f.lower().lstrip(".") for f in settings["formats"]]
    bad = [f for f in settings["formats"] if f not in MESH_FORMATS + CAD_FORMATS]
    if bad:
        sys.exit(f"error: unsupported format(s) {bad}; "
                 f"choose from {', '.join(MESH_FORMATS + CAD_FORMATS)}")
    if not 0 <= settings["margin"] < 0.5:
        sys.exit(f"error: margin must be between 0 and 0.5, not {settings['margin']}")
    if settings["view"] not in VIEWS:
        sys.exit(f"error: unknown view {settings['view']!r}; choose from {', '.join(VIEWS)}")
    if settings["display_mode"] not in DISPLAY_MODES:
        sys.exit(f"error: unknown display mode {settings['display_mode']!r}; "
                 f"choose from {', '.join(DISPLAY_MODES)}")
    return settings
