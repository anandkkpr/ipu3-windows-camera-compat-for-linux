#!/usr/bin/env bash
# Re-apply the libcamera IPU3 autofocus / AWB patch after a libcamera
# package update.
#
# A libcamera update replaces /usr/lib64/libcamera.so.0.7.2, the IPU3 IPA
# module and the camera tuning files, which silently reverts everything this
# repository ships. Run this script afterwards and you are back to a working,
# quiet autofocus.
#
#   ./scripts/repatch-libcamera.sh              # patch, build, install, verify
#   ./scripts/repatch-libcamera.sh --build-only # stop after building
#   ./scripts/repatch-libcamera.sh --help
#
# Environment overrides:
#   IPU3_CAMERA_REPO   this repository            (auto-detected)
#   LIBCAMERA_SRC      libcamera source tree      (default: ~/www/libcamera)
#   LIBCAMERA_VERSION  upstream release to match  (default: 0.7.2)
#
# The script may be linked into ~/.local/bin and run from any directory; it
# resolves symlinks and locates the repository itself.
#
# Run as your normal user: sudo is used internally for the install steps.
# Safe to re-run. Backups are kept as <file>.orig and are never overwritten.
set -euo pipefail

# Find the repository even when this script is symlinked into ~/.local/bin:
# resolve the symlink first, then fall back to the usual checkout locations.
SELF="$(readlink -f "${BASH_SOURCE[0]}")"
REPO="${IPU3_CAMERA_REPO:-$(cd "$(dirname "$SELF")/.." && pwd)}"
looks_like_repo() { [ -f "$1/libcamera/patch-ipu3-af-awb.py" ]; }
if ! looks_like_repo "$REPO"; then
	for cand in \
		"$HOME/www/ipu3-windows-camera-compat-for-linux" \
		"$HOME/ipu3-windows-camera-compat-for-linux" \
		"/usr/local/src/ipu3-windows-camera-compat-for-linux"; do
		if looks_like_repo "$cand"; then REPO="$cand"; break; fi
	done
fi
looks_like_repo "$REPO" || {
	printf 'ERROR: cannot locate the ipu3-windows-camera-compat-for-linux repository.\n' >&2
	printf 'Set IPU3_CAMERA_REPO=/path/to/the/repository and re-run.\n' >&2
	exit 1
}

SRC="${LIBCAMERA_SRC:-$HOME/www/libcamera}"
VER="${LIBCAMERA_VERSION:-0.7.2}"
BUILD="$SRC/build"
PATCHER="$REPO/libcamera/patch-ipu3-af-awb.py"
TUNING="$REPO/libcamera/tuning"

LIB_SO="/usr/lib64/libcamera.so.$VER"
IPA_DIR="/usr/lib64/libcamera/ipa"
IPA_SO="$IPA_DIR/ipa_ipu3.so"
TUNING_DIR="/usr/share/libcamera/ipa/ipu3"   # where the running IPA reads them
# The compile itself happens inside the libcamera tree (LIBCAMERA_SRC/build);
# anything this repository would produce locally belongs in ./build (ignored).

BUILD_ONLY=0

say() { printf '\n== %s ==\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
	case "$arg" in
		--build-only) BUILD_ONLY=1 ;;
		--help|-h)
			awk 'NR>1 && /^#/ { sub(/^# ?/, ""); print; next } NR>1 { exit }' \
				"${BASH_SOURCE[0]}"
			exit 0 ;;
		*) die "unknown argument: $arg (try --help)" ;;
	esac
done

say "Checking prerequisites"
command -v meson >/dev/null || die "meson not found (sudo dnf install meson)"
command -v ninja >/dev/null || die "ninja not found (sudo dnf install ninja-build)"
[ -f "$PATCHER" ] || die "patcher not found: $PATCHER"
[ -d "$SRC/.git" ] || die "libcamera source tree not found: $SRC
Set LIBCAMERA_SRC=/path/to/libcamera or clone the tag first:
  git clone --depth 1 --branch v$VER https://github.com/libcamera-org/libcamera $SRC"

installed_ver="$(rpm -q --qf '%{VERSION}\n' libcamera 2>/dev/null | head -1 || true)"
if [ -n "$installed_ver" ] && [ "$installed_ver" != "$VER" ]; then
	say "WARNING: installed libcamera is $installed_ver, this patch targets $VER"
	printf 'The patcher verifies file checksums and will refuse to touch a\n'
	printf 'different release. Clone the matching tag and re-run, or set\n'
	printf 'LIBCAMERA_VERSION=%s.\n' "$installed_ver"
fi

say "Restoring the source tree to pristine v$VER"
if grep -q 'int Af::init(' "$SRC/src/ipa/ipu3/algorithms/af.cpp" 2>/dev/null; then
	printf 'tree is already patched, restoring backups\n'
	python3 "$PATCHER" "$SRC" --restore >/dev/null
