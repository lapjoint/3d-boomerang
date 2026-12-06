"""Access to the FreeCAD document: objects, VarSet values, recompute, export.

Runs inside FreeCAD."""

import os
import time

from .logs import log
from .settings import MESH_FORMATS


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
