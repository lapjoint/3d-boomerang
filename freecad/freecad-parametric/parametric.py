#!/usr/bin/env python3
"""Generate variants of a parametric FreeCAD part.

This single file plays two roles:

* Run with a normal Python interpreter, it is a command line tool. It parses
  the arguments, merges them with the configuration file and launches FreeCAD
  (headless via ``freecadcmd``, or the GUI under ``xvfb-run`` when images are
  rendered) with this same file as the script.
* Run inside FreeCAD, it reads the job description from the environment
  variable PARAMETRIC_JOB and does the actual work.

Run ``./parametric.py --help`` or ``./parametric.py config-help`` for usage.
"""

import argparse
import itertools
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time

JOB_ENV = "PARAMETRIC_JOB"

log = logging.getLogger("parametric")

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


# ---------------------------------------------------------------------------
# Logging (shared by the front end and the worker)
# ---------------------------------------------------------------------------

class MessageFormatter(logging.Formatter):
    """INFO messages as they are, the other levels with a prefix on every
    line ("debug: ...", "warning: ...", "error: ...")."""

    def format(self, record):
        text = super().format(record)
        if record.levelno == logging.INFO:
            return text
        prefix = record.levelname.lower() + ": "
        return "\n".join(prefix + line for line in text.splitlines())


def log_level(verbosity):
    """-v/-q count to a level: 0 is INFO, 1 DEBUG, -1 WARNING, -2 ERROR."""
    return max(logging.DEBUG, min(logging.ERROR, logging.INFO - 10 * verbosity))


def setup_logging(stream, verbosity):
    """Send our log messages to ``stream``, independent of the root logger
    (which FreeCAD or an add-on may have configured)."""
    for handler in list(log.handlers):
        log.removeHandler(handler)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(MessageFormatter())
    log.addHandler(handler)
    log.setLevel(log_level(verbosity))
    log.propagate = False


# ---------------------------------------------------------------------------
# Parameter handling (no FreeCAD needed)
# ---------------------------------------------------------------------------

def frange(low, high, step):
    """Like range(), but also for floats, and ``high`` is inclusive.

    A small tolerance makes float ranges such as 0..1 step 0.1 include 1.0
    despite rounding errors.
    """
    if step == 0:
        raise ValueError("step must not be 0")
    if all(isinstance(v, int) for v in (low, high, step)):
        return list(range(low, high + (1 if step > 0 else -1), step))
    eps = abs(step) * 1e-9
    values = []
    i = 0
    while True:
        value = round(low + i * step, 10)
        if (step > 0 and value > high + eps) or (step < 0 and value < high - eps):
            return values
        values.append(value)
        i += 1


def is_expression(spec):
    """A string starting with "=" is a FreeCAD expression, e.g. "= a - 30 mm"."""
    return isinstance(spec, str) and spec.lstrip().startswith("=")


def expand_values(name, spec):
    """Turn one parameter specification into a list of values."""
    if is_expression(spec):
        return [spec.lstrip()]
    if isinstance(spec, dict):
        try:
            return frange(spec["min"], spec["max"], spec.get("step", 1))
        except KeyError as e:
            raise ValueError(f"parameter {name!r}: range needs 'min' and 'max'") from e
    if isinstance(spec, list):
        if any(is_expression(v) for v in spec):
            raise ValueError(f"parameter {name!r}: an expression must be given on its "
                             "own, not in a list")
        return spec
    return [spec]


def split_derived(params):
    """Separate {name: [values]} into the varied parameters and the derived ones.

    Returns ({name: [values]}, {name: expression without the "="}).
    """
    varied, derived = {}, {}
    for name, values in params.items():
        if len(values) == 1 and is_expression(values[0]):
            expr = values[0].lstrip()[1:].strip()
            if not expr:
                raise ValueError(f"parameter {name!r}: empty expression")
            derived[name] = expr
        else:
            varied[name] = values
    return varied, derived


def normalize_parameters(params):
    """Accept the dict format and the old list format; return {name: [values]}."""
    if isinstance(params, dict):
        return {name: expand_values(name, spec) for name, spec in params.items()}
    result = {}
    for entry in params:
        if len(entry) == 2:
            name, values = entry
            result[name] = expand_values(name, values)
        elif len(entry) == 4:
            name, low, high, step = entry
            result[name] = frange(low, high, step)
        else:
            raise ValueError(f"cannot understand parameter entry {entry!r}")
    return result


def enumerate_combinations(params):
    """Yield every combination of {name: [values]} as a dict {name: value}."""
    names = list(params)
    for values in itertools.product(*(params[n] for n in names)):
        yield dict(zip(names, values))