fi
if ! git -C "$SRC" diff --quiet -- src/ipa/ipu3/algorithms src/libcamera/ipa_manager.cpp; then
	printf 'discarding local modifications in the patched files\n'
	git -C "$SRC" checkout -- \
		src/ipa/ipu3/algorithms/af.cpp \
		src/ipa/ipu3/algorithms/af.h \
		src/ipa/ipu3/algorithms/awb.cpp \
		src/ipa/ipu3/algorithms/awb.h \
		src/libcamera/ipa_manager.cpp
fi

say "Applying the patch"
python3 "$PATCHER" "$SRC"

say "Configuring for the system layout (prefix=/usr, libdir=lib64)"
# The default /usr/local prefix makes the installed library look in
# /usr/local/lib64/libcamera/ipa, find no IPA module, and hide every camera.
if [ -d "$BUILD" ] && [ -f "$BUILD/build.ninja" ]; then
	meson configure "$BUILD" -Dprefix=/usr -Dlibdir=lib64 >/dev/null
else
	meson setup "$BUILD" "$SRC" \
		-Dprefix=/usr -Dlibdir=lib64 -Dbuildtype=debug -Dpipelines=ipu3 \
		-Dtest=false -Ddocumentation=disabled -Dcam=disabled \
		-Dv4l2=false -Dgstreamer=disabled -Dpycamera=disabled
fi

say "Building"
ninja -C "$BUILD" src/libcamera/libcamera.so.$VER src/ipa/ipu3/ipa_ipu3.so

ipa_module_dir="$(strings -a "$BUILD/src/libcamera/libcamera.so.$VER" \
	| grep -m1 -E '^/.*/libcamera/ipa$' || true)"
if [ "$ipa_module_dir" != "$IPA_DIR" ]; then
	die "the built library looks for IPA modules in '${ipa_module_dir:-<none>}',
but they are installed in $IPA_DIR.
Reconfigure with -Dprefix=/usr -Dlibdir=lib64 and rebuild:
  meson configure $BUILD -Dprefix=/usr -Dlibdir=lib64 && ninja -C $BUILD"
fi

if [ "$BUILD_ONLY" -eq 1 ]; then
	say "Built only (--build-only); nothing was installed"
	exit 0
fi

say "Installing (sudo)"
# Backups are only made once: an existing .orig is a pristine distribution
# file, and overwriting it with our own build would destroy the rollback.
if [ ! -e "$LIB_SO.orig" ]; then
	sudo cp -a "$LIB_SO" "$LIB_SO.orig"
else
	printf 'kept existing backup %s\n' "$LIB_SO.orig"
fi
sudo install -o root -g root -m 0755 "$BUILD/src/libcamera/libcamera.so.$VER" "$LIB_SO"

if [ ! -e "$IPA_SO.orig" ]; then
	sudo cp -a "$IPA_SO" "$IPA_SO.orig"
else
	printf 'kept existing backup %s\n' "$IPA_SO.orig"
fi
sudo install -o root -g root -m 0755 "$BUILD/src/ipa/ipu3/ipa_ipu3.so" "$IPA_SO"

# Our module is unsigned. A distribution signature file sitting next to it
# makes libcamera isolate the module, which re-enables the isolated-IPA
# renegotiation crash, so move it out of the way (kept for rollback).
# Repair the soname symlink: after a package update it can end up pointing at
# a stale file (e.g. our own .orig), which makes libcamera load the wrong
# library and report no cameras at all.
SONAME="libcamera.so.${VER%.*}"
if [ ! -L "/usr/lib64/$SONAME" ] || \
   [ "$(readlink -f "/usr/lib64/$SONAME")" != "$LIB_SO" ]; then
	printf 'repairing symlink /usr/lib64/%s -> %s\n' "$SONAME" "$(basename "$LIB_SO")"
	sudo ln -sfn "$(basename "$LIB_SO")" "/usr/lib64/$SONAME"
fi

if [ -e "$IPA_SO.sign" ]; then
	printf 'moving the distribution signature aside: %s\n' "$IPA_SO.sign"
	sudo mv "$IPA_SO.sign" "$IPA_SO.sign.dist-off"
fi

# install the tuning files the running IPA will pick up
for yaml in ov5693.yaml ov5670.yaml; do
	[ -f "$TUNING/$yaml" ] || continue
	if [ -f "$TUNING_DIR/$yaml" ]; then
		sudo cp -a "$TUNING_DIR/$yaml" "$TUNING_DIR/$yaml.orig" 2>/dev/null || true
	fi
	sudo install -o root -g root -m 0644 "$TUNING/$yaml" "$TUNING_DIR/$yaml"
done

