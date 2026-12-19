#!/usr/bin/env bash
# Keep the patched libcamera camera stack installed, system-wide.
#
# A libcamera package update replaces the patched library, the IPU3 IPA
# module and the tuning files. This script holds the patched copies in a
# system payload and re-applies them when they differ, so no user has to keep
# a source tree, a repository clone or a home directory around.
#
#   /usr/local/libexec/ipu3-camera-apply           # ensure (idempotent)
#   /usr/local/libexec/ipu3-camera-apply --boot    # ensure, then retry a
#                                                  # front-camera sensor probe
#   /usr/local/libexec/ipu3-camera-apply --status  # report only, change nothing
#   /usr/local/libexec/ipu3-camera-apply --publish-tuning DIR
#                                                  # install the YAMLs from DIR
#                                                  # (payload + live), no rebuild
#
# Payload: /usr/local/lib/ipu3-camera-patch/ (artifacts + MANIFEST)
# Installed by repatch-libcamera.sh; run by ipu3-camera-apply.service at boot
# and hourly by ipu3-camera-apply.timer.
#
# Must run as root. Exit status: 0 = stack is correct (possibly after
# re-applying), 1 = cannot correct (wrong libcamera version, missing payload).
set -uo pipefail

PAYLOAD="/usr/local/lib/ipu3-camera-patch"
TUNING_DIR_LIVE="/usr/share/libcamera/ipa/ipu3"
MANIFEST="$PAYLOAD/MANIFEST"
REPROBE="/usr/local/libexec/ipu3-camera-reprobe"

MODE="ensure"
case "${1:-}" in
	--boot) MODE="boot" ;;
	--status) MODE="status" ;;
	--publish-tuning) MODE="publish" ;;
	"") ;;
	*) printf 'unknown argument: %s\n' "$1" >&2; exit 2 ;;
esac

log() { printf '%s\n' "$*"; logger -t ipu3-camera-apply -- "$*" 2>/dev/null || true; }
fail() { log "ERROR: $*"; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "must run as root"

# Publishing tuning files is how you iterate by eye: it copies the YAMLs into
# the payload *and* the live directory, without a rebuild.
if [ "$MODE" = "publish" ]; then
	SRC_DIR="${2:-}"
	[ -d "$SRC_DIR" ] || fail "usage: $0 --publish-tuning /path/to/libcamera/tuning"
	install -d -o root -g root -m 0755 "$PAYLOAD" "$TUNING_DIR_LIVE"
	for yaml in ov5693.yaml ov5670.yaml; do
		[ -f "$SRC_DIR/$yaml" ] || continue
		install -o root -g root -m 0644 "$SRC_DIR/$yaml" "$PAYLOAD/$yaml"
		install -o root -g root -m 0644 "$SRC_DIR/$yaml" "$TUNING_DIR_LIVE/$yaml"
		log "published $yaml"
	done
	log "tuning published; restart the camera application to pick it up"
	exit 0
fi
[ -f "$MANIFEST" ] || fail "payload manifest missing: $MANIFEST"

# shellcheck disable=SC1090
. "$MANIFEST"   # PROVIDES_VERSION, IPA_MODULE_DIR, LIB_NAME, IPA_NAME

LIB_DST="/usr/lib64/$LIB_NAME"
SONAME="libcamera.so.${PROVIDES_VERSION%.*}"
IPA_DST="$IPA_MODULE_DIR/$IPA_NAME"
TUNING_DST="/usr/share/libcamera/ipa/ipu3"

pkg_version="$(rpm -q --qf '%{VERSION}' libcamera 2>/dev/null || true)"
if [ "$pkg_version" != "$PROVIDES_VERSION" ]; then
	log "libcamera is ${pkg_version:-unknown}, the payload patches $PROVIDES_VERSION: leaving the system files alone."
	log "A newer libcamera needs the patch ported: clone that tag, run the patcher, then repatch-libcamera.sh."
	exit 1
fi

CHANGED=0
changed() { CHANGED=1; log "updated $1"; }

# install_if_changed <source> <destination> <mode>
install_if_changed() {
	local src="$1" dst="$2" mode="$3"
	if [ -f "$dst" ] && [ "$(sha256sum "$src" | cut -d' ' -f1)" = "$(sha256sum "$dst" | cut -d' ' -f1)" ]; then
		return 0
	fi
	[ "$MODE" = "status" ] && { log "would update $dst"; CHANGED=1; return 0; }
	[ -f "$dst" ] && [ ! -e "$dst.orig" ] && cp -a "$dst" "$dst.orig"
	install -o root -g root -m "$mode" "$src" "$dst"
	changed "$dst"
}

install_if_changed "$PAYLOAD/$LIB_NAME" "$LIB_DST" 0755
install_if_changed "$PAYLOAD/$IPA_NAME" "$IPA_DST" 0755
for yaml in ov5693.yaml ov5670.yaml; do
	[ -f "$PAYLOAD/$yaml" ] || continue
	install_if_changed "$PAYLOAD/$yaml" "$TUNING_DST/$yaml" 0644
done

# The patched library must be the one the soname resolves to.
if [ "$(readlink -f "/usr/lib64/$SONAME" 2>/dev/null)" != "$LIB_DST" ]; then
	if [ "$MODE" = "status" ]; then
		log "would repoint /usr/lib64/$SONAME at $(basename "$LIB_DST")"
		CHANGED=1
	else
		ln -sfn "$(basename "$LIB_DST")" "/usr/lib64/$SONAME"
		changed "/usr/lib64/$SONAME (symlink)"
	fi
fi

# An unsigned module with a signature file beside it is isolated, which
# reintroduces the stream-renegotiation crash.
if [ -e "$IPA_DST.sign" ]; then
	if [ "$MODE" = "status" ]; then
		log "would move $IPA_DST.sign aside"
		CHANGED=1
	else
		mv "$IPA_DST.sign" "$IPA_DST.sign.dist-off"
		changed "$IPA_DST.sign -> .dist-off"
	fi
fi

# Front-camera sensor probe retry (IPU3 graph is all-or-nothing, so one
# failed sensor hides both cameras).
if [ "$MODE" = "boot" ] && [ -x "$REPROBE" ]; then
	"$REPROBE" || log "front sensor still not probed; run check-cameras-post-libcamera-patch.sh"
fi

if [ "$CHANGED" -eq 0 ]; then
	log "camera stack is current (libcamera $PROVIDES_VERSION, patched)"
else
	log "camera stack re-applied after an update"
fi
exit 0
