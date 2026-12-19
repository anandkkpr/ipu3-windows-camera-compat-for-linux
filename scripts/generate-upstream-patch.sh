#!/usr/bin/env bash
# Generate a git-format patch of the Miix 700 board-data change against a
# pristine upstream tps68470_board_data.c, for submission to linux-media.
#
# Usage: scripts/generate-upstream-patch.sh [kernel-tag]  (default: tag
# matching the running kernel, e.g. v7.3.9; falls back to torvalds vX.Y)
# Writes: build/0001-...-Miix-700.patch (git-ignored scratch directory).
#
# The patch is generated from a byte-exact pristine fetch (not from any
# locally modified copy), so the diff is clean and applies with `git am`.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KEXACT="${1:-v$(uname -r | cut -d- -f1)}"
KXY="v$(echo "$KEXACT" | cut -d. -f1-2)"
DIRPATH=drivers/platform/x86/intel/int3472
STABLE=https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git/plain
TORVALDS=https://raw.githubusercontent.com/torvalds/linux

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo "Fetching pristine tps68470_board_data.c ($KEXACT)"
if ! curl -sfLo "$WORK/orig.c" "$STABLE/$DIRPATH/tps68470_board_data.c?h=$KEXACT"; then
	echo "stable tag $KEXACT not found, falling back to $TORVALDS tag $KXY"
	curl -sfLo "$WORK/orig.c" "$TORVALDS/$KXY/$DIRPATH/tps68470_board_data.c"
fi

cp "$WORK/orig.c" "$WORK/tps68470_board_data.c"
( cd "$WORK" && python3 "$REPO/patch/patch-board-data.py" )

mkdir -p "$REPO/build"
OUT="$REPO/build/0001-platform-x86-int3472-Add-TPS68470-board-data-for-Lenovo-Miix-700.patch"
{
	cat <<'HDR'
From: TODO-YOUR-NAME <you@example.com>
Subject: [PATCH] platform/x86: int3472: Add TPS68470 board data for the
 Lenovo Miix 700-12ISK

Add board data for the Lenovo Miix 700-12ISK (80QL): INT3472/TPS68470 PMIC
wiring for its two IPU3-connected camera modules:

 - rear: OmniVision OV5693 + AD5823 autofocus VCM (ACPI INT33BE, CAM1)
 - front: OmniVision OV5670, fixed focus (ACPI INT3479, CAM2)

The regulator mapping was measured by userspace i2c probing on the
physical device (see docs/board-data-notes.md in the ipu3-windows-camera-compat-for-linux
repository): VSIO must be always-on because it also powers both camera
i2c buses (S_I2C passthrough and module pull-ups), and the CORE buck
never stays enabled on this unit, so both sensors' 1.2V digital rails
are powered from AUX1 instead. The rear sensor is released from reset by
the PMIC's s_resetn output (tps68470 GPIO 9, active-low). GPIO0 (module
power gate) and GPIO1 (daisy-chain SDA) must never be driven.

Without this board data the int3472-tps68470 probe fails, so neither
camera works on this machine.

TODO: adjust the commit message to kernel submission conventions, add
your Signed-off-by, and run scripts/checkpatch.pl before sending to
linux-media@vger.kernel.org.
---
HDR
	diff -u "$WORK/orig.c" "$WORK/tps68470_board_data.c" | \
		sed -e "1s|$WORK/orig.c|a/$DIRPATH/tps68470_board_data.c|" \
		    -e "2s|$WORK/tps68470_board_data.c|b/$DIRPATH/tps68470_board_data.c|"
} > "$OUT"
echo "Wrote $OUT"
