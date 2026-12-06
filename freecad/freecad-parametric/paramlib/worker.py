"""Worker: does the job inside FreeCAD and reports to the front end."""

import json
import os
import sys
import tempfile
import time

from .document import (apply_derived, body_shape, derived_values, expressions, export,
                       find_object, plain_value, recompute, set_var, user_properties)
from .logs import log, setup_logging
from .montage import make_montage
from .params import enumerate_combinations, name_for_dict, output_name
from .protocol import FD_ENV, JOB_ENV, STATUS_PREFIX
from .rendering import place_at_common_scale, render, render_crop, setup_view


# The pipe to the front end; opened by worker(). Progress goes through
# ``log``, the result of a command ("show") and the exit status through out().
_messages = None


def out(*args):
    """Write a result line, shown regardless of -q."""
    print(*args, file=_messages, flush=True)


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
    """Entry point inside FreeCAD: run the job from the environment."""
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
