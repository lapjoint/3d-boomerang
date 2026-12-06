# Generating variants of parts in FreeCAD

`parametric.py` takes a FreeCAD document with a VarSet, works through every
combination of the parameter values you configure, recomputes the part each
time, and exports it (STL, OBJ, STEP, ...) and/or renders a PNG image of it.

Start it with your normal Python 3. It launches FreeCAD itself: headless via
`freecadcmd`, or the GUI under `xvfb-run` when images are rendered. So you
don't have to start FreeCAD or know its command line options.

## Usage

```sh
./parametric.py show                    # list the parameters in the VarSet
./parametric.py show --template         # print a config skeleton with current values
./parametric.py variants --dry-run      # list the variants that would be generated
./parametric.py variants                # export all variants (formats from conf.json)
./parametric.py variants -f stl -f step --render --view iso
./parametric.py variants -s elbow_angle=60:91:10 -s arm_width=23,30 -o out/
./parametric.py variants --montage --no-export   # renders plus an overview image
./parametric.py variants -m --same-scale --no-export  # ... all at one scale
./parametric.py render -s elbow_angle=70     # render a single image
./parametric.py config-help             # describe the configuration file
```

Each subcommand has `--help`. Command line switches override the
configuration file, which defaults to `conf.json` in the current directory
(`-c other.json` selects another one).

`-s NAME=VALUES` sets a parameter to a single value (`4`), a list
(`23,27,30`) or a range `MIN:MAX[:STEP]`. MAX is included
(if the steps land on it), so `60:90:10` gives 60, 70, 80, 90.

### Parameters derived from others

A parameter can also be a FreeCAD expression, written as a string starting
with `=`:

```json
"parameters": {
    "elbow_inner_radius": "= elbow_outer_radius - 30 mm",
    "elbow_outer_radius": { "min": 40, "max": 80, "step": 20 }
}
```

FreeCAD computes the value, so its full expression syntax is available
(units, `min`, `max`, `sqrt`, ..., references to any property in the
document). Derived parameters don't add combinations: the example gives three
variants (outer radius 40, 60 and 80 mm, inner radius 10, 30 and 50 mm).
`{params}` in file names lists only the varied parameters; use
`{elbow_inner_radius}` in `name_template` for the computed value. The
progress output and the montage labels show it as well.

On the command line, put the expression after a second `=`:
`-s 'elbow_inner_radius==elbow_outer_radius - 30 mm'`.

If the document itself binds a VarSet property to an expression, a plain
value from the configuration replaces it. `show` lists such expressions, and
`show --template` copies them into the skeleton.

## Configuration

```json
{
    "document": "parametric.FCStd",
    "body": "Boomerang",
    "varset": "Vars",
    "output_dir": "output",
    "formats": ["stl"],
    "parameters": {
        "elbow_angle": { "min": 60, "max": 80, "step": 10 },
        "arm_width": [23, 30],
        "elbow_inner_radius": "= elbow_outer_radius - 30 mm",
        "elbow_outer_radius": { "min": 40, "max": 80, "step": 20 }
    }
}
```

This gives 3 × 2 × 3 = 18 variants: `elbow_angle` 60, 70 and 80,
`arm_width` 23 and 30, `elbow_outer_radius` 40, 60 and 80, with
`elbow_inner_radius` following the outer radius.

Run `./parametric.py config-help` for every option: FreeCAD path, name
template, mesh tolerance, rendering view, size and margin, and so on.

Rendered images are cropped to the part, leaving only a small margin
(`"margin"` or `--margin`, a fraction of the image size), and the
navigation cube is hidden.

The part is drawn as `"Flat Lines"` (shaded with edges) by default;
`"display_mode"` or `--display-mode` selects `"Shaded"`, `"Wireframe"` or
`"Points"` instead.

`variants --montage` (or `"montage": true`) also writes
`<body>_montage.png`: all renders in a grid, each labelled with the
parameters that vary, and the fixed ones in the title. The values of the last
varying parameter form the columns. `--tile-width` sets the size of each
render in it.

The montage for the configuration above
(`./parametric.py variants --montage`):

![Montage of the 18 boomerang variants](docs/montage-example.png)

`variants --purge` (or `"purge": true`) deletes everything in the output
directory before the run, so files from earlier runs with other parameters
don't linger. It refuses to run if the output directory contains the
document, the configuration file or the current directory.

By default every render is zoomed to fill its image. With `--same-scale`
(`"same_scale": true`) all variants of a run are drawn at one scale, chosen
so that the largest one fills its image, so their sizes can be compared.

## Requirements

* FreeCAD (tested with the 26.3 AppImage). The default location is
  `~/AppImages/freecad.appimage`; change it with `"freecad"` in the config or
  `--freecad`.
* `xvfb-run` for rendering images. To use the real display instead, set
  `PARAMETRIC_USE_DISPLAY=1`.

## Messages

By default every variant gets one line. `-v` adds debug details (parameter
values, recompute and export times, shape sizes, mesh facets, render and
crop sizes, tracebacks on errors); `-vv` also shows FreeCAD's own output
(as does `PARAMETRIC_VERBOSE=1`). `-q` shows only failed variants and
errors, `-qq` only errors. The switches go after the command:
`./parametric.py variants -v`.

## Code layout

`parametric.py` is only the entry point; the code is in `paramlib/`:

| Module         | Runs in  | Contents                                               |
|----------------|----------|--------------------------------------------------------|
| `cli.py`       | Python   | argument parser, `main()`, launching FreeCAD, `--purge` |
| `settings.py`  | Python   | defaults, `config-help` text, config file and overrides |
| `params.py`    | both     | parameter specs, ranges, combinations, file names       |
| `logs.py`      | both     | message formatting and verbosity levels                 |
| `protocol.py`  | both     | environment variables and pipe protocol to the worker   |
| `worker.py`    | FreeCAD  | the `show`, `variants` and `render` jobs                 |
| `document.py`  | FreeCAD  | finding objects, VarSet/Spreadsheet values, export      |
| `rendering.py` | FreeCAD  | camera setup, rendering, cropping, common scale         |
| `montage.py`   | FreeCAD  | the overview image                                      |

FreeCAD runs `parametric.py` itself as the worker script (with the job in
`PARAMETRIC_JOB`), so the package has to stay next to it.
