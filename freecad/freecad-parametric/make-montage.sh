#!/bin/sh

magick montage \
    -font DejaVu-Sans \
    -pointsize 12 \
    -label '%f' \
    $( ls parametric_*.png | sort -V ) \
    -geometry 300x300+2+2 \
    -tile 10x \
    -background black \
    -fill white \
    montage.png