def name_for_dict(d):
    return "_".join(f"{k}_{v}" for k, v in d.items())


def parse_assignment(text):
    """Parse NAME=VALUES from the command line.

    VALUES can be a single value, a comma separated list (23,27,30), a
    range MIN:MAX[:STEP] or an expression starting with "=" (NAME==EXPR).
    Numbers are converted, everything else stays text.
    """
    if "=" not in text:
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {text!r}")
    name, value = text.split("=", 1)
    if is_expression(value):  # NAME==EXPRESSION
        return name.strip(), value

    def number(s):
        for conv in (int, float):
            try:
                return conv(s)
            except ValueError:
                pass
        return s

    if ":" in value:
        parts = [number(p) for p in value.split(":")]
        if len(parts) not in (2, 3):
            raise argparse.ArgumentTypeError(f"range must be MIN:MAX[:STEP], got {value!r}")
        spec = {"min": parts[0], "max": parts[1]}
        if len(parts) == 3:
            spec["step"] = parts[2]
        return name.strip(), spec
    if "," in value:
        return name.strip(), [number(p) for p in value.split(",")]
    return name.strip(), number(value)


# ---------------------------------------------------------------------------
# Command line front end (runs in a normal Python interpreter)
# ---------------------------------------------------------------------------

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


def freecad_command(settings, gui):
    exe = os.path.expanduser(settings["freecad"])
    if not gui and settings.get("freecadcmd"):
        return [os.path.expanduser(settings["freecadcmd"])]
    if exe.lower().endswith(".appimage"):
        return [exe] if gui else [exe, "freecadcmd"]
    if gui:
        return [exe]
    # Look for freecadcmd next to the GUI executable, then on the PATH.
    for name in ("freecadcmd", "FreeCADCmd"):
        candidate = os.path.join(os.path.dirname(exe), name)
        if os.path.exists(candidate):
            return [candidate]
        if shutil.which(name):
            return [shutil.which(name)]
    sys.exit("error: cannot find freecadcmd; set 'freecadcmd' in the config "
             "or use --freecadcmd")


def run_in_freecad(settings, command, verbosity, gui=False):
    if not os.path.exists(settings["document"]):
        sys.exit(f"error: document {settings['document']!r} not found")
    job = dict(settings, command=command, verbosity=verbosity)
    cmd = freecad_command(settings, gui) + [os.path.abspath(__file__)]
    if gui:
        if not os.environ.get("PARAMETRIC_USE_DISPLAY"):
            if not shutil.which("xvfb-run"):
                sys.exit("error: rendering needs xvfb-run (package xvfb)")
            cmd = ["xvfb-run", "-a"] + cmd
    # The worker reports through its own pipe, so FreeCAD's chatter on
    # stdout/stderr can neither interleave with nor hide our messages.
    read_fd, write_fd = os.pipe()
    env = dict(os.environ, **{JOB_ENV: json.dumps(job), FD_ENV: str(write_fd)})
    quiet = verbosity < 2
    log.debug("running %s", " ".join(cmd))
    proc = subprocess.Popen(cmd, env=env, pass_fds=(write_fd,),
                            stdout=subprocess.DEVNULL if quiet else None,
                            stderr=subprocess.DEVNULL if quiet else None)
    os.close(write_fd)
    status = None
    with os.fdopen(read_fd) as messages:
        for line in messages:
            if line.startswith(STATUS_PREFIX):
                status = int(line[len(STATUS_PREFIX):])
            else:
                print(line, end="", flush=True)
    proc.wait()
    if status is None:
        sys.exit(f"error: FreeCAD exited (code {proc.returncode}) without finishing "
                 "the job; rerun with -vv to see its output")
    log.debug("FreeCAD finished with status %d", status)
    return status


def purge_output_dir(settings, config_path):
    """Delete everything inside the output directory (but not the directory).

    Refuses if the directory holds the document or the configuration file,
    or contains the current directory, so a mistyped output_dir can't wipe
    the project.
    """
    out_dir = os.path.realpath(settings["output_dir"])
    if not os.path.isdir(out_dir):
        return
    protected = [os.path.realpath(settings["document"]),
                 os.path.realpath(config_path), os.path.realpath(os.getcwd())]
    for path in protected:
        if path == out_dir or path.startswith(out_dir + os.sep):
            sys.exit(f"error: refusing to purge {out_dir!r}: it contains {path!r}")
    entries = os.listdir(out_dir)
    for entry in entries:
        path = os.path.join(out_dir, entry)
        log.debug("deleting %s", path)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
    log.info("purged %d entr%s from %s", len(entries),
             "y" if len(entries) == 1 else "ies", out_dir)


