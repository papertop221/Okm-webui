#!/data/data/com.termux/files/usr/bin/bash
# Pasang / hapus OKM WebUI di Termux.
#   bash install.sh             pasang (atau update)
#   bash install.sh --uninstall hapus
set -e

[ -z "$PREFIX" ] && PREFIX="/data/data/com.termux/files/usr"
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$PREFIX/share/okm-webui"
BIN="$PREFIX/bin/okm-web"

if [ "$1" == "--uninstall" ]; then
	rm -rf "$DEST" "$BIN"
	echo "[+] OKM WebUI dihapus. Database & pengaturan OKM tidak disentuh."
	exit 0
fi

if [ ! -f "$PREFIX/share/origami-kernel/init_run.sh" ]; then
	echo "[!] Origami Kernel Manager belum terpasang. WebUI butuh OKM."
	echo "    Unduh .deb dari https://github.com/Rem01Gaming/origami_kernel_manager/releases"
	echo "    lalu: apt install ./origami-kernel.deb"
fi

need=""
command -v python3 >/dev/null 2>&1 || need="$need python"
command -v sqlite3 >/dev/null 2>&1 || need="$need sqlite"
if [ -n "$need" ]; then
	echo "[*] Memasang:$need"
	pkg install -y $need
fi

mkdir -p "$DEST"
cp "$SRC/server.py" "$SRC/bridge.sh" "$SRC/index.html" "$DEST/"
sed "1s|^#!.*|#!$PREFIX/bin/bash|" "$SRC/okm-web" >"$BIN"
sed -i "1s|^#!.*|#!$PREFIX/bin/bash|" "$DEST/bridge.sh"
sed -i "1s|^#!.*|#!$PREFIX/bin/python3|" "$DEST/server.py"
chmod 755 "$BIN" "$DEST/bridge.sh" "$DEST/server.py"
chmod 644 "$DEST/index.html"

echo "[+] OKM WebUI terpasang. Jalankan: okm-web"
