"""Command line front end (runs in a normal Python interpreter).

Parses the arguments, builds the settings and runs the job in FreeCAD."""

import argparse
import json
import os
import shutil
import subprocess
import sys

from .logs import log, setup_logging
from .params import enumerate_combinations, output_name, parse_assignment
from .protocol import FD_ENV, JOB_ENV, STATUS_PREFIX
from .settings import (CAD_FORMATS, CONFIG_HELP, DISPLAY_MODES, MESH_FORMATS, VIEWS,
                       build_settings)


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


def run_in_freecad(settings, script, command, verbosity, gui=False):
    """Run ``script`` (parametric.py) in FreeCAD to do ``command``; return its status."""
    if not os.path.exists(settings["document"]):
        sys.exit(f"error: document {settings['document']!r} not found")
    job = dict(settings, command=command, verbosity=verbosity)
    cmd = freecad_command(settings, gui) + [script]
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


def main(script, argv=None):
    """``script`` is the path of parametric.py, which FreeCAD runs as the worker."""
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
        return run_in_freecad(settings, script, "show", verbosity)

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
        return run_in_freecad(settings, script, "render", verbosity, gui=True)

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
    return run_in_freecad(settings, script, "variants", verbosity, gui=settings["render"])