FD_ENV = "PARAMETRIC_FD"
STATUS_PREFIX = "@@parametric-status@@ "


def make_parser():
    parser = argparse.ArgumentParser(
        prog="parametric.py",
        description="Generate variants of a parametric FreeCAD part by varying "
                    "the properties of a VarSet.",
        epilog="Run './parametric.py config-help' for the configuration file format.")
    parser.add_argument("-c", "--config", default="conf.json",
                        help="configuration file (default: conf.json)")

    common = argparse.ArgumentParser(add_help=False)
    g = common.add_argument_group("messages")
    g.add_argument("-v", "--verbose", action="count", default=0,
                   help="more messages: -v adds debug details, -vv also FreeCAD's "
                        "own output")
    g.add_argument("-q", "--quiet", action="count", default=0,
                   help="fewer messages: -q shows only failures and errors, "
                        "-qq only errors")
    g = common.add_argument_group("document and FreeCAD")
    g.add_argument("-d", "--document", help="FreeCAD document (.FCStd)")
    g.add_argument("--body", help="name or label of the object to export/render")
    g.add_argument("--varset", help="name or label of the VarSet or Spreadsheet")
    g.add_argument("--freecad", help="FreeCAD executable or AppImage")
    g.add_argument("--freecadcmd", help="headless FreeCAD executable")

    params = argparse.ArgumentParser(add_help=False)
    params.add_argument("-s", "--set", action="append", type=parse_assignment,
                        metavar="NAME=VALUES",
                        help="set or override a parameter: a value (4), a list "
                             "(23,27,30), a range MIN:MAX[:STEP] (max inclusive) or a "
                             "FreeCAD expression after a second '=' "
                             "(NAME==other_param-30mm). Can be given several times.")

    output = argparse.ArgumentParser(add_help=False)
    g = output.add_argument_group("output")
    g.add_argument("-o", "--output-dir", help="output directory")
    g.add_argument("-n", "--name-template",
                   help="file name template, e.g. '{body}_{params}' (see config-help)")

    image = argparse.ArgumentParser(add_help=False)
    g = image.add_argument_group("rendering")
    g.add_argument("--view", choices=VIEWS, help="camera direction")
    g.add_argument("--display-mode", choices=DISPLAY_MODES, metavar="MODE",
                   help="how the part is drawn: " + ", ".join(f"'{m}'" for m in DISPLAY_MODES)
                        + " (default 'Flat Lines')")
    g.add_argument("--image-size", type=int, nargs=2, metavar=("W", "H"),
                   help="image size in pixels")
    g.add_argument("--background", help="background colour, e.g. White, Transparent")
    g.add_argument("--margin", type=float,
                   help="border around the part as a fraction of the image size (default 0.03)")

    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("show", parents=[common],
                       help="show the parameters in the VarSet",
                       description="Show the user-defined parameters of the VarSet.")
    p.add_argument("--template", action="store_true",
                   help="print a configuration file skeleton with the current values")

    p = sub.add_parser("variants", parents=[common, params, output, image],
                       help="compute all variants and export and/or render them",
                       description="Compute every combination of the parameters, "
                                   "export each variant and optionally render it.")
    p.add_argument("-f", "--format", dest="formats", action="append",
                   choices=MESH_FORMATS + CAD_FORMATS, metavar="FORMAT",
                   help="export format, can be given several times: "
                        + ", ".join(MESH_FORMATS + CAD_FORMATS))
    p.add_argument("--tolerance", type=float, help="mesh tolerance in mm")
    p.add_argument("-r", "--render", action="store_true", help="also render a PNG of each variant")
    p.add_argument("--no-export", action="store_true", help="only render, export no files")
    p.add_argument("-m", "--montage", action="store_true",
                   help="also make an overview image of all renders, labelled with "
                        "their parameters (implies --render)")
    p.add_argument("--same-scale", action="store_true",
                   help="render all variants at one scale (the largest fills its image), "
                        "so that their sizes can be compared")
    p.add_argument("--tile-width", type=int, metavar="PIXELS",
                   help="width of each render in the overview image (default 400)")
    p.add_argument("--purge", action="store_true",
                   help="delete everything in the output directory before starting")
    p.add_argument("--dry-run", action="store_true",
                   help="list the variants without starting FreeCAD")

    sub.add_parser("render", parents=[common, params, output, image],
                   help="render a single image of the document",
                   description="Render one PNG image, optionally with some "
                               "parameters changed (only single values).")

    sub.add_parser("config-help", help="describe the configuration file format")
    return parser


