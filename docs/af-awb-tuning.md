# Stopping the rear camera's focus clicking, and its yellow cast

The cameras work after installing this repo's kernel modules, but two
quirks remain: the rear camera's lens motor clicks and hunts for focus all
the time, and colours look yellowish. Both live in *userspace*, in
libcamera's IPU3 image-processing algorithms, and both are fixable with
the files under `libcamera/` in this repo.

## Symptom

- Rear camera: a periodic soft *click-click* from the lens while
  previewing, with the picture sharpening and blurring again in a loop.
- Whites and light greys look yellow-ish, in every app.
- `cam --list` with `LIBCAMERA_LOG_LEVELS='*:INFO'` shows:

  ```
  Configuration file 'ov5693.yaml' not found
  Configuration file 'ov5670.yaml' not found
  ```

  meaning both cameras run the fallback tuning
  (`/usr/share/libcamera/ipa/ipu3/uncalibrated.yaml`).

## Why it happens

The IPU3 IPA module (the piece of libcamera that runs the imaging
algorithms) has almost no per-camera knowledge in this state:

- **Autofocus** (`src/ipa/ipu3/algorithms/af.cpp` in libcamera v0.7.2) is
  a hill-climb search with *every* parameter hardcoded: scan the lens
  0..1023 in steps of 30, refine ±5% in steps of 1, then lock. On every
  frame it re-measures the image contrast (variance), and if that changes
  by more than 50% from the locked value it throws the result away and
  runs the whole scan again. Normal scene motion crosses that threshold
  constantly, so the lens is driven back and forth: the clicking. There
  is no tuning-file option for any of this; it is not Miix-specific, any
  IPU3 camera with a focus motor behaves this way without real tuning
  data.
- **White balance** (`awb.cpp`) is a hardcoded grey-world estimator: the
  green gain is fixed at 1.0, there is no per-sensor colour data for the
  OV5693, and the colour-correction matrix is the identity. The result
  is a warm/yellow cast.

So the fix is not another kernel driver: it is to make these two
algorithms read their parameters from the camera tuning file, and then
ship a tuning file.

## How the fix works

libcamera's IPA framework has a hook for exactly this: every algorithm's
tuning file section is passed to its `init()` function. The stock IPU3
Af and Awb algorithms simply never implement it.

`libcamera/patch-ipu3-af-awb.py` patches the libcamera **v0.7.2**
sources to implement it:

- **Af** gains tunables (`focusHold`, `maxChange`, `ignoreFrames`,
  `coarseSearchStep`, `fineSearchStep`, `fineRange`, `startupSkipFrames`)
  and a one-shot mode: with `focusHold: true` the camera focuses once when
  the stream starts, then keeps the lens still.
- **Awb** gains `redGainBias` / `greenGainBias` / `blueGainBias`,
  multipliers applied to the grey-world gains, so a colour cast can be
  corrected by editing the YAML file alone.

The patcher ships the complete patched files for the five sources it
touches, and verifies every input against the SHA-256 of the pristine
v0.7.2 file before writing anything — a different libcamera release is
rejected instead of being patched blindly. Originals are kept as
`<file>.orig`; `--restore` undoes the patch.

`tuning/ov5693.yaml` (rear camera) enables `focusHold` and ships neutral
AWB biases for by-eye calibration. `tuning/ov5670.yaml` (front camera) is
a copy of `uncalibrated.yaml` and only exists to silence the fallback
warning; the front camera has no focus motor.

## The first-frame crash, and the v2 hardening

The first real streaming test after the module swap exposed a stock bug
that the swap itself makes reachable. Opening the camera through
PipeWire/WirePlumber crashed the IPA process:

```
FATAL awb.cpp assertion "stats->stats_3a_status.awb_en" failed in calculateWBGains()
FATAL pipeline_handler.cpp assertion "data->queuedRequests_.empty()" failed in stop()
```

The second line is only the cascade: when the IPA dies mid-stream,
stopping the camera trips an assert in libcamera core and takes
WirePlumber down with it.

