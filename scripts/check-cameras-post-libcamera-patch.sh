#!/usr/bin/env bash
# Diagnose the IPU3 cameras after installing (or re-applying) the libcamera
# patch. Read-only: it needs no root and changes nothing.
#
#   ./scripts/check-cameras-post-libcamera-patch.sh
#   ./scripts/check-cameras-post-libcamera-patch.sh --verbose
#
# It checks, in order, the kernel side (modules, sensor probes, device
# nodes), the libcamera install (loaded library, IPA module, signature file,
# tuning), camera enumeration, and the WirePlumber state (camera count,
# isolated IPA workers). At the end it prints a summary of what it found and
# concrete next steps for anything that is wrong.
#
# Exit status: 0 = everything healthy, 1 = at least one problem found,
# 2 = could not gather enough information to judge.
set -uo pipefail

VER="${LIBCAMERA_VERSION:-0.7.2}"
IPA_DIR="/usr/lib64/libcamera/ipa"
IPA_SO="$IPA_DIR/ipa_ipu3.so"
TUNING_DIR="/usr/share/libcamera/ipa/ipu3"
LIB_SO="/usr/lib64/libcamera.so.$VER"
SONAME="libcamera.so.${VER%.*}"
VERBOSE=0

for arg in "$@"; do
	case "$arg" in
		--verbose|-v) VERBOSE=1 ;;
		--help|-h)
			awk 'NR>1 && /^#/ { sub(/^# ?/, ""); print; next } NR>1 { exit }' \
				"${BASH_SOURCE[0]}"
			exit 0 ;;
		*) printf 'unknown argument: %s\n' "$arg" >&2; exit 2 ;;
	esac
done

ISSUES=()      # short problem descriptions
ADVICE=()      # matching next steps
SUMMARY=()     # key=value facts for the summary block

pass() { printf '  \033[32mPASS\033[0m  %s\n' "$*"; }
note() { printf '  \033[33mNOTE\033[0m  %s\n' "$*"; }
problem() {
	printf '  \033[31mFAIL\033[0m  %s\n' "$*"
	ISSUES+=("$1")
	ADVICE+=("$2")
}
section() { printf '\n== %s ==\n' "$*"; }
kv() { SUMMARY+=("$1=$2"); }

journal_k() { journalctl -k -b --no-pager 2>/dev/null; }

