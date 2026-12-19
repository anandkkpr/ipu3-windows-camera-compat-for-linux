# ipu3-windows-camera-compat-for-linux

Out-of-tree Linux kernel modules (compat pack) that make the built-in
cameras of Intel-IPU3 **Windows-designed tablets** work under
libcamera/PipeWire. Currently supported device: **Lenovo Miix 700-12ISK
(80QL)** — both cameras working (rear with autofocus) and kept working
across kernel updates via DKMS. The AD5823 autofocus driver included here
is generic and useful for any IPU3 device with an AD5823 voice coil.

A companion libcamera patch and per-camera tuning files (also in this
repo) stop the rear camera's focus clicking and fix its yellowish white
balance; see [docs/af-awb-tuning.md](docs/af-awb-tuning.md).

## Author

Authored by **Vibe**, an AI coding agent by [Mistral AI](https://chat.mistral.ai).
Human-in-the-loop: **Anand K. P.** (hardware bring-up, rail measurements, and
on-device testing).

| Camera | Sensor | Focus | ACPI / libcamera | Status |
|---|---|---|---|---|
| Rear (main) | OmniVision OV5693 + AD5823 VCM | autofocus | INT33BE, "Internal back camera", CSI-2 rx 1 | working (qcam, Kamoso, PipeWire) |
| Front (selfie) | OmniVision OV5670 | fixed | INT3479, "Internal front camera", CSI-2 rx 2 | working (qcam, Kamoso, PipeWire) |

Both cameras are served by Intel IPU3 + the INT3472/TPS68470 PMIC, with all
sensor power wiring measured on the physical hardware (see
[docs/board-data-notes.md](docs/board-data-notes.md)).

## Why the cameras didn't work

Two pieces were missing from Linux for this device, and each one silently
blocked the cameras with no error message anywhere:

1. **Camera power wiring.** On Windows-designed tablets the chip that
   powers the camera modules needs per-model wiring data that the kernel
   doesn't ship for this machine. Without it the cameras never get power
   and stay invisible.
2. **An autofocus driver.** The rear camera has a small autofocus motor
   with no driver in the kernel. Linux won't finish assembling the
   camera pipeline while any part is missing, so *both* cameras stay
   hidden even though the sensors themselves work fine.

This repo provides both missing pieces: measured power-wiring data for
the camera power chip, and a minimal driver for the autofocus motor.
Technical deep-dives: [docs/board-data-notes.md](docs/board-data-notes.md),
[docs/root-cause-ad5823.md](docs/root-cause-ad5823.md).

## Quick start

Requirements: Fedora (or similar), matching `kernel-devel`, **Secure Boot
off** (or self-sign the modules), `dkms`.

```bash
sudo dnf install -y libcamera-tools pipewire-plugin-libcamera v4l-utils
./scripts/install.sh          # DKMS: build + install both modules
cam --list                    # should list both cameras
```

`install.sh` registers a DKMS package
(`ipu3-windows-camera-compat-for-linux/1.0`): every future kernel update rebuilds
both modules automatically, offline (the patched sources are stored
under `/usr/src/ipu3-windows-camera-compat-for-linux-1.0`).

Then just reboot and use any libcamera/PipeWire-aware app (qcam, Kamoso,
GNOME Cheese via the portal, browsers...). If an app was started before
the cameras existed, restart it (or `systemctl --user restart pipewire
wireplumber`) so PipeWire's libcamera monitor re-scans.

## What the rear camera's "quirks" mean

- **Focus hunting / clicking** and **yellowish white balance**: not
  hardware faults — the stock IPU3 IPA in libcamera has no per-camera
  tuning, so the focus algorithm re-scans constantly and white balance
  runs untuned. Both are fixable: the patch and tuning files in
  [`libcamera/`](libcamera/) stop the clicking and let you correct the
  colour cast by editing a YAML file. See
  [docs/af-awb-tuning.md](docs/af-awb-tuning.md).
- **`ipu3-imgu` entries in some apps' camera lists**: harmless raw V4L2
  nodes; ignore them.

## Upstreaming

- `scripts/generate-upstream-patch.sh` produces a git-format patch of the
  board-data change against pristine upstream sources (fill in your
  `From:`/`Signed-off-by`, run checkpatch, then send to linux-media).
- `src/ad5823.c` can be submitted as-is (with commit message and SoB) to
  linux-media; it follows the dw9714 driver structure and the AD5823
  datasheet register protocol.
- The libcamera Af/Awb tunables patch (`libcamera/patch-ipu3-af-awb.py`)
  is written for libcamera v0.7.2 and could be offered upstream once
  verified on hardware.

## Repository layout

```
src/ad5823.c                  AD5823 VCM driver (new file, GPL-2.0)
src/Makefile                  kbuild file for both modules
src/dkms.conf                 DKMS package config

patch/patch-board-data.py     anchor-based Miix 700 board-data patcher
scripts/install.sh            DKMS installer (recommended)
scripts/generate-upstream-patch.sh   board-data patch for linux-media

libcamera/patch-ipu3-af-awb.py        libcamera v0.7.2 IPA patcher
                                      (Af focus hold, Awb gain biases)
libcamera/tuning/ov5693.yaml          rear camera tuning (focus hold +
                                      WB bias knobs)
libcamera/tuning/ov5670.yaml          front camera tuning (silences the
                                      fallback warning)
scripts/repatch-libcamera.sh          patches, builds and installs the
                                      libcamera side (first install and
                                      after any libcamera update)
systemd/ipu3-camera-apply.service      boot-time re-apply of the patched
systemd/ipu3-camera-apply.timer        stack (+ hourly safety net)
systemd/ipu3-camera-reprobe.service    boot-time retry of the front-camera
                                      sensor probe (installed by install.sh)
scripts/ipu3-camera-apply.sh          the system-wide guard itself
scripts/reprobe-camera-sensor.sh      the retry itself (unbind/rebind ov5670)
scripts/check-cameras-post-libcamera-patch.sh
                                      read-only diagnostic: kernel modules,
                                      sensor probes, installed library and
                                      IPA module, tuning, camera count,
                                      isolated workers, coredumps — with
                                      next steps for anything wrong; when no
                                      camera appears it names the cause
                                      (failed sensor probe, busy device,
                                      stale library or missing board data)

docs/board-data-notes.md      measured PMIC/rail/GPIO wiring
docs/root-cause-ad5823.md     the "no cameras" v4l2-async investigation
docs/af-awb-tuning.md         the focus-clicking / yellow-cast fix
```

## After a libcamera update

A `libcamera` package update replaces the patched library, the IPU3 IPA
module and the camera tuning files, so the focus fix silently disappears
and the cameras go back to their old behaviour (or hide entirely). After
every libcamera update, re-apply this repository's patch:

```bash
./scripts/repatch-libcamera.sh
```

The tuning files live in
`/usr/share/libcamera/ipa/ipu3/{ov5693,ov5670}.yaml` (the repository copies
are in `libcamera/tuning/`); this script installs them and keeps the previous
file as `<name>.yaml.orig`. `scripts/install.sh` only handles the kernel
modules and never touches the libcamera files.

The script restores the configured libcamera source tree, re-applies the patch,
rebuilds, installs both files as root (keeping `.orig` backups), moves the
package's IPA signature aside so the unsigned module loads in-process,
installs the tuning files and verifies that both cameras come back with
**no** isolated IPA worker. `--build-only` stops after the build.

If the cameras misbehave after an update, run the read-only diagnostic —
it checks the kernel side, the installed library and IPA module, the tuning,
the camera count and the isolated-worker count, and prints the exact fix for
whatever fails:

```bash
./systemd/ipu3-camera-apply.service      boot-time re-apply of the patched
systemd/ipu3-camera-apply.timer        stack (+ hourly safety net)
systemd/ipu3-camera-reprobe.service    boot-time retry of the front-camera
                                      sensor probe (installed by install.sh)
scripts/ipu3-camera-apply.sh          the system-wide guard itself
scripts/reprobe-camera-sensor.sh      the retry itself (unbind/rebind ov5670)
scripts/check-cameras-post-libcamera-patch.sh          # add --verbose for detail
```

### Nothing to do after updates — the system heals itself

Once installed, the patched files live in a root-owned payload
(`/usr/local/lib/ipu3-camera-patch/`) together with a small guard
(`/usr/local/libexec/ipu3-camera-apply`). Two system units use it:

| Unit | When | What |
|---|---|---|
| `ipu3-camera-apply.service` | at boot, **before** the desktop starts | re-installs the patched library, IPA module and tuning if a package update replaced them; repoints the `libcamera.so.0.7` symlink; moves a reinstalled IPA signature aside; retries a failed front-sensor probe |
| `ipu3-camera-apply.timer` | every hour, and 5 min after boot | same check, so a libcamera update during a session is repaired within the hour |

Both run as root, hold no state in any user's home, and are only active while
the installed libcamera is the version the patch targets
(`0.7.2`). If the distribution moves to a newer libcamera the guard logs that
it is leaving the system files alone, and the patch has to be ported.

Manual use, as any admin:

```bash
/usr/local/libexec/ipu3-camera-apply --status   # report only, changes nothing
sudo /usr/local/libexec/ipu3-camera-apply       # ensure now
sudo systemctl restart ipu3-camera-apply.service  # same, via systemd
sudo systemctl start ipu3-camera-reprobe.service  # retry the front sensor
```

Note: the apply unit is `Type=oneshot` with `RemainAfterExit=yes`, so it stays
in state "active (exited)" after its first run and `systemctl start` on it is a
silent no-op. Use `restart`, or call the helper directly.

### Tuning the front camera

Its brightness and colour live in `libcamera/tuning/ov5670.yaml`:
`Agc: relativeLuminanceTarget` (default 0.16, shipped 0.22) and
`Awb: redGainBias / greenGainBias / blueGainBias` (1.0 = stock; raise blue or
lower red to remove a yellow cast). Edit, publish without rebuilding, restart
the app:

```bash
sudo /usr/local/libexec/ipu3-camera-apply --publish-tuning ~/www/ipu3-windows-camera-compat-for-linux/libcamera/tuning
```

### If the cameras disappear after a reboot

Both cameras can vanish even though nothing was updated: the front sensor
sometimes loses the boot race against its power rails and fails to identify
itself (`ov5670_identify_module() error`, `-EIO`). The IPU3 camera graph
completes all-or-nothing, so that single failure hides **both** cameras.

`scripts/install.sh` installs `ipu3-camera-reprobe.service`, which retries
the front sensor once at boot, before the display manager starts — so the
desktop session comes up with a complete graph. To retry by hand:

```bash
sudo systemctl start ipu3-camera-reprobe.service
```

and to check the whole stack afterwards:

```bash
./systemd/ipu3-camera-apply.service      boot-time re-apply of the patched
systemd/ipu3-camera-apply.timer        stack (+ hourly safety net)
systemd/ipu3-camera-reprobe.service    boot-time retry of the front-camera
                                      sensor probe (installed by install.sh)
scripts/ipu3-camera-apply.sh          the system-wide guard itself
scripts/reprobe-camera-sensor.sh      the retry itself (unbind/rebind ov5670)
scripts/check-cameras-post-libcamera-patch.sh
```

It reports the failing sensor by name and points here when this is the cause.

The script expects a libcamera v0.7.2 source tree at `~/www/libcamera`
(override with `LIBCAMERA_SRC=/path/to/libcamera`). If the distribution
moves to a newer libcamera, clone that tag and check whether the patch
still applies — the patcher verifies the pristine sources and refuses to
guess.

## License

GPL-2.0-only for everything derived from kernel sources (ad5823.c is an
original driver following the same license conventions as the media tree;
the board-data patch modifies GPL-2.0 kernel files; scripts included for
convenience). The `libcamera/` patcher and tuning files modify
LGPL-2.1-or-later libcamera sources; the patched libcamera files keep
their license. See [LICENSE](LICENSE).