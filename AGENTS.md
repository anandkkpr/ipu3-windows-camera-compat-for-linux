# AGENTS.md — IPU3 camera AF/AWB fix project

Guidance for coding agents working on this repository. Read this fully
before making changes.

## Agent harness and working directory

- Agent sessions run in **pi.dev**, the pi agent harness, from within this
  project's directory: `~/www/ipu3-windows-camera-compat-for-linux`
  (`~/www/ipu*`).
- The libcamera v0.7.2 source tree with its meson `build/` directory is a
  **build dependency**, not part of this repository: `scripts/repatch-libcamera.sh`
  expects it at `~/www/libcamera` (override with `LIBCAMERA_SRC`). If it is
  missing the script prints the clone command; the already installed system
  files keep working until the next libcamera update.
- The old `~/www/af-awb-fix-v2` scratch directory was deleted at v1.4.0;
  everything it held lives in this repository.
- Relative paths refer to the current repository. Use explicit paths for
  the libcamera source tree and AF/AWB working directory.

- Relative paths refer to the current repository. Use explicit paths for
  the libcamera source tree and AF/AWB working directory.

## Rules for this project (owner requirements)

1. **One step at a time.** Give the owner exactly **ONE** command block,
   then stop. Wait until the owner pastes back the output/feedback of
   that single command before proposing anything else. Never give a
   multi-command script, never queue the next step in advance.
2. **Fish shell only.** The owner uses **fish**: every command shown
   must be valid fish syntax (`set` not `VAR=`, `(cmd)` not `$(cmd)`,
   `$status` not `$?`, no bash heredocs/arrays). Never emit bash.
3. **Root commands go to the owner; the agent runs the rest.** Every
   command that needs root (`sudo`, anything writing to `/etc`, `/usr`,
   package installs) is handed to the owner as a single copy-paste block
   for their privileged terminal. Unprivileged commands (read-only
   inspection, builds, captures, log reads) are executed by the agent
   itself. Owner-only interactive checks that need eyes or a display
   (e.g. watching qcam click) are also handed over, because only the
   owner can observe the result.
   In all cases the agent prints the exact command first and waits for
   the owner's `f`/`n` before executing or continuing.
4. **Keep the documentation true.** `AGENTS.md`, `docs/af-awb-tuning.md`
   and `README.md` must describe what is actually installed and shipped.
   (`WIP.md`, the temporary session checklist, was retired at v1.1.)
5. **Verify before claiming success.** A step is only ticked when its
   command output actually shows the expected result.
6. **Owner shorthand.** The owner replies with short codes:
   - `n` = **next** — continue, emit the next single command block.
   - `f` = **finished / done** — that step worked, proceed to the next.
   Anything else is real feedback (error output, questions, decisions)
   and must be read before continuing.
