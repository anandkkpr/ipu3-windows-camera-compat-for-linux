#!/usr/bin/env bash
# Re-probe the front camera sensor (OV5670) when its first probe failed.
#
# On this machine the OV5670 sometimes loses the race against its power rails
# during boot and fails to identify itself:
#
#   ov5670 i2c-INT3479:00: error -EIO: ov5670_identify_module() error
#
# Because the IPU3 camera graph completes all-or-nothing, that single failure
# leaves libcamera with *no* cameras at all (the media entities exist, but the
# subdevice device nodes are never created). Unbinding and rebinding the
# sensor gives it a second, usually successful, chance.
#
# Run as root (an installed systemd unit does this at boot):
#   systemctl start ipu3-camera-reprobe.service
#
# Exit status: 0 = sensor present (nothing to do or recovered), 1 = still
# missing after all attempts.
set -uo pipefail

CLIENT="${IPU3_FRONT_SENSOR_CLIENT:-i2c-INT3479:00}"
SENSOR="${IPU3_FRONT_SENSOR_NAME:-ov5670}"
DRV="/sys/bus/i2c/drivers/$SENSOR"
ATTEMPTS="${IPU3_REPROBE_ATTEMPTS:-5}"

sensor_present() {
	# The sensor's subdevice node exists only when its probe succeeded.
	for node in /sys/class/video4linux/*/name; do
		[ -r "$node" ] || continue
		# subdevice names carry the i2c address: "ov5670 3-0036"
		case "$(cat "$node" 2>/dev/null)" in
			"$SENSOR"|"$SENSOR "*) return 0 ;;
		esac
	done
	return 1
}

if [ ! -d "$DRV" ]; then
	printf 'driver %s not loaded, nothing to re-probe\n' "$SENSOR" >&2
	exit 1
fi

if sensor_present; then
	printf '%s is probed, no re-probe needed\n' "$SENSOR"
	exit 0
fi

if [ "$(id -u)" -ne 0 ]; then
	printf '%s is missing and re-probing needs root: run with sudo\n' "$SENSOR" >&2
	exit 1
fi

attempt=1
while [ "$attempt" -le "$ATTEMPTS" ]; do
	printf 'attempt %d/%d: re-probing %s\n' "$attempt" "$ATTEMPTS" "$CLIENT"
	# The client stays registered even when its probe failed, so unbind may
	# legitimately fail ("no such device"); the bind is what matters.
	if [ -e "$DRV/$CLIENT" ]; then
		echo "$CLIENT" > "$DRV/unbind" 2>/dev/null
		sleep 0.5
	fi
	echo "$CLIENT" > "$DRV/bind" 2>/dev/null
	sleep 1
	if sensor_present; then
		printf '%s recovered on attempt %d (graph complete)\n' "$SENSOR" "$attempt"
		exit 0
	fi
	attempt=$((attempt + 1))
done

printf '%s did not probe after %d attempts\n' "$SENSOR" "$ATTEMPTS" >&2
printf 'Check the kernel log: journalctl -k -b | grep -i %s\n' "$SENSOR" >&2
printf 'Recurring failures point at the camera power rails (docs/board-data-notes.md).\n' >&2
exit 1
