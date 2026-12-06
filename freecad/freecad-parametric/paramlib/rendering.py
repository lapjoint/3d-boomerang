"""Rendering images of the part with the FreeCAD GUI.

Runs inside FreeCAD (GUI mode, e.g. under xvfb-run)."""

import os
import time
import re 

from .document import find_object
from .logs import log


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
    # mm_per_pixel = view.getCameraNode().height.getValue() / min(width, height)
    camera = view.getCamera()
    match = re.search(r"\bheight\s+([\d.eE+-]+)", camera)
    if not match:
        raise RuntimeError("Could not determine orthographic camera height")
    
    mm_per_pixel = float(match.group(1)) / min(width, height)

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