def main(argv=None):
    parser = make_parser()
    args = parser.parse_args(argv)
    args.config_given = any(a in ("-c", "--config") or a.startswith("--config=")
                            for a in (argv if argv is not None else sys.argv[1:]))

    if args.command == "config-help":
        print(CONFIG_HELP, end="")
        return 0

    verbosity = args.verbose - args.quiet
    if os.environ.get("PARAMETRIC_VERBOSE"):  # older spelling of -vv
        verbosity = max(verbosity, 2)
    setup_logging(sys.stdout, verbosity)
    settings = build_settings(args)
    log.debug("configuration: %s", os.path.abspath(args.config)
              if os.path.exists(args.config) else "none")

    if args.command == "show":
        settings["template"] = args.template
        return run_in_freecad(settings, "show", verbosity)

    if args.command == "render":
        # Sweeps from the config file don't apply to a single image; only
        # single values from the file and the -s switches are used.
        cli = {name for name, _ in args.set or []}
        settings["parameters"] = {n: v for n, v in settings["parameters"].items()
                                  if len(v) == 1 or n in cli}
        multi = [n for n in cli if len(settings["parameters"].get(n, [None])) != 1]
        if multi:
            sys.exit(f"error: render takes single values only; {multi} have several "
                     "(use 'variants --render --no-export' for many images)")
        return run_in_freecad(settings, "render", verbosity, gui=True)

    # variants
    combos = list(enumerate_combinations(settings["parameters"]))
    if not settings["formats"] and not settings["render"]:
        sys.exit("error: nothing to do: no export formats and no --render")
    if args.dry_run:
        # Derived values are only known after FreeCAD has computed them.
        unknown = {name: "?" for name in settings["derived"]}
        for i, combo in enumerate(combos):
            print(output_name(settings, combo, i, settings["body"].lower(), unknown))
        for name, expr in settings["derived"].items():
            print(f"{name} = {expr}")
        print(f"{len(combos)} variant(s)")
        if settings["purge"]:
            print(f"would purge {settings['output_dir']}")
        return 0
    if settings["purge"]:
        purge_output_dir(settings, args.config)
    return run_in_freecad(settings, "variants", verbosity, gui=settings["render"])


def output_name(settings, combo, index, body_label, derived=None):
    """The output file name; ``derived`` holds the computed derived values."""
    fields = {"body": body_label, "params": name_for_dict(combo) or "default",
              "index": index}
    fields.update(derived or {})
    fields.update(combo)
    try:
        return settings["name_template"].format(**fields)
    except (KeyError, IndexError, ValueError) as e:
        raise SystemExit(f"error: bad name template {settings['name_template']!r}: {e}")


# ---------------------------------------------------------------------------
# Worker (runs inside FreeCAD)
# ---------------------------------------------------------------------------

# The pipe to the front end; opened by worker(). Progress goes through
# ``log``, the result of a command ("show") and the exit status through out().
_messages = None


def out(*args):
    """Write a result line, shown regardless of -q."""
    print(*args, file=_messages, flush=True)


def find_object(doc, name, what):
    obj = doc.getObject(name)
    if obj is None:
        matches = doc.getObjectsByLabel(name)
        obj = matches[0] if matches else None
    if obj is None:
        raise RuntimeError(f"{what} {name!r} not found in {doc.FileName} "
                           "(neither as name nor as label)")
    return obj


def user_properties(vars_obj):
    """The properties a user added to the VarSet."""
    # Status 21 marks dynamic properties, i.e. the ones added by the user.
    return [p for p in vars_obj.PropertiesList if 21 in vars_obj.getPropertyStatus(p)]


def is_sheet(vars_obj):
    return vars_obj.TypeId == "Spreadsheet::Sheet"


def sheet_cell(vars_obj, key):
    cell = vars_obj.getCellFromAlias(key)
    if not cell:
        raise RuntimeError(f"spreadsheet has no alias {key!r}")
    return cell


def check_var(vars_obj, key):
    if key not in vars_obj.PropertiesList:
        raise RuntimeError(f"VarSet has no parameter {key!r}; "
                           f"available: {', '.join(user_properties(vars_obj))}")


def expressions(vars_obj):
    """{property: expression} for the VarSet properties bound to an expression."""
    return dict(getattr(vars_obj, "ExpressionEngine", []))