The root cause is the module swap: a module without the distribution's
signature runs *isolated*, in a separate process reached over IPC. That
adds latency between the IPA filling its first parameter buffer and the
ImgU hardware applying it, so the very first statistics frame can come
back before any AWB parameters were applied, with the "AWB enabled" flag
still clear. The stock code treats that as an impossible situation and
calls `ASSERT()`, which aborts the whole process.

Upstream still has this assert unchanged in master, so the patcher (v2)
replaces it with a graceful skip: a stats frame without AWB data is
logged at warning level and skipped, and the previous gains (1.0 at
stream start) are kept for that frame. The AGC and Af algorithms have no
such asserts, so nothing else needs hardening.

## The focus mislock after stream renegotiation (v3)

The one-shot focus mode then exposed a second stock bug. PipeWire
applications (Kamoso) renegotiate the camera stream right after opening
it, and a reconfiguration can power-cycle the lens motor back to
position 0 (the macro end) while the algorithm's scan state survives the
reconfiguration untouched. The resumed scan desyncs from the physical
lens — the symptom was the camera focusing correctly at first, then
refocusing to a permanently blurry macro lock after one click.

`Af::configure()` in stock v0.7.2 resets `stable` but none of the scan
state (`focus_`, `previousVariance_`, `coarseCompleted_`,
`fineCompleted_`), which is exactly the desync. The patcher (v3) makes
`configure()` reset the whole scan state, and adds a tunable
`startupSkipFrames` (default 10; `ov5693.yaml` sets 15): `process()`
ignores the first frames after a (re)configuration so the rescan only
runs once the exposure has converged, instead of hill-climbing on
garbage statistics from dark transitional frames.

After living with both settings, the rear camera now runs in rescan
mode: `focusHold: false` with `maxChange: 0.85`, so a mislocked scan
self-corrects on the next large scene change instead of staying stuck;
rescans stay rare compared to stock's constant hunting at 0.5.

## The isolated-IPA reentrancy crash (v4)

Both Kamoso and GNOME Snapshot still crashed WirePlumber on the rear
camera, taking the camera session down with it. The coredump stack
pointed into stock libcamera itself: during a synchronous IPA IPC call
(`PipelineHandler::stop` -> `freeBuffers` -> `unmapBuffers` ->
`IPCPipeUnixSocket::call`), the sender spins a nested event loop while
waiting for the reply; that loop dispatches unrelated events,
including a stale asynchronous `paramsComputed` message from the IPA.
The proxy handler runs against pipeline state that is mid-teardown and
dies in `V4L2BufferCache::Entry` (use-after-free). Upstream's own
`IPCPipe` documentation still carries a TODO admitting this reentrancy
hazard; a signed distribution module runs in-process and never takes
the IPC path, which is why this only bites unsigned (isolated) modules.

The first fix attempt (v4, never shipped) dropped asynchronous IPA
messages that arrived while a synchronous IPC call was in flight
(detected via the in-flight call map in `ipc_pipe_unixsocket.cpp`).
That removed the SIGSEGV but broke the session drain: the dropped
messages were load-bearing for completing in-flight requests, so
`PipelineHandler::stop()` ended with pending requests still queued
and hit its fatal `ASSERT(queuedRequests_.empty())`. Dropping,
deferring or replaying the messages cannot work, because they must
be processed *before* the teardown frees the buffers they reference.

