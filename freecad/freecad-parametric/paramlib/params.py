"""Parameter specifications: expansion into values, combinations, names.

Needs no FreeCAD; used by the front end and the worker."""

import argparse
import itertools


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
