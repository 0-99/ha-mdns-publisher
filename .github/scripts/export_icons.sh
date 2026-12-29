#!/bin/sh
# Run from the repository root with resvg and OptiPNG installed.
set -eu

source_svg=assets/icon.svg
brand=custom_components/mdns_publisher/brand
tmp=$(mktemp -d)
trap 'rm -f "$tmp/dark.svg" "$tmp/icon.png"; rmdir "$tmp"' EXIT
mkdir -p "$brand"
# The SVG defaults to light mode. Reveal the wider stroke behind the
# silhouette for dark surfaces, keeping all other colors unchanged.
outline='id="dark-outline" display="none"'
grep -q "$outline" "$source_svg"
sed "s/$outline/id=\"dark-outline\"/" "$source_svg" > "$tmp/dark.svg"


export_icon() {
    resvg -w "$2" "$1" "$tmp/icon.png"
    # Force Adam7 even when the non-interlaced image would be smaller.
    optipng -quiet -i 1 -force -o2 "$tmp/icon.png"
    cp "$tmp/icon.png" "$brand/$3"
}

export_icon "$source_svg" 256 icon.png
export_icon "$source_svg" 512 icon@2x.png
export_icon "$tmp/dark.svg" 256 dark_icon.png
export_icon "$tmp/dark.svg" 512 dark_icon@2x.png
