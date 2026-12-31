#!/usr/bin/env bash
set -euo pipefail

VERSION="${1:-2.0.5}"
ARCH="all"
PKG_NAME="gyro"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
OUT_DIR="${REPO_ROOT}/dist"
DEB_FILE="${OUT_DIR}/${PKG_NAME}_${VERSION}_${ARCH}.deb"

STAGE="$(mktemp -d)"
trap 'rm -rf "${STAGE}"' EXIT

mkdir -p \
    "${STAGE}/DEBIAN" \
    "${STAGE}/opt/gyro" \
    "${STAGE}/usr/share/applications" \
    "${STAGE}/usr/share/icons/hicolor/512x512/apps" \
    "${STAGE}/usr/share/icons/hicolor/64x64/apps" \
    "${OUT_DIR}"

# Copy application files
for f in app.py config.py downloader_engine.py requirements.txt .env.example; do
    cp -a "${REPO_ROOT}/${f}" "${STAGE}/opt/gyro/${f}"
done

for d in plugins routes services static templates; do
    cp -a "${REPO_ROOT}/${d}" "${STAGE}/opt/gyro/${d}"
done

# Clean bytecode and legacy assets
find "${STAGE}/opt/gyro" -type d -name '__pycache__' -exec rm -rf {} +
find "${STAGE}/opt/gyro" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
rm -f "${STAGE}/opt/gyro/static/cipherdrop_logo.png"

# Install launcher
install -m 0755 "${SCRIPT_DIR}/gyro-launcher.sh" "${STAGE}/opt/gyro/run.sh"

# Install desktop entry
cat >"${STAGE}/usr/share/applications/gyro.desktop" <<'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Gyro
GenericName=Video İndirici
Comment=Modern Dizi ve Film İndirici
Exec=/usr/bin/gyro
Icon=gyro
Terminal=false
Categories=Network;AudioVideo;Utility;
StartupNotify=true
EOF
chmod 0644 "${STAGE}/usr/share/applications/gyro.desktop"

# Install icons
install -m 0644 "${REPO_ROOT}/static/gyro_logo.png" "${STAGE}/usr/share/icons/hicolor/512x512/apps/gyro.png"
install -m 0644 "${REPO_ROOT}/static/favicon.png" "${STAGE}/usr/share/icons/hicolor/64x64/apps/gyro.png"

# Control file
cat >"${STAGE}/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: video
Priority: optional
Architecture: ${ARCH}
Maintainer: Oğuz <kaptanoguz@users.noreply.github.com>
Depends: python3, python3-venv, ffmpeg, curl, xdg-utils
Recommends: vlc
Homepage: https://github.com/kaptanoguz/gyro
Description: Gyro — Modern Dizi ve Film İndirici
 Modüler kaynak eklentileri, paralel yt-dlp indirme motoru, dahili video
 oynatıcı ve modern web arayüzü ile yerel ve uzak medya indirici.
EOF

# postinst
cat >"${STAGE}/DEBIAN/postinst" <<'EOF'
#!/usr/bin/env bash
set -e

if [ "${1:-configure}" = "configure" ]; then
    rm -rf /opt/gyro/.venv
    python3 -m venv /opt/gyro/.venv
    /opt/gyro/.venv/bin/pip install --no-cache-dir --upgrade pip
    /opt/gyro/.venv/bin/pip install --no-cache-dir -r /opt/gyro/requirements.txt

    chown -R root:root /opt/gyro
    chmod -R a+rX /opt/gyro
    chmod 755 /opt/gyro/run.sh
    ln -sf /opt/gyro/run.sh /usr/bin/gyro

    gtk-update-icon-cache -f -t /usr/share/icons/hicolor >/dev/null 2>&1 || true
    update-desktop-database /usr/share/applications >/dev/null 2>&1 || true
fi

exit 0
EOF
chmod 0755 "${STAGE}/DEBIAN/postinst"

# prerm
cat >"${STAGE}/DEBIAN/prerm" <<'EOF'
#!/usr/bin/env bash
set -e

case "${1:-}" in
    remove|purge)
        rm -f /usr/bin/gyro
        rm -rf /opt/gyro/.venv
        find /opt/gyro -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
        ;;
esac

exit 0
EOF
chmod 0755 "${STAGE}/DEBIAN/prerm"

# Normalize permissions before build (mktemp -d creates 0700)
find "${STAGE}" -type d -exec chmod 0755 {} +
find "${STAGE}/opt/gyro" -type f ! -path "${STAGE}/opt/gyro/run.sh" -exec chmod 0644 {} +

dpkg-deb --root-owner-group --build "${STAGE}" "${DEB_FILE}"
(cd "${OUT_DIR}" && sha256sum "$(basename "${DEB_FILE}")" > SHA256SUMS.txt)

echo "Built: ${DEB_FILE}"
cat "${OUT_DIR}/SHA256SUMS.txt"