def set_var(vars_obj, key, value):
    if is_sheet(vars_obj):
        vars_obj.set(sheet_cell(vars_obj, key), str(value))
        return
    check_var(vars_obj, key)
    # An expression from the document would override the value on recompute.
    if key in expressions(vars_obj):
        log.debug("removing the document's expression for %s", key)
        vars_obj.setExpression(key, None)
    setattr(vars_obj, key, value)


def set_expression(vars_obj, key, expr):
    if is_sheet(vars_obj):
        cell = sheet_cell(vars_obj, key)
    else:
        check_var(vars_obj, key)
    try:
        if is_sheet(vars_obj):
            vars_obj.set(cell, "=" + expr)
        else:
            vars_obj.setExpression(key, expr)
    except Exception as e:
        raise RuntimeError(f"bad expression for {key!r}: {expr!r}: {e}") from e


def plain_value(value):
    """A Quantity or number as a short plain number (50.0 -> 50)."""
    value = getattr(value, "Value", value)
    if isinstance(value, float):
        value = round(value, 6)
        if value.is_integer():
            value = int(value)
    return value


def get_var(vars_obj, key):
    if is_sheet(vars_obj):
        return plain_value(vars_obj.get(key))
    return plain_value(getattr(vars_obj, key))


def apply_derived(job, vars_obj):
    for key, expr in job["derived"].items():
        log.debug("expression %s = %s", key, expr)
        set_expression(vars_obj, key, expr)


def derived_values(job, vars_obj):
    """The current values of the derived parameters (after a recompute)."""
    values = {}
    broken = "Invalid" in vars_obj.State or "Error" in vars_obj.State
    for key in job["derived"]:
        if broken:
            values[key] = "?"
            continue
        try:
            values[key] = get_var(vars_obj, key)
        except Exception:
            values[key] = "?"
    return values


def recompute(doc, body):
    start = time.perf_counter()
    doc.recompute()
    # Ensure Tip is set if it's a Body with an unset Tip.
    if hasattr(body, "Tip") and body.Tip is None and getattr(body, "Group", None):
        log.debug("%s has no Tip; using %s", body.Label, body.Group[-1].Label)
        body.Tip = body.Group[-1]
        doc.recompute()
    log.debug("recompute took %.2f s", time.perf_counter() - start)


def body_shape(body):
    shape = getattr(body, "Shape", None)
    if shape is not None and not shape.isNull():
        return shape
    if body.TypeId == "App::Part":
        import Part
        shapes = [o.Shape for o in body.Group
                  if hasattr(o, "Shape") and not o.Shape.isNull()]
        if shapes:
            return Part.makeCompound(shapes)
    return None


def export(shape, filename, fmt, tolerance):
    start = time.perf_counter()
    if fmt in MESH_FORMATS:
        import Mesh
        import MeshPart
        mesh = MeshPart.meshFromShape(Shape=shape, LinearDeflection=tolerance,
                                      AngularDeflection=0.5, Relative=False)
        log.debug("mesh: %d facets, %d points (tolerance %g mm)",
                  mesh.CountFacets, mesh.CountPoints, tolerance)
        mesh.write(filename)
    elif fmt in ("step", "stp"):
        shape.exportStep(filename)
    elif fmt in ("iges", "igs"):
        shape.exportIges(filename)
    elif fmt in ("brep", "brp"):
        shape.exportBrep(filename)
    log.debug("wrote %s (%s bytes) in %.2f s", filename,
              f"{os.path.getsize(filename):,}", time.perf_counter() - start)


def setup_view(job, doc):
    import FreeCADGui as Gui
    gui_doc = Gui.getDocument(doc.Name)
    for obj in doc.Objects:
        vo = getattr(obj, "ViewObject", None)
        if vo is not None:
            vo.Visibility = False
    body = find_object(doc, job["body"], "object")
    body.ViewObject.Visibility = True
    body.ViewObject.DisplayMode = job["display_mode"]
    view = gui_doc.activeView()
    # Only for this view; the user's preference stays as it is.
    view.getViewer().setEnabledNaviCube(False)
    # The scale computation in render_crop() needs a parallel projection.
    view.setCameraType("Orthographic")
    return Gui, view


# Render this many times larger than requested, so that the crop to the
# part is scaled down rather than up.
RENDER_OVERSAMPLE = 2


