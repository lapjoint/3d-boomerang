#!/usr/bin/env python3
"""Generate variants of a parametric FreeCAD part.

This script plays two roles:

* Run with a normal Python interpreter, it is a command line tool. It parses
  the arguments, merges them with the configuration file and launches FreeCAD
  (headless via ``freecadcmd``, or the GUI under ``xvfb-run`` when images are
  rendered) with this same file as the script.
* Run inside FreeCAD, it reads the job description from the environment
  variable PARAMETRIC_JOB and does the actual work.

The code lives in the package ``paramlib`` next to this file.
Run ``./parametric.py --help`` or ``./parametric.py config-help`` for usage.
"""

import os
import sys

# FreeCAD doesn't put the script's directory on the module path.
HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from paramlib.protocol import JOB_ENV  # noqa: E402

if os.environ.get(JOB_ENV):
    from paramlib.worker import worker
    worker()
elif __name__ == "__main__":
    from paramlib.cli import main
    sys.exit(main(os.path.join(HERE, "parametric.py")))
