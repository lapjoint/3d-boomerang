"""The overview image of all rendered variants.

Runs inside FreeCAD (needs its Qt bindings)."""

import math
import os

from .logs import log


# Use the values of the last varying parameter as columns, unless there are
# more than this many.
MONTAGE_MAX_COLUMNS = 10


def make_montage(job, tiles, filename):
    """Arrange the rendered images in a grid, labelled with their parameters.

    ``tiles`` is a list of ({name: value}, image file or None for a failed
    variant); the dict holds the varied and the derived parameters.
    """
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
