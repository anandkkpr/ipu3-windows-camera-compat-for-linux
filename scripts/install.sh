#!/usr/bin/env bash
# Install the IPU3 Windows-tablet camera modules as a DKMS package
# (auto-rebuilds on every future kernel update). Currently targets the
# Lenovo Miix 700-12ISK (80QL). Uses the files from this repository.
#
# Requirements: Fedora/RHEL-like system, kernel-devel for the running kernel,
# Secure Boot off (or self-sign the modules). Run as a normal user; sudo is
# used internally. Re-runnable.
set -euo pipefail

KVER="$(uname -r)"
PKG=ipu3-windows-camera-compat-for-linux
VER=1.0
SRCROOT="/usr/src/$PKG-$VER"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say() { printf '\n== %s ==\n' "$*"; }

say "Installing dkms and kernel-devel if missing"
command -v dkms >/dev/null 2>&1 || sudo dnf install -y dkms
rpm -q kernel-devel >/dev/null 2>&1 || sudo dnf install -y kernel-devel
if [ ! -e "/lib/modules/$KVER/build/Makefile" ]; then
	sudo dnf install -y "kernel-devel-$KVER"
fi

say "Fetching int3472 tps68470 sources for kernel $KVER"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cd "$WORK"
KEXACT="v$(echo "$KVER" | cut -d- -f1)"
KXY="v$(echo "$KEXACT" | cut -d. -f1-2)"
DIRPATH=drivers/platform/x86/intel/int3472
STABLE=https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/plain
TORVALDS=https://raw.githubusercontent.com/torvalds/linux
for f in tps68470.c tps68470_board_data.c tps68470.h; do
	if ! curl -sfLo "$f" "$STABLE/$DIRPATH/$f?h=$KEXACT"; then
		echo "stable tag $KEXACT not found, falling back to $TORVALDS tag $KXY"
		curl -sfLo "$f" "$TORVALDS/$KXY/$DIRPATH/$f" || {
			echo "failed to fetch $f"; exit 1;
		}
	fi
done

say "Patching board data with Miix 700 (80QL) data"
python3 "$REPO/patch/patch-board-data.py"

say "Assembling the DKMS source tree in $SRCROOT"
sudo rm -rf "$SRCROOT"
sudo mkdir -p "$SRCROOT"
sudo cp tps68470.c tps68470_board_data.c tps68470.h "$SRCROOT/"
sudo cp "$REPO/src/ad5823.c" "$SRCROOT/"
sudo cp "$REPO/src/Makefile" "$SRCROOT/"
sudo cp "$REPO/src/dkms.conf" "$SRCROOT/"

say "Migrating from older package names, if present"
for OLD in miix700-cameras ipu3-windows-camera-compat; do
	if sudo dkms status 2>/dev/null | grep -q "^$OLD/"; then
		sudo dkms remove "$OLD/1.0" --all
		sudo rm -rf "/usr/src/$OLD-1.0"
	fi
done

say "Registering, building and installing for kernel $KVER"
sudo dkms remove "$PKG/$VER" --all >/dev/null 2>&1 || true
sudo dkms add -m "$PKG" -v "$VER"
sudo dkms build -m "$PKG" -v "$VER" -k "$KVER"

# Replace any previously hand-installed copies with the dkms-managed ones.
sudo rm -f "/lib/modules/$KVER/updates/intel_skl_int3472_tps68470.ko"*
sudo rm -f "/lib/modules/$KVER/updates/ad5823.ko"*
sudo dkms install -m "$PKG" -v "$VER" -k "$KVER" --force
sudo depmod -a "$KVER"

say "DKMS status"
sudo dkms status

say "Where the modules load from now"
modinfo -n intel_skl_int3472_tps68470 || true
modinfo -n ad5823 || true

say "Installing the boot-time front-camera re-probe"
# The OV5670 sometimes loses the boot race against its power rails and never
# identifies itself; because the IPU3 graph is all-or-nothing that hides BOTH
# cameras. This unit re-probes it once, before the display manager starts.
sudo install -d -o root -g root -m 0755 /usr/local/libexec
sudo install -o root -g root -m 0755 \
	"$REPO/scripts/reprobe-camera-sensor.sh" /usr/local/libexec/ipu3-camera-reprobe
sudo install -o root -g root -m 0644 \
	"$REPO/systemd/ipu3-camera-reprobe.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable ipu3-camera-reprobe.service >/dev/null

say "If libcamera-tools is installed, camera list:"
command -v cam >/dev/null 2>&1 && cam --list || \
	echo "(cam not installed; skipping)"

echo
echo "Done. Kernel updates now rebuild both modules automatically"
echo "(dkms autoinstall on kernel install / boot). If a build ever fails"
echo "on a future kernel series, check:"
echo "  sudo dkms status"
echo "  sudo cat /var/lib/dkms/$PKG/$VER/build/make.log"
echo
echo "If the front camera ever fails to probe at boot (both cameras then"
echo "vanish), the installed ipu3-camera-reprobe.service retries it"
echo "automatically. To retry by hand right now:"
echo "  sudo systemctl start ipu3-camera-reprobe.service"