def render_crop(job, Gui, view, filename):
    """Render the part and crop the image to it.

    Returns the cropped image (RENDER_OVERSAMPLE times the requested
    resolution), the size of one of its pixels in mm and the background
    colour. ``filename`` is used for the uncropped image.
    """
    import numpy as np
    from PySide import QtGui

    start = time.perf_counter()
    Gui.updateGui()
    getattr(view, "view" + ("Isometric" if job["view"] == "iso" else job["view"].capitalize()))()
    view.fitAll()
    width, height = (n * RENDER_OVERSAMPLE for n in job["image_size"])
    view.saveImage(filename, width, height, job["background"])
    log.debug("rendered %dx%d pixels in %.2f s", width, height, time.perf_counter() - start)
    # The orthographic camera's height spans the shorter side of the image.
    mm_per_pixel = view.getCameraNode().height.getValue() / min(width, height)

    # fitAll() fits the bounding sphere, leaving much empty space; crop to
    # the pixels that differ from the background (taken from a corner).
    image = QtGui.QImage(filename).convertToFormat(QtGui.QImage.Format_ARGB32)
    pixels = np.frombuffer(image.constBits(), dtype=np.uint32).reshape(
        image.height(), image.bytesPerLine() // 4)[:, :image.width()]
    background = int(pixels[0, 0])
    rows = np.flatnonzero((pixels != background).any(axis=1))
    cols = np.flatnonzero((pixels != background).any(axis=0))
    if rows.size:
        image = image.copy(int(cols[0]), int(rows[0]),
                           int(cols[-1] - cols[0] + 1), int(rows[-1] - rows[0] + 1))
        log.debug("cropped to %dx%d pixels, %.4f mm per pixel",
                  image.width(), image.height(), mm_per_pixel)
    else:
        log.warning("the rendered image of %s is empty", os.path.basename(filename))
    return image, mm_per_pixel, background


def drawing_area(job):
    """Width and height of the image without the margin."""
    width, height = job["image_size"]
    margin = round(job["margin"] * min(width, height))
    return width - 2 * margin, height - 2 * margin


def place(job, image, background, filename, factor=None):
    """Scale a cropped image by ``factor`` (default: as large as fits), centre
    it in an image of the requested size and save that."""
    from PySide import QtCore, QtGui

    width, height = job["image_size"]
    if factor is None:
        part = image.scaled(*drawing_area(job), QtCore.Qt.KeepAspectRatio,
                            QtCore.Qt.SmoothTransformation)
    else:
        part = image.scaled(max(1, round(image.width() * factor)),
                            max(1, round(image.height() * factor)),
                            QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
    result = QtGui.QImage(width, height, QtGui.QImage.Format_ARGB32)
    result.fill(QtGui.QColor.fromRgba(background))
    painter = QtGui.QPainter(result)
    painter.drawImage((width - part.width()) // 2, (height - part.height()) // 2, part)
    painter.end()
    if not result.save(filename):
        raise RuntimeError(f"cannot write {filename}")


def render(job, Gui, view, filename):
    """Render the part filling the image, except for a margin."""
    image, _, background = render_crop(job, Gui, view, filename)
    place(job, image, background, filename)


def place_at_common_scale(job, crops):
    """Save cropped renders at one scale, chosen so the largest one fits.

    ``crops`` is a list of (crop file, mm per pixel, background, output file).
    """
    from PySide import QtGui

    images = [(QtGui.QImage(crop), mm, bg, out_file) for crop, mm, bg, out_file in crops]
    area_w, area_h = drawing_area(job)
    pixels_per_mm = min(min(area_w / (image.width() * mm), area_h / (image.height() * mm))
                        for image, mm, _, _ in images)
    log.debug("common scale: %.3f pixels per mm", pixels_per_mm)
    for image, mm, background, out_file in images:
        log.debug("placing %s", out_file)
        place(job, image, background, out_file, factor=pixels_per_mm * mm)


# Use the values of the last varying parameter as columns, unless there are
# more than this many.
MONTAGE_MAX_COLUMNS = 10


def make_montage(job, tiles, filename):
    """Arrange the rendered images in a grid, labelled with their parameters.

    ``tiles`` is a list of ({name: value}, image file or None for a failed
    variant); the dict holds the varied and the derived parameters.
    """
    import math
    from PySide import QtCore, QtGui

    params = job["parameters"]
    varying = [n for n, values in params.items() if len(values) > 1]
    fixed = [f"{n} = {values[0]}" for n, values in params.items() if len(values) == 1]
    fixed += [f"{n} = {expr}" for n, expr in job["derived"].items()]
    labelled = varying + list(job["derived"])
    if varying and len(params[varying[-1]]) <= MONTAGE_MAX_COLUMNS:
        columns = len(params[varying[-1]])
    else:
        columns = math.ceil(math.sqrt(len(tiles)))
    rows = math.ceil(len(tiles) / columns)

    width, height = job["image_size"]
    tile_w = job["tile_width"]
    tile_h = round(tile_w * height / width)
    log.debug("montage: %d columns x %d rows of %dx%d pixel tiles",
              columns, rows, tile_w, tile_h)
    font = QtGui.QFont()
    font.setPixelSize(max(11, tile_w // 25))
    title_font = QtGui.QFont(font)
    title_font.setPixelSize(round(font.pixelSize() * 1.4))
    title_font.setBold(True)
    line_h = QtGui.QFontMetrics(font).height()
    pad = line_h // 2
    label_h = max(1, len(labelled)) * line_h
    cell_w, cell_h = tile_w + pad, tile_h + label_h + pad
    title = " ".join([os.path.basename(job["document"]), "–", job["body"]])
    title_lines = [title] + ([", ".join(fixed)] if fixed else [])
    title_h = len(title_lines) * QtGui.QFontMetrics(title_font).height() + pad

    result = QtGui.QImage(columns * cell_w + pad, title_h + rows * cell_h + pad,
                          QtGui.QImage.Format_RGB32)
    result.fill(QtGui.QColor("white"))
    painter = QtGui.QPainter(result)
    painter.setRenderHint(QtGui.QPainter.Antialiasing)
    painter.setRenderHint(QtGui.QPainter.TextAntialiasing)
    painter.setFont(title_font)
    painter.drawText(QtCore.QRect(pad, pad // 2, result.width() - 2 * pad, title_h),
                     QtCore.Qt.AlignLeft | QtCore.Qt.AlignTop, "\n".join(title_lines))

    painter.setFont(font)
    for i, (fields, image_file) in enumerate(tiles):
        x = pad + (i % columns) * cell_w
        y = title_h + (i // columns) * cell_h
        box = QtCore.QRect(x, y, tile_w, tile_h)
        if image_file:
            image = QtGui.QImage(image_file).scaled(
                tile_w, tile_h, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
            painter.drawImage(x + (tile_w - image.width()) // 2,
                              y + (tile_h - image.height()) // 2, image)
        else:
            painter.setPen(QtGui.QColor("firebrick"))
            painter.drawText(box, QtCore.Qt.AlignCenter, "FAILED")
        painter.setPen(QtGui.QColor("lightgray"))
        painter.drawRect(box)
        painter.setPen(QtGui.QColor("black"))
        label = "\n".join(f"{n} = {fields[n]}" for n in labelled) or "default"
        painter.drawText(QtCore.QRect(x, y + tile_h, tile_w, label_h),
                         QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop, label)
    painter.end()
    if not result.save(filename):
        raise RuntimeError(f"cannot write {filename}")


def worker_show(job, doc, vars_obj):
    props = user_properties(vars_obj)
    exprs = expressions(vars_obj)
    if job.get("template"):
        params = {}
        for p in props:
            if p in exprs:
                params[p] = "= " + exprs[p]
            else:
                params[p] = plain_value(getattr(vars_obj, p))
        conf = {"document": os.path.basename(job["document"]),
                "body": job["body"], "varset": job["varset"],
                "parameters": params}
        for line in json.dumps(conf, indent=4).splitlines():
            out(line)
        return
    for p in props:
        value = getattr(vars_obj, p)
        type_id = vars_obj.getTypeIdOfProperty(p).replace("App::Property", "")
        line = f"{p:24s} = {str(value):<16s} {type_id}"
        if p in exprs:
            line += f"   = {exprs[p]}"
        out(line)


def worker_variants(job, doc, vars_obj, gui):
    import FreeCAD
    body = find_object(doc, job["body"], "object")
    body_label = body.Label.lower()
    os.makedirs(job["output_dir"], exist_ok=True)
    if gui:
        Gui, view = setup_view(job, doc)

    combos = list(enumerate_combinations(job["parameters"]))
    log.debug("%d variant(s); formats: %s; render: %s", len(combos),
              ", ".join(job["formats"]) or "none", "yes" if job["render"] else "no")
    failures = 0
    tiles = []
    # With "same_scale", the crops wait here until the scale is known.
    crop_dir = tempfile.TemporaryDirectory(prefix="parametric-") if job["same_scale"] else None
    crops = []
    apply_derived(job, vars_obj)
    for i, combo in enumerate(combos):
        start = time.perf_counter()
        log.debug("variant %d/%d", i + 1, len(combos))
        for key, value in combo.items():
            log.debug("set %s = %s", key, value)
            set_var(vars_obj, key, value)
        recompute(doc, body)
        derived = derived_values(job, vars_obj)
        base = os.path.join(job["output_dir"],
                            output_name(job, combo, i, body_label, derived))
        label = f"[{i + 1}/{len(combos)}] {name_for_dict(combo) or 'default'}"
        if derived:
            label += " (" + ", ".join(f"{k} = {v}" for k, v in derived.items()) + ")"
        label += ":"
        fields = dict(combo, **derived)

        invalid = [o.Label for o in doc.Objects
                   if "Invalid" in o.State or "Error" in o.State]
        shape = body_shape(body)
        if shape is None or invalid:
            log.error("%s FAILED, recompute error in %s", label, ", ".join(invalid) or body.Label)
            for o in doc.Objects:
                if "Invalid" in o.State or "Error" in o.State:
                    log.debug("%s (%s): state %s", o.Label, o.TypeId, ", ".join(o.State))
            failures += 1
            tiles.append((fields, None))
            continue

        box = shape.BoundBox
        log.debug("shape: %.2f x %.2f x %.2f mm, %d solid(s), area %.2f mm²",
                  box.XLength, box.YLength, box.ZLength, len(shape.Solids), shape.Area)
        written = []
        for fmt in job["formats"]:
            filename = f"{base}.{fmt}"
            export(shape, filename, fmt, job["tolerance"])
            written.append(os.path.basename(filename))
        if gui and job["render"]:
            if crop_dir:
                crop_file = os.path.join(crop_dir.name, f"{i}.png")
                image, mm_per_pixel, background = render_crop(job, Gui, view, crop_file)
                image.save(crop_file)
                crops.append((crop_file, mm_per_pixel, background, base + ".png"))
            else:
                render(job, Gui, view, base + ".png")
            written.append(os.path.basename(base) + ".png")
            tiles.append((fields, base + ".png"))
        log.info("%s volume %.2f mm³ -> %s", label, shape.Volume, ", ".join(written))
        log.debug("variant took %.2f s", time.perf_counter() - start)

    if crops:
        place_at_common_scale(job, crops)
    if crop_dir:
        crop_dir.cleanup()
    log.info("%d of %d variant(s) written to %s",
             len(combos) - failures, len(combos), job["output_dir"])
    if gui and job["montage"]:
        filename = os.path.join(job["output_dir"], body_label + "_montage.png")
        make_montage(job, tiles, filename)
        log.info("overview image: %s", filename)
    return 1 if failures else 0


def worker_render(job, doc, vars_obj):
    body = find_object(doc, job["body"], "object")
    combo = {name: values[0] for name, values in job["parameters"].items()}
    apply_derived(job, vars_obj)
    for key, value in combo.items():
        log.debug("set %s = %s", key, value)
        set_var(vars_obj, key, value)
    recompute(doc, body)
    derived = derived_values(job, vars_obj)
    os.makedirs(job["output_dir"], exist_ok=True)
    Gui, view = setup_view(job, doc)
    filename = os.path.join(job["output_dir"],
                            output_name(job, combo, 0, body.Label.lower(), derived) + ".png")
    render(job, Gui, view, filename)
    log.info("rendered %s", filename)
    return 0


def worker():
    import FreeCAD

    global _messages
    _messages = os.fdopen(int(os.environ[FD_ENV]), "w")
    job = json.loads(os.environ[JOB_ENV])
    setup_logging(_messages, job.get("verbosity", 0))
    gui = bool(FreeCAD.GuiUp)
    log.debug("FreeCAD %s, Python %s, %s", ".".join(FreeCAD.Version()[:3]),
              sys.version.split()[0], "GUI" if gui else "headless")
    status = 1
    try:
        start = time.perf_counter()
        doc = FreeCAD.openDocument(job["document"])
        log.debug("opened %s in %.2f s (%d objects)", job["document"],
                  time.perf_counter() - start, len(doc.Objects))
        try:
            vars_obj = find_object(doc, job["varset"], "VarSet")
            log.debug("parameters from %s (%s)", vars_obj.Label, vars_obj.TypeId)
            if job["command"] == "show":
                worker_show(job, doc, vars_obj)
                status = 0
            elif job["command"] == "variants":
                status = worker_variants(job, doc, vars_obj, gui)
            elif job["command"] == "render":
                status = worker_render(job, doc, vars_obj)
        finally:
            FreeCAD.closeDocument(doc.Name)
    except Exception as e:
        log.error("%s", e)
        log.debug("traceback:", exc_info=True)
    out(STATUS_PREFIX + str(status))
    _messages.close()
    if gui:
        os._exit(status)  # the GUI would otherwise keep running


if os.environ.get(JOB_ENV):
    worker()
elif __name__ == "__main__":
    sys.exit(main())