The shipped fix (v5) removes the entire crash class at its root.
`IPAManager::isSignatureValid()` (`src/libcamera/ipa_manager.cpp`)
returns false for every unsigned module - and in builds without an
embedded public key (any hand-built tree), its `#else` branch
returns false unconditionally, so every module isolates. The patch
adds an early `if (ipa->signature().empty()) return true;` so
unsigned modules built from the local tree load in-process via the
proxy template's `T::Threaded` branch, exactly like a
distribution-signed module. With no IPC there is no nested event
loop, no stale async messages, and no proxy worker; modules whose
signature fails verification are still isolated, and the
`ipa.force_isolation` configuration still wins. (A first attempt
placed the same check in the proxy template in `ipa_manager.h`, but
`IPAModule` is only forward-declared there, which broke the build
with an incomplete-type error - hence the `.cpp` location.) The
trade-off is that the IPA module runs inside the session manager's
process, which upstream isolation exists to prevent - acceptable
here because the module is our own build. Building the patch now
yields a patched `libcamera.so` as well as the patched IPA module;
the README documents testing via `LD_LIBRARY_PATH` (including the
`libcamera/base` directory, so the test does not mix the hand-built
`libcamera.so` with the distro's `libcamera-base.so`) before
swapping either file.

## The focus lock at the macro end (v6)

With the v3 patch in place the rear camera could still lock visibly
blurry and then hold that lock forever (`focusHold: true`), or, with
`focusHold: false`, keep re-scanning until it happened to land on a good
position. Frame-by-frame logging of the coarse scan showed why:

```
frame 15-25  focus   0  variance   4 900   (both on a sharp image)
frame 26     focus  30  variance   5 143
frame 27     focus  60  variance   2 917   -> "variance dropped, peak was 30"
frame 28     focus  29  variance 769 016
frame 30+    focus  29  stable=1, held forever
```

Three separate defects, all in the stock algorithm:

1. **It can never stay at the position it starts from.** The scan begins
   at lens position 0, and `afScan()` always steps upward at least once
   before it can declare a peak, so a scene that is sharpest at 0 is
   guaranteed to be left behind.
2. **The peak test is relative.** `afScan()` accepts a drop of up to
   `-(maxVariance * 0.1)` as "still climbing". With a small
   `maxVariance`, that 10% is noise, so one bad frame decides the whole
   scan. Measured on this lens, a 5%-worse position was accepted, and
   two steps later the scan "found" its peak.
3. **It scans before the exposure has converged.** The scan started
   ~0.5 s into the stream (`startupSkipFrames: 15`) while the AGC was
   still ramping; the statistics of those frames were near-black
   (variance ~4 900 instead of ~14 000).

The v6 patch replaces the hill-climb with a search that is insensitive to
all three:

- the coarse pass **sweeps the whole 0..1023 range** and keeps the
  position with the largest contrast, so the start position competes
  normally;
- the fine pass sweeps a window of +/-`fineRange` around that maximum and
  again keeps the largest;
- a new tunable **`settleFrames`** (default 2; shipped as 3) frames are
  skipped after every lens move, so each sample is taken with the lens at
  rest;
- `startupSkipFrames` is raised to 60 (2 s) so the AGC has converged
  before the first sample;
- the contrast metric is now the **coefficient of variation**
  (variance / mean brightness squared), so exposure changes cannot
  masquerade as focus changes.

Which lens range is swept matters as much as how: on this module the
whole travel is covered by the first ~80 DAC codes and then repeats
(measured: settled frames at 0/80/160, 10/90 and 40/120 are identical,
while 0 and 40 differ), so the sweep is bounded by the tunable
`maxCoarsePosition` (80) and samples every 20 codes there, i.e. five
positions in one short burst of lens movement rather than 21 separate
steps. A 0..1023 sweep only
ever visited aliased positions, which is why the lock used to land on a
different focus distance from run to run.

While holding, the AF grid is compared with a reference recorded once the
lens has settled; the difference is normalised by the mean, so it is
scale invariant, and the trigger adapts to the measured noise floor.
`refocusFrames` consecutive frames must exceed it, `refocusCooldownFrames`
must have elapsed since the last sweep, and `maxRescans` (2) caps how
often a stream may re-sweep at all — without those limits a normal pan
re-triggered a full sweep several times in a row.

`fineSweepSamples` can cap the fine pass to a fixed number of lens moves:
0 walks the whole window (sharpest), 2 samples only the two positions
straddling the coarse peak — about 3 fewer moves, at some sharpness cost.
The shipped tuning file currently uses 2 as an experiment.

Result on hardware: full sweep, then lock at a visually sharp position;
~7.5 s to first lock (2 s AGC settle + ~4 s coarse + ~1.5 s fine), after
which the lens stays still. A per-frame debug log (`IPU3Af:DEBUG`) prints
`frame N focus P variance V stable S coarse C fine F`.

While validating this, two apparent "periodic" anomalies turned out to be
measurement artefacts rather than hardware faults, and are worth
remembering:

- with too few settle frames, samples alias against the frame cadence, so
  the same lens position reports wildly different contrast values;
- the lens has **stiction**: a small DAC change does not move it at all,
  then it jumps to the next stable position. Consecutive 10-code
  positions therefore alternate between in and out of focus. This is why
  a fine step of 1 is meaningless here and 5 is used instead (fewer,
  larger moves also mean less wear on the coil).

The AD5823 itself was exonerated by reading its registers while the
camera streams (`i2cget -y -f 2 0x0c r`): MODE (0x02) = 0x00 (direct DAC
mode), VCM_MOVE_TIME (0x03) = 0x80, and the DAC registers (0x04/0x05)
track the AF position normally. One real (if benign) driver wart: the
chip is only powered while streaming, so the focus write issued around a
(re)configuration NAKs with `-121` and is lost; the driver has no retry,
but the next write lands.

## Build and install (Fedora)

```
sudo dnf builddep -y libcamera
git clone --depth 1 --branch v0.7.2 https://github.com/libcamera-org/libcamera
python3 libcamera/patch-ipu3-af-awb.py libcamera
meson setup libcamera/build
ninja -C libcamera/build src/ipa/ipu3/ipa_ipu3.so
```

Configure the build for the system layout first — with the default
`/usr/local` prefix the installed library searches
`/usr/local/lib64/libcamera/ipa`, finds no IPA module and every camera
disappears:

```
meson configure libcamera/build -Dprefix=/usr -Dlibdir=lib64
ninja -C libcamera/build src/libcamera/libcamera.so.0.7.2 \
      src/ipa/ipu3/ipa_ipu3.so
```

The tuning files are read from `/usr/share/libcamera/ipa/ipu3/`; the
repository copies live in `libcamera/tuning/` and
`scripts/repatch-libcamera.sh` installs them (the kernel-side
`scripts/install.sh` does not touch them). Doing it by hand:

```
find /usr/lib64 -name 'ipa_ipu3.so'                     # locate it once
sudo cp /usr/lib64/libcamera/ipa/ipa_ipu3.so{,.orig}   # adjust path
sudo install -o root -g root -m 0755 \
     libcamera/build/src/ipa/ipu3/ipa_ipu3.so \
     /usr/lib64/libcamera/ipa/ipa_ipu3.so
# Our module is unsigned: move the distribution signature aside, or
# libcamera isolates the module and the IPC crash class returns.
sudo mv /usr/lib64/libcamera/ipa/ipa_ipu3.so.sign \
        /usr/lib64/libcamera/ipa/ipa_ipu3.so.sign.dist-off
sudo cp libcamera/tuning/ov5693.yaml libcamera/tuning/ov5670.yaml \
     /usr/share/libcamera/ipa/ipu3/
```

Verify with `LIBCAMERA_LOG_LEVELS='*:INFO' cam --list`: the "not found"
warnings should be gone, replaced by lines like `AF tuning: focusHold 1`
and `AWB tuning: redGainBias 1 greenGainBias 1 blueGainBias 1`.

Notes on the swap: the IPU3 IPA module is open source (LGPL), so
libcamera does not reject a rebuilt copy of it. An unsigned module simply
runs in a separate process with the same interface (and see the section
above for why the patch also hardens the first-frame race that this
causes). Revert any time by copying the `.orig` file back.

## Tuning the front camera (brightness and colour)

The front camera has no focus motor, so its tuning file is only about
exposure and white balance — both readable from
`libcamera/tuning/ov5670.yaml` (installed as
`/usr/share/libcamera/ipa/ipu3/ov5670.yaml`):

- **Brightness** — `Agc: relativeLuminanceTarget` is the luminance the AGC aims
  for; the libcamera default is `0.16`. Raise it (steps of ~0.01; the shipped
  file uses `0.22`) to brighten, lower it to protect highlights. If a high
  value no longer helps, exposure/gain are already at their limits for the
  available light — a hardware limit, not a tuning one.
- **Colour cast** — `Awb: redGainBias / greenGainBias / blueGainBias` multiply
  the grey-world gains (`1.0` = stock). A yellow/green cast means too much
  red+green for the blue present: raise `blueGainBias` or lower
  `redGainBias`, in steps of ~0.05.

Iterate without rebuilding — edit the repository YAML, then publish it (this
copies it into the system payload as well, so the hourly guard will not revert
your change):

```
sudo /usr/local/libexec/ipu3-camera-apply --publish-tuning \
     ~/www/ipu3-windows-camera-compat-for-linux/libcamera/tuning
```

Restart the camera application to pick the values up.

## Calibrating white balance

Open the rear camera in `qcam` and look at something white:

1. If it looks yellow, raise `blueGainBias` in
   `ov5693.yaml` a little (try 1.1, then 1.2, steps of ~0.1), and/or
   lower `redGainBias` below 1.0.
2. If it looks blue, do the opposite.
3. Restart the camera app after each change; no rebuild is needed.

Aim for neutral whites under indoor lighting; under mixed lighting some
cast is normal for any camera.

## Trade-offs and maintenance

- With `focusHold: true` the camera focuses once per stream start. If you
  point it at a very different distance later, it will not refocus until
  the stream restarts (close/reopen the app). Setting `focusHold: false`
  in the YAML restores the stock continuous behaviour, again without a
  rebuild.
- A `libcamera` package update overwrites the library, the IPA module and
  the tuning files, reverting everything here. Run
  `./scripts/repatch-libcamera.sh` afterwards: it restores and re-patches
  the source tree, rebuilds with the right prefix, installs both files
  with `.orig` backups, moves the distribution IPA signature aside (an
  unsigned module with a signature file next to it is isolated, which
  brings the renegotiation crash back), installs the tuning files and
  verifies both cameras with no isolated worker.
- `scripts/repatch-libcamera.sh` locates the repository itself (it resolves
  symlinks and falls back to the usual checkout paths, overridable with
  `IPU3_CAMERA_REPO`), so it can be linked into `~/.local/bin` and run from
  anywhere.
- Script outputs belong in the repository's `build/` directory, which is
  git-ignored: `scripts/generate-upstream-patch.sh` writes the upstream
  patch there. The libcamera compile itself happens in
  `$LIBCAMERA_SRC/build`, next to the sources it belongs to.
- `scripts/check-cameras-post-libcamera-patch.sh` is a read-only diagnostic
  for exactly this situation: it reports the loaded library and its IPA
  path, the module's signature state, the tuning values, the camera count,
  isolated workers and coredumps, and prints the fix for whatever fails.
  When no camera is enumerated it works out the cause itself: a sensor that
  failed to probe this boot (which hides *both* cameras, because the IPU3
  graph is all-or-nothing), a device held open by another process, a kernel
  that never reported the camera graph, or a libcamera-side problem.
- The script repairs the `libcamera.so.0.7` soname symlink if an update left
  it pointing at a stale file (that shows up as "no cameras" while the
  library itself looks fine), and it only creates `.orig` backups once, so a
  distribution file kept for rollback is never overwritten by our own build.
- The script targets a v0.7.2 source tree. If the distribution moves to a
  newer libcamera, clone that tag, set `LIBCAMERA_VERSION`, and expect
  the patcher to refuse if the sources no longer match — it verifies
  SHA-256 of the pristine files rather than guessing.
- The AF/AWB parts of the IPU3 IPA are identical in libcamera master at
  the time of writing, so the same approach ports forward; upstreaming
  the tunables would make all of this unnecessary.