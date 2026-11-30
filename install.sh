#!/bin/sh
# Install Arkad for the current user (no root needed).
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
# Code goes in lib/, apart from ~/.local/share/arkad where Arkad keeps your saves.
CODE="$PREFIX/lib/arkad"
mkdir -p "$CODE" "$PREFIX/bin" "$PREFIX/share/applications" "$PREFIX/share/icons/hicolor/scalable/apps"
rm -rf "$CODE/arkad"
cp -r "$SRC/arkad" "$CODE/"
find "$CODE" -name __pycache__ -prune -exec rm -rf {} +
# Older versions of this script put the code next to your saves; tidy that up.
if [ -f "$PREFIX/share/arkad/arkad/__main__.py" ]; then rm -rf "$PREFIX/share/arkad/arkad"; fi
cat > "$PREFIX/bin/arkad" <<SH
#!/bin/sh
export PYTHONPATH="$CODE\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -P -m arkad "\$@"
SH
chmod +x "$PREFIX/bin/arkad"
cp "$SRC/data/io.github.tobcro.Arkad.desktop" "$PREFIX/share/applications/"
sed -i "s|^Exec=arkad|Exec=$PREFIX/bin/arkad|" "$PREFIX/share/applications/io.github.tobcro.Arkad.desktop"
cp "$SRC/data/icons/hicolor/scalable/apps/io.github.tobcro.Arkad.svg" "$PREFIX/share/icons/hicolor/scalable/apps/"
mkdir -p "$PREFIX/share/icons/hicolor/symbolic/apps"
cp "$SRC/data/icons/hicolor/symbolic/apps/io.github.tobcro.Arkad-symbolic.svg" "$PREFIX/share/icons/hicolor/symbolic/apps/"
# -t: the user hicolor dir has no index.theme; without it a stale cache hides new icons.
gtk-update-icon-cache -q -f -t "$PREFIX/share/icons/hicolor" 2>/dev/null || true
update-desktop-database -q "$PREFIX/share/applications" 2>/dev/null || true
echo "Arkad installed. Find it in Activities, or run: $PREFIX/bin/arkad"
