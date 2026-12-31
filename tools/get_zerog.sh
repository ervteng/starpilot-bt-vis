#!/bin/sh
# Fetches ZeroG's own packaging tools next to this repository's modules. They aren't committed here, because ZeroG has no license file.
set -eu
COMMIT="${1:-5347a5c}"
root="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
work="$(mktemp -d)"
git clone --quiet https://github.com/firestar5683/ZeroG "$work/zerog"
git -C "$work/zerog" checkout --quiet "$COMMIT"
cp "$work/zerog/zerog.py" "$work/zerog/catalog.py" "$work/zerog/studio.py" "$work/zerog/studio.html" "$root/"
sed -i.bak "s/Firestar’s Workshop/StarPilot overlays/" "$root/catalog.py" && rm -f "$root/catalog.py.bak"
echo "ZeroG $COMMIT is ready in $root. A copy of its repository is left in $work."