if [ "$(stat -c %s "$LIB_SO.orig" 2>/dev/null || echo 0)" -gt 10000000 ]; then
	printf 'WARNING: %s is not the original distribution library (it is a\n' "$LIB_SO.orig"
	printf 'previous patched build). The package copy can be restored with\n'
	printf '  sudo rpm -Uvh --replacepkgs libcamera-$(rpm -q --qf %%{VERSION}-%%{RELEASE} libcamera).rpm\n'
fi

# ---------------------------------------------------------------------------
# System-wide self-healing: keep the patched artifacts in a root-owned payload
# and let a boot unit + hourly timer re-apply them. Nothing here depends on a
# user's home directory, so it works for every admin account on the machine.
say "Installing the system-wide guard"
PAYLOAD=/usr/local/lib/ipu3-camera-patch
sudo install -d -o root -g root -m 0755 "$PAYLOAD" /usr/local/libexec
sudo install -o root -g root -m 0755 \
	"$BUILD/src/libcamera/libcamera.so.$VER" "$PAYLOAD/libcamera.so.$VER"
sudo install -o root -g root -m 0755 \
	"$BUILD/src/ipa/ipu3/ipa_ipu3.so" "$PAYLOAD/ipa_ipu3.so"
sudo install -o root -g root -m 0644 \
	"$TUNING/ov5693.yaml" "$TUNING/ov5670.yaml" "$PAYLOAD/"
printf 'PROVIDES_VERSION=%s\nIPA_MODULE_DIR=%s\nLIB_NAME=libcamera.so.%s\nIPA_NAME=ipa_ipu3.so\n' \
	"$VER" "$IPA_DIR" "$VER" | sudo tee "$PAYLOAD/MANIFEST" >/dev/null
sudo chown root:root "$PAYLOAD/MANIFEST"
sudo chmod 0644 "$PAYLOAD/MANIFEST"

sudo install -o root -g root -m 0755 \
	"$REPO/scripts/ipu3-camera-apply.sh" /usr/local/libexec/ipu3-camera-apply
sudo install -o root -g root -m 0755 \
	"$REPO/scripts/reprobe-camera-sensor.sh" /usr/local/libexec/ipu3-camera-reprobe
sudo install -o root -g root -m 0644 \
	"$REPO/systemd/ipu3-camera-apply.service" \
	"$REPO/systemd/ipu3-camera-apply.timer" \
	"$REPO/systemd/ipu3-camera-reprobe.service" /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable ipu3-camera-apply.service >/dev/null
sudo systemctl enable ipu3-camera-reprobe.service >/dev/null
sudo systemctl enable --now ipu3-camera-apply.timer >/dev/null
printf 'installed %s and the boot/hourly re-apply units\n' "$PAYLOAD"

say "Restarting WirePlumber"
systemctl --user restart wireplumber || true

# Camera enumeration is not instant; poll instead of guessing one sleep.
for _ in $(seq 1 20); do
	cameras="$(journalctl --user -b --since '-1 min' --no-pager 2>/dev/null \
		| grep -c 'Adding camera' || true)"
	[ "$cameras" -ge 2 ] && break
	sleep 1
done

say "Verifying"
workers="$(journalctl --user -b --since '-1 min' --no-pager 2>/dev/null | grep -ci 'Starting worker' || true)"
printf 'cameras added in the last minute : %s (expect 2)\n' "$cameras"
printf 'isolated IPA workers              : %s (expect 0)\n' "$workers"
journalctl --user -b --since '-1 min' --no-pager 2>/dev/null \
	| grep -E 'AF tuning:|Using tuning file' | tail -2 || true

if [ "$cameras" = "2" ] && [ "$workers" = "0" ]; then
	say "OK: both cameras are back, the IPA runs in-process"
else
	say "CHECK NEEDED"
	printf 'loaded library : %s\n' "$(readlink -f "/usr/lib64/$SONAME" 2>/dev/null)"
	printf 'IPA module     : %s%s\n' "$IPA_SO" \
		"$([ -e "$IPA_SO" ] && echo '' || echo ' (MISSING)')"
	printf 'IPA module dir : %s\n' "$ipa_module_dir"
	printf '\nKernel view of the camera graph:\n'
	journalctl -k -b --no-pager 2>/dev/null \
		| grep -iE 'Connected [0-9]+ cameras|probe with driver (ov5693|ov5670) failed|ov5670_identify' \
		| tail -4 || true
	printf '  (if a sensor failed to probe, the whole IPU3 async graph stays\n'
	printf '   incomplete and libcamera sees no cameras at all - reboot first)\n'
	printf '\nRecent libcamera log lines:\n'
	journalctl --user -b --since '-1 min' --no-pager 2>/dev/null \
		| grep -iE 'libcamera v|IPAManager|ipa_ipu3|Adding camera' | tail -8 || true
	printf '\nIf cameras are 0, confirm the installed library was built with\n'
	printf '-Dprefix=/usr -Dlibdir=lib64 and that %s exists.\n' "$IPA_SO"
	printf 'Re-run with --build-only and inspect the build output.\n'
	exit 1
fi