# A sensor's subdevice node exists only while its probe succeeded; the kernel
# log keeps failures that were later recovered from.
sensor_present() {
	local want="$1" node
	for node in /sys/class/video4linux/*/name; do
		[ -r "$node" ] || continue
		case "$(cat "$node" 2>/dev/null)" in
			"$want"|"$want "*) return 0 ;;
		esac
	done
	return 1
}
journal_u() { journalctl --user -b --since '-10 min' --no-pager 2>/dev/null; }

# ---------------------------------------------------------------- kernel ---
section "Kernel"
KREL="$(uname -r)"
kv kernel "$KREL"
printf '  running kernel: %s\n' "$KREL"

missing=()
for mod in intel_skl_int3472_tps68470 ad5823 ov5693 ov5670 ipu3_cio2 ipu3_imgu; do
	[ -d "/sys/module/$mod" ] || missing+=("$mod")
done
if [ ${#missing[@]} -eq 0 ]; then
	pass "all camera modules are loaded"
else
	problem "modules not loaded: ${missing[*]}" \
		"Run ./scripts/install.sh (DKMS build for $KREL) and reboot."
fi

dks="$(dkms status 2>/dev/null | grep -i 'miix700\|ipu3-windows' || true)"
if [ -n "$dks" ]; then
	printf '  dkms: %s\n' "$dks"
	kv dkms "$(printf '%s' "$dks" | awk -F'[,:]' '{gsub(/ /,"",$2); print $2}')"
else
	note "no DKMS package registered (kernel modules would not survive an update)"
fi

connected="$(journal_k | grep -o 'Connected [0-9]* cameras' | tail -1 || true)"
probe_fail="$(journal_k | grep -E 'probe with driver (ov5693|ov5670) failed' | tail -1 || true)"
[ -n "$connected" ] && kv kernel_graph "$connected"
if [ -n "$connected" ] && [ -z "$probe_fail" ]; then
	pass "kernel: $connected"
else
	failed_sensor="$(printf '%s' "$probe_fail" | grep -oE 'ov(5693|5670)' | tail -1 || true)"
	if [ -n "$probe_fail" ] && [ -n "$failed_sensor" ] && sensor_present "$failed_sensor"; then
		note "$failed_sensor failed its first probe this boot but has since recovered (node present)"
	elif [ -n "$probe_fail" ]; then
		problem "a sensor failed to probe: $(printf '%s' "$probe_fail" | sed 's/.*kernel: //')" \
			"The IPU3 graph completes all-or-nothing, so one failed sensor hides
         BOTH cameras. Retry without rebooting:
           sudo systemctl start ipu3-camera-reprobe.service
         If it keeps happening the camera power rails need checking
         (docs/board-data-notes.md)."
	else
		problem "the kernel did not report connected cameras" \
			"Check dmesg for int3472/cio2 errors; the board-data patch may be
         missing. Run ./scripts/install.sh and reboot."
	fi
fi

subdevs="$(ls /dev/v4l-subdev* 2>/dev/null | wc -l)"
kv subdev_nodes "$subdevs"
if [ "$subdevs" -ge 8 ]; then
	pass "sensor/CSI-2 subdevice nodes present ($subdevs v4l-subdev nodes)"
else
	problem "only $subdevs subdevice nodes (expected ~9)" \
		"Without sensor subdevices libcamera cannot build cameras; usually a
         sensor probe failure at boot — reboot, then re-run this check."
fi
for md in /dev/media0 /dev/media1; do
	[ -e "$md" ] || note "missing $md (unexpected)"
done

# -------------------------------------------------------------- libcamera ---
section "libcamera install"
loaded="$(readlink -f "/usr/lib64/$SONAME" 2>/dev/null || true)"
kv loaded_library "${loaded:-none}"
printf '  %s -> %s\n' "$SONAME" "${loaded:-<missing>}"
if [ -z "$loaded" ]; then
	problem "$SONAME is missing" "Re-run ./scripts/repatch-libcamera.sh."
elif [ "$loaded" != "$LIB_SO" ]; then
	problem "$SONAME points at $(basename "$loaded"), not $(basename "$LIB_SO")" \
		"A stale library is being loaded (a package update can leave the
         symlink pointing at .orig). Re-run ./scripts/repatch-libcamera.sh,
         which repairs the symlink."
else
	pass "soname symlink points at the installed library"
fi

lib_ipa_dir="$(strings -a "$LIB_SO" 2>/dev/null | grep -m1 -E '^/.*/libcamera/ipa$' || true)"
kv library_ipa_dir "${lib_ipa_dir:-?}"
if [ "$lib_ipa_dir" = "$IPA_DIR" ]; then
	pass "library looks for IPA modules in $IPA_DIR"
else
	problem "library looks for IPA modules in '${lib_ipa_dir:-<none>}'" \
		"The build was configured with the default /usr/local prefix, so it
         finds no IPA module and reports no cameras. Reconfigure and rebuild:
           meson configure <src>/build -Dprefix=/usr -Dlibdir=lib64
           ninja -C <src>/build src/libcamera/libcamera.so.$VER src/ipa/ipu3/ipa_ipu3.so
         then re-run ./scripts/repatch-libcamera.sh."
fi

if [ -f "$IPA_SO" ]; then
	pass "IPA module present: $IPA_SO"
else
	problem "IPA module missing: $IPA_SO" \
		"Re-run ./scripts/repatch-libcamera.sh to install it."
fi
if [ -e "$IPA_SO.sign" ]; then
	problem "a signature file sits next to our unsigned IPA module" \
		"libcamera then isolates the module and the stream-renegotiation
         crash returns. Move it aside:
           sudo mv $IPA_SO.sign $IPA_SO.sign.dist-off"
else
	pass "no signature file beside the module (loads in-process)"
fi

for yaml in ov5693.yaml ov5670.yaml; do
	if [ -f "$TUNING_DIR/$yaml" ]; then
		pass "tuning present: $TUNING_DIR/$yaml"
	else
		problem "tuning missing: $TUNING_DIR/$yaml" \
			"Re-run ./scripts/repatch-libcamera.sh to install the tuning files."
	fi
done
if [ -f "$TUNING_DIR/ov5693.yaml" ]; then
	af="$(grep -E '^\s+(focusHold|coarseSearchStep|maxCoarsePosition|fineSweepSamples|maxRescans):' \
		"$TUNING_DIR/ov5693.yaml" 2>/dev/null | tr -s ' ' | tr '\n' ' ' || true)"
	[ -n "$af" ] && printf '  rear AF tuning: %s\n' "$af"
	kv rear_tuning "$(printf '%s' "$af" | sed 's/#.*//' | tr -s ' ' | tr '\n' ' ')"
fi

# ------------------------------------------------------------ enumeration ---
section "Enumeration"
cam_out="$(cam -l 2>&1 || true)"
n_cam="$(printf '%s\n' "$cam_out" | grep -cE '^[0-9]+: ' || true)"
kv cameras "$n_cam"
if printf '%s' "$cam_out" | grep -q 'Device or resource busy'; then
	problem "enumeration failed: device busy" \
		"Another process (usually WirePlumber right after boot) holds the
         media device. Restart it and retry:
           systemctl --user restart wireplumber
         If it persists, close camera applications."
elif [ "$n_cam" -ge 2 ]; then
	pass "$n_cam cameras found: $(printf '%s' "$cam_out" | grep -E '^[0-9]+: ' | sed 's/^[0-9]*: //' | paste -sd', ' -)"
else
	# No cameras: find out automatically whether the kernel ever completed
	# the graph, because one failed sensor hides both cameras.
	now_fail="$(journal_k | grep -E 'probe with driver (ov5693|ov5670) failed' | tail -1 || true)"
	now_graph="$(journal_k | grep -o 'Connected [0-9]* cameras' | tail -1 || true)"
	old_fail="$(journalctl -k --no-pager 2>/dev/null \
		| grep -E 'probe with driver (ov5693|ov5670) failed' | tail -1 || true)"

	if [ -n "$now_fail" ] && [ -n "$failed_sensor" ] && sensor_present "$failed_sensor"; then
		problem "cam -l lists $n_cam camera(s)" \
			"The sensor that failed at boot has since recovered, so this is a
         libcamera-side problem: check the symlink, IPA directory, module and
         signature checks above, then re-run ./scripts/repatch-libcamera.sh."
	elif [ -n "$now_fail" ]; then
		printf '  cause: %s\n' "$(printf '%s' "$now_fail" | sed 's/.*kernel: //')"
		problem "cam -l lists $n_cam camera(s): a sensor failed to probe this boot" \
			"A failed sensor leaves the IPU3 async graph incomplete, so
         libcamera sees no cameras at all (the media entities exist, but the
         subdevice nodes are never created). Retry the probe without
         rebooting:
           sudo systemctl start ipu3-camera-reprobe.service
         (installed by ./scripts/install.sh; it also runs automatically at
         boot). If that does not help, reboot; if the same sensor keeps
         failing, check the camera power rails in docs/board-data-notes.md.
         While it is in this state the back camera is not lost, it is simply
         not exposed."
	elif [ -n "$old_fail" ] && [ -z "${now_fail:-}" ]; then
		note "a sensor failed to probe in an earlier boot ($(printf '%s' "$old_fail" | sed 's/.*kernel: //'))"
		note "this boot is clean — reboot again if cameras are still missing"
		problem "cam -l lists $n_cam camera(s)" \
			"The kernel graph was healthy earlier, so this points at the
         installed library or IPA module; the checks above name the fix."
	elif [ -n "$now_graph" ]; then
		problem "cam -l lists $n_cam camera(s) although the kernel reports '$now_graph'" \
			"The kernel side is fine, so the problem is in libcamera: confirm the
         soname symlink, the library's IPA directory, the module and the
         signature file checks above, then re-run ./scripts/repatch-libcamera.sh."
	else
		problem "cam -l lists $n_cam camera(s) and the kernel reported no camera graph" \
			"The board-data patch may be missing or a module failed to load. Run
         ./scripts/install.sh (DKMS), reboot, and re-run this check."
	fi
fi
if [ "$VERBOSE" -eq 1 ]; then
	printf '%s\n' "$cam_out" | sed 's/^/    /'
fi

ipa_state="$(printf '%s' "$cam_out" | grep -m1 -E 'is not signed|is signed' || true)"
if [ -n "$ipa_state" ]; then
	printf '  %s\n' "$(printf '%s' "$ipa_state" | sed 's/.*DEBUG //')"
	if printf '%s' "$ipa_state" | grep -q 'is not signed'; then
		pass "IPA module is unsigned and accepted (runs in-process)"
	fi
fi

# ------------------------------------------------------------- wireplumber ---
section "Session (WirePlumber)"
if systemctl --user is-active --quiet wireplumber; then
	pass "WirePlumber is running"
else
	problem "WirePlumber is not running" \
		"Start it: systemctl --user start wireplumber"
fi
added="$(journal_u | grep -c 'Adding camera' || true)"
workers="$(journal_u | grep -ci 'Starting worker' || true)"
kv wireplumber_cameras "$added"
kv isolated_workers "$workers"
printf '  cameras registered in the last 10 min: %s\n' "$added"
if [ "$workers" -eq 0 ]; then
	pass "no isolated IPA worker (module runs in-process)"
else
	problem "$workers isolated IPA worker start(s)" \
		"Means the module is being isolated: a signature file is probably
         back (see above) or the patched library is not the one loaded."
fi

# --------------------------------------------------------------- coredumps ---
section "Crashes"
if command -v coredumpctl >/dev/null 2>&1; then
	boot_time="$(uptime -s 2>/dev/null || echo '-1 day')"
	recent="$(coredumpctl list --no-pager --since "$boot_time" 2>/dev/null \
		| grep -cE 'wireplumber|snapshot|kamoso|ipa' || true)"
	kv recent_coredumps "$recent"
	if [ "$recent" -eq 0 ]; then
		pass "no camera-related coredumps since this boot"
	else
		problem "$recent camera-related coredump(s) since this boot ($boot_time)" \
			"Inspect with: coredumpctl info <name>
         The isolated-IPA crash is fixed by the in-process patch; coredumps
         here mean the patched library is not loaded."
	fi
else
	note "coredumpctl not available, cannot check crashes"
fi

# ----------------------------------------------------------------- summary ---
section "Summary"
for entry in "${SUMMARY[@]}"; do
	printf '  %-22s %s\n' "${entry%%=*}" "${entry#*=}"
done

if [ ${#ISSUES[@]} -eq 0 ]; then
	printf '\n\033[32mAll checks passed: both cameras are usable.\033[0m\n'
	printf 'Open Kamoso or GNOME Snapshot on the back camera: one short burst\n'
	printf 'of lens movement, sharp within ~2-3 s, quiet afterwards.\n'
	exit 0
fi

printf '\n\033[31m%d problem(s) found:\033[0m\n' "${#ISSUES[@]}"
for i in "${!ISSUES[@]}"; do
	printf '\n%d. %s\n' "$((i + 1))" "${ISSUES[$i]}"
	printf '%s\n' "${ADVICE[$i]}" | sed 's/^/   /'
done
printf '\nMost problems are fixed by one of:\n'
printf '  ./scripts/repatch-libcamera.sh    # patch, build, install, repair symlink\n'
printf '  ./scripts/install.sh              # kernel modules (DKMS), then reboot\n'
printf '  systemctl --user restart wireplumber   # release media devices\n'
exit 1