7. **Clipboard capture.** Any command whose output the agent needs must
   end with `| clip` (the owner's fish alias for `xsel -ib`). The agent
   then gets the output pasted from the clipboard. Commands whose output
   the owner only needs to see (and that need the exit status) are left
   unpiped.

## What this project is

A set of patches and tuning files for libcamera (v0.7.2, IPU3 pipeline)
that fix the rear camera (OV5693 sensor) and front camera (OV5670) on an
IPU3-based 2-in-1 laptop running Fedora:

1. **AF (autofocus) hardening and tunability** — the stock IPU3 AF
   algorithm loses focus after stream renegotiation; configure() now
   fully resets the scan state and process() skips frames after a
   (re)configuration; scan steps, thresholds and counters became
   tuning-file parameters.
2. **AWB hardening** — the first-frame `awb_en` ASSERT (which aborts the
   IPA) is hardened; gains can be biased per channel from the tuning
   file.
3. **Crash fix (v5)** — an unsigned (locally built) IPA module is
   loaded *isolated* by stock libcamera, and the isolated-IPA IPC path
   has a reentrancy defect: a synchronous IPA IPC call spins a nested
   event loop that dispatches stale asynchronous IPA messages into
   proxy handlers running against mid-teardown pipeline state, which
   crashes the session manager (SIGSEGV in `V4L2BufferCache`) whenever a
   PipeWire client renegotiates the stream (Kamoso and GNOME Snapshot
   both trigger it). Patching the IPC layer does not work (dropping the
   stale messages starves the request drain and turns the crash into a
   fatal abort in `PipelineHandler::stop()`). Instead,
   `IPAManager::isSignatureValid()` (in `src/libcamera/ipa_manager.cpp`)
   now accepts modules with no signature at all, so unsigned modules
   built from the local tree load **in-process** (`T::Threaded`) exactly
   like a distribution-signed module. With no IPC there is no nested
   event loop and the whole crash class is unreachable. Modules whose
   signature fails verification are still isolated, and the
   `ipa.force_isolation` configuration still wins.

## Repository layout

- `libcamera/patch-ipu3-af-awb.py` — the patcher. Idempotence: refuses to
  run twice; `--restore` puts `.orig` backups back. It ships the complete
  patched files for **five** sources (`af.h`, `af.cpp`, `awb.h`, `awb.cpp`,
  `src/libcamera/ipa_manager.cpp`) and verifies each input against the
  SHA-256 of the pristine v0.7.2 file before writing anything, so it
  refuses any other libcamera release instead of patching it blindly.
- `libcamera/ov5693.yaml`, `libcamera/ov5670.yaml` — tuning files for
  rear and front cameras.
- `docs/af-awb-tuning.md` — the deep technical write-up (root-cause
  analysis, tuning methodology, failed-experiment history). The README
  is the layperson-friendly summary; keep it that way.
- `scripts/repatch-libcamera.sh` — patches, builds and installs the
  libcamera side (first install and after any libcamera update): patch,
  reconfigure, build, install library + IPA module + tuning YAMLs, verify.
  It is the only installer for the tuning files; `scripts/install.sh` is
  kernel-modules only. It resolves symlinks and locates the repository
  itself, so it can be run from anywhere (e.g. linked into `~/.local/bin`);
  `IPU3_CAMERA_REPO` overrides the lookup.
- `scripts/check-cameras-post-libcamera-patch.sh` — read-only diagnostic
  after install/update: kernel modules and sensor probes, loaded library
  and its IPA path, module signature state, tuning values, camera count,
  isolated workers, coredumps; prints targeted next steps. Needs no root.
- `scripts/ipu3-camera-apply.sh` — system-wide guard: the patched artifacts
  live in `/usr/local/lib/ipu3-camera-patch/` (payload + MANIFEST) and this
  script re-applies them when they differ. Installed by
  `repatch-libcamera.sh`, run by `ipu3-camera-apply.service` (boot, before
  the display manager) and `ipu3-camera-apply.timer` (hourly). It is
  version-guarded: if the installed libcamera is not the targeted release it
  leaves the system files alone and says so. The unit is `Type=oneshot` with
  `RemainAfterExit=yes`, so re-running it needs `systemctl restart` (a plain
  `start` is a no-op once it has run) or invoking the helper directly.
- `systemd/ipu3-camera-reprobe.service` + `scripts/reprobe-camera-sensor.sh`
  — boot-time recovery for the intermittent `ov5670` probe failure (-EIO):
  the IPU3 graph is all-or-nothing, so one failed sensor hides **both**
  cameras. Unbinding/rebinding the sensor recovers it; the unit runs before
  the display manager so the session starts with a complete graph.
- `build/` — git-ignored scratch for anything a script in this repository
  produces (`scripts/generate-upstream-patch.sh` writes its patch there).
  The libcamera compile happens in `$LIBCAMERA_SRC/build`, beside its
  sources.
- The patcher applies to the **separate libcamera source tree** at
  `~/www/libcamera` (git, tag v0.7.2) with a meson `build/` directory
  inside it. This repo only carries the patcher, tuning files and docs.

## Current state — v1.1 (feature complete, December 2026)

Shipped and verified on hardware. `docs/af-awb-tuning.md` has the full
story; the short version:

- AF: the stock hill-climb is replaced by a short sweep of the *real*
  lens range (`maxCoarsePosition: 80` — this module maps the whole travel
  into the first 80 DAC codes and repeats beyond that), five coarse
  samples plus two fine samples, brightness-normalised contrast, settle
  frames between moves, lock kept across stream renegotiation, and at
  most `maxRescans: 2` motion-triggered re-sweeps per stream.
- Measured: 7 lens moves per pass, lock in ~2.5 s, sharpness 8.1-8.2 of
  ~8.3 best available from the same sweep.
- AWB: first-frame `awb_en` assert hardened, per-channel gain biases.
- Maintenance: `scripts/repatch-libcamera.sh` re-applies everything after a
  libcamera package update (see the permanent-install notes below).
- libcamera: unsigned modules built from this tree load in-process
  (`IPAManager::isSignatureValid()`), so the isolated-IPA reentrancy
  crash class (SIGSEGV in `V4L2BufferCache` on stream renegotiation) is
  unreachable.

Installed tuning (`libcamera/tuning/ov5693.yaml`):

```
focusHold: true    maxChange: 0.40        ignoreFrames: 10
coarseSearchStep: 20   maxCoarsePosition: 80
fineSearchStep: 1      fineRange: 0.05     fineSweepSamples: 2
startupSkipFrames: 45  settleFrames: 3
refocusFrames: 10      maxRescans: 2       refocusCooldownFrames: 30
sceneChangeThreshold: 0.10
```

### Facts learned the hard way (v0.7.2 specifics)

- The env override for IPA module paths is
  `LIBCAMERA_IPA_MODULE_PATH` (`ipa.module_paths`); the older
  `LIBCAMERA_IPA_PATH` is silently ignored by v0.7.2.
- The Af/Awb log category is `IPU3Af` / `IPU3Awb`, not `Af` / `Awb`.
- `cam --file=` expands only the **first** `#` in the pattern, and with
  no recognised extension it writes raw NV12 (1280x720 + chroma), not
  JPEG; the Y plane is the first 921 600 bytes.
- The AD5823 is only powered while the camera streams: every focus write
  issued before/around a (re)configuration NAKs with `-121`
  (`EREMOTEIO`) and is lost. The driver has no retry; later writes land.
- `v4l2-ctl -d /dev/v4l-subdev8 -c focus_absolute=N` only holds for one
  frame while libcamera streams, because the IPA re-applies its own
  position every frame.
- The lens has **stiction**: small DAC changes do not move it, then it
  jumps. That is why tiny `fineSearchStep` values are pointless and why
  `settleFrames` must give the lens time to come to rest.

## Remaining work

Nothing blocking; v1.1 is feature complete.

Open investigation (optional, not a defect): why the VCM only uses DAC
codes 0-79. Measured on settled frames, codes 0/80/160 and 10/90 and
40/120 produce identical images while 0 and 40 differ, i.e. the driver's
0..1023 range is a sawtooth. The tuning works around it
(`maxCoarsePosition`); explaining it would need register-level work on
`src/ad5823.c`: why does the lens only respond to the first 80 DAC codes?

## Build, test and install workflow

Shell is **fish** on the target machine (all commands below must be
quoted in fish syntax when handed to the owner).

- Apply patches: `python3 <repo>/libcamera/patch-ipu3-af-awb.py <tree>`
  — expect 5 `ok` lines, one per patched file, then
  `all 5 files patched`.
- Build: `ninja -C <tree>/build src/libcamera/libcamera.so.0.7.2
  src/ipa/ipu3/ipa_ipu3.so`
- Test WITHOUT touching the system (systemd user manager):
  set `LD_LIBRARY_PATH=<tree>/build/src/libcamera:<tree>/build/src/libcamera/base`
  (BOTH directories, or the hand-built libcamera.so mixes with the
  distro's libcamera-base.so) and
  `LIBCAMERA_IPA_MODULE_PATH=<tree>/build/src/ipa/ipu3` (v0.7.2 ignores the
  old `LIBCAMERA_IPA_PATH`), restart wireplumber.
  - Journal must show `Adding camera` for both real cameras.
  - `grep -ci "Starting worker"` in the journal must be **0** — a
    running proxy worker means the module still loads isolated.
  - Uninstalled builds also register `Virtual0-3` test-pattern
    cameras; harmless, pick the real camera in apps.
  - Verify crashes with `coredumpctl list`.
- Leave test mode: `systemctl --user unset-environment
  LD_LIBRARY_PATH LIBCAMERA_IPA_MODULE_PATH` + restart wireplumber.
- Permanent install (all `sudo`, all with backups):
  1. The build **must** be configured for the system layout, or the
     installed library looks in `/usr/local/lib64/libcamera/ipa` and
     finds no IPA — every camera then disappears:
     `meson configure build -Dprefix=/usr -Dlibdir=lib64` then rebuild.
  2. Back up `/usr/lib64/libcamera.so.0.7.2` → `.orig`, then
     `sudo install -o root -g root -m 0755 build/src/libcamera/libcamera.so.0.7.2 /usr/lib64/`.
  3. Back up `/usr/lib64/libcamera/ipa/ipa_ipu3.so` → `.v3.orig`, then
     `sudo install -o root -g root -m 0755 build/src/ipa/ipu3/ipa_ipu3.so /usr/lib64/libcamera/ipa/`.
  4. **Move the distro signature aside**:
     `sudo mv .../ipa_ipu3.so.sign .../ipa_ipu3.so.sign.dist-off`.
     Our module is unsigned; a stale signature next to it makes
     `isSignatureValid()` isolate it and the crash class returns.
  5. `sudo install -o root -g root -m 0644 -t /usr/share/libcamera/ipa/ipu3/`
     both tuning YAMLs (keep `<name>.yaml.orig` for the old one).
  6. Check `/usr/lib64/libcamera.so.0.7` points at `libcamera.so.0.7.2`
     (a package update can leave it pointing at an `.orig`, which makes
     libcamera load a stale library and report **no cameras**), and keep
     `.orig` backups pristine — never overwrite them with our own build.
  7. Leave test mode, restart wireplumber, verify: both cameras added,
     **0** `Starting worker`, correct `AF tuning:` line from
     `/usr/share/libcamera/ipa/ipu3/`, clean `coredumpctl`.
  The system proxy worker does NOT need replacing (in-process modules
  use no worker).

## Pitfalls (learned the hard way)

- The patcher's `--restore` only restores files in its **current**
  FILES list. When a patcher version changes its file list, restore
  files dropped from the list manually from their `.orig` copies.
- The `.orig` backups are untracked in the source tree; never
  `git clean` blindly (the meson `build/` dir is also untracked).
- When publishing a zip of this repo, verify the payload (grep inside
  the zip) before telling anyone to apply it — a version mismatch
  between docs and patcher has shipped before.
- WirePlumber restarts are safe with normal audio/video playback; only
  apps actively capturing from the camera must be closed first.
- After a failed build, check for stale patches from earlier attempts
  (e.g. a header patch left on disk) before debugging the compiler.

## Conventions and constraints

- **Privacy**: public artifacts must contain nothing trackable to the
  owner: no real name, hostnames, usernames, home paths, or
  kernel/DMI strings. Credit the owner only as **Anand K. P.**
  (human-in-the-loop); **Vibe (Mistral AI)** is credited as the author.
- The build uses `-Werror`; any warning breaks the build.
- Never swap system files without keeping `.orig` backups, and always
  run the test-mode cycle first.
- Never declare success without journal verification (cameras
  registered, no worker) and a clean `coredumpctl`.
