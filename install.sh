#!/bin/sh
# Install Arkad for the current user (no root needed).
set -e
SRC="$(cd "$(dirname "$0")" && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
mkdir -p "$PREFIX/share/arkad" "$PREFIX/bin" "$PREFIX/share/applications" "$PREFIX/share/icons/hicolor/scalable/apps"
rm -rf "$PREFIX/share/arkad/arkad"
cp -r "$SRC/arkad" "$PREFIX/share/arkad/"
find "$PREFIX/share/arkad" -name __pycache__ -prune -exec rm -rf {} +
cat > "$PREFIX/bin/arkad" <<SH
#!/bin/sh
export PYTHONPATH="$PREFIX/share/arkad\${PYTHONPATH:+:\$PYTHONPATH}"
exec python3 -m arkad "\$@"
SH
chmod +x "$PREFIX/bin/arkad"
cp "$SRC/data/io.github.tobcro.Arkad.desktop" "$PREFIX/share/applications/"
sed -i "s|^Exec=arkad|Exec=$PREFIX/bin/arkad|" "$PREFIX/share/applications/io.github.tobcro.Arkad.desktop"
cp "$SRC/data/icons/hicolor/scalable/apps/io.github.tobcro.Arkad.svg" "$PREFIX/share/icons/hicolor/scalable/apps/"
mkdir -p "$PREFIX/share/icons/hicolor/symbolic/apps"
cp "$SRC/data/icons/hicolor/symbolic/apps/io.github.tobcro.Arkad-symbolic.svg" "$PREFIX/share/icons/hicolor/symbolic/apps/"
gtk-update-icon-cache -q "$PREFIX/share/icons/hicolor" 2>/dev/null || true
update-desktop-database -q "$PREFIX/share/applications" 2>/dev/null || true
echo "Arkad installed. Find it in Activities, or run: $PREFIX/bin/arkad"
