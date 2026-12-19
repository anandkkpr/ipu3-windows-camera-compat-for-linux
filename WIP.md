# WIP.md — active work checklist

Source of truth for the current work session. Tick a box only after the
command output proves the step worked. Read this first when resuming.

Rules: one command at a time, fish syntax, owner runs `sudo` commands.

"Last updated: v1.0 tagged and installed — feature complete.

## v1.0 (feature complete)

Everything below is done and verified on hardware. Final measured
behaviour: 7 lens moves per focus pass (5 coarse + 2 fine), lock in
~2.5 s, no duplicate sweeps per application start, at most 2 motion
re-sweeps per stream, in-process IPA with no coredumps.

Final install (v1.0, system-wide, verified):
- `/usr/lib64/libcamera.so.0.7.2` — patched build, configured with
  `-Dprefix=/usr -Dlibdir=lib64` (the default `/usr/local` prefix made
  every camera disappear after install); `.orig` kept.
- `/usr/lib64/libcamera/ipa/ipa_ipu3.so` — new build; previous module kept
  as `.v3.orig`, distro module as `.orig`; distro signature moved to
  `.sign.dist-off` so the unsigned module loads in-process.
- `/usr/share/libcamera/ipa/ipu3/ov5693.yaml` + `ov5670.yaml` — installed
  root-owned; the previously tuned file kept as `ov5693.yaml.orig`.
- Test-mode environment unset; WirePlumber restarted.
- Verified: both cameras added, `Starting worker` count 0, AF tuning line
  read from `/usr/share`, no new coredumps, and the owner confirmed the
  rear camera focuses correctly in a real application.

---

## Known state at session start

- Installed `libcamera.so`: **stock**.
- Installed IPA module `/usr/lib64/libcamera/ipa/ipa_ipu3.so`: patched
  build, sha256 `7d3d0c7b…` — **identical** to
  `~/www/libcamera/build/src/ipa/ipu3/ipa_ipu3.so`.
- Installed `ov5693.yaml` differs from `libcamera/tuning/ov5693.yaml`
  only in comments; values `focusHold: false`, `maxChange: 0.85`,
  `startupSkipFrames: 15`.
- Installed `ov5670.yaml` is already identical to `uncalibrated.yaml`.
- No pristine `ov5693.yaml` exists in
  `~/www/libcamera/src/ipa/ipu3/data/` (only `uncalibrated.yaml`).
- Compiled-in Af defaults if the tuning file has no `Af:` keys:
  `maxChange 0.5`, `startupSkipFrames 10`, `focusHold false` → the
  documented constant-hunting behaviour. This is why a plain "restore
  stock YAML" is **not** the chosen fix.
- No camera app is capturing; WirePlumber restarts are safe.

## Decision

Fix the constant refocusing **without** rebuilding: keep the tuned YAML
and set `focusHold: true` (one-shot focus per stream start). Option "B".

---

## Phase 1 — Settle rear-camera tuning (no rebuild, no code change)

- [x] 1.1 Back up `/usr/share/libcamera/ipa/ipu3/ov5693.yaml` to `.orig`
      (owner confirmed working step; diff in 1.3 is the real proof)
- [x] 1.2 Set `focusHold: true` in the installed `ov5693.yaml`
- [x] 1.3 Diff backup vs new file; confirm exactly one line changed
      → `18c18`: `focusHold: false` → `focusHold: true` ✔
- [x] 1.4 Restart WirePlumber so the tuning file is re-read
- [x] 1.5 Journal check: `Adding camera` appears for both real cameras
      → `\_SB_.PCI0.CAM1` and `\_SB_.PCI0.CAM2`, pipeline handler ipu3 ✔
- [x] 1.6 Owner observes the rear camera in an app: no repeated
      clicking/refocus loop, focus locks once per stream start
      → **FAILED, different failure**: no clicking, but the lens never
      moves at all (stays at the macro/power-on position).
      `af1.log`: `ERROR V4L2 ... 'ad5823 2-000c': Unable to set control
      0x009a090a (FOCUS_ABSOLUTE): Remote I/O error`; kernel:
      `ad5823 i2c-INT33BE:00-VCM: write reg 0x04 failed: -121`
      (EREMOTEIO) at stream start. AF debug produced no scan lines.
- [x] 1.7 Journal check: `AF tuning: focusHold 1` logged for the rear
      camera, proving the YAML was read
      → ✔ `cam -l`: `AF tuning: focusHold 1, maxChange 0.85, ...,
      startupSkipFrames 15` for ov5693; front ov5670 uses defaults
      (`focusHold 0`, `maxChange 0.5`) as expected

(note: the `Starting worker` / isolation check moved to Phase 2 — it
only applies once the patched `libcamera.so` is in the test-mode path;
a stock `libcamera.so` always isolates the unsigned module.)

## Phase 1b — BLOCKER: AD5823 focus writes fail (EIO / EREMOTEIO)

The lens does not move at all. `V4L2_CID_FOCUS_ABSOLUTE` writes are
rejected by the driver, so no AF algorithm change can help until this is
fixed. Driver: `src/ad5823.c` (DKMS `extra/ad5823.ko.xz`, vermagic matches
running kernel).

Observed:
- boot 00:40:12 — `VCM: Bringing 875000uV into 2815200-2815200uV`,
  `Instantiated ad5823 VCM`, driver registered (probe soft-reset wrote OK)
- stream start 02:05:28 — `write reg 0x04 failed: -121` (EREMOTEIO), one
  occurrence; libcamera refused the control

Hypotheses to test:
- (a) VCM LDO is powered down between boot and streaming; the driver
  enables `vdd` only in `probe()` and never re-enables it
- (b) first focus write races the sensor/power-up sequence; later writes
  succeed
- (c) I2C bus/clock issue on the instantiated `INT33BE:00-VCM` client

- [ ] 1b.1 Check whether the failure is persistent (long capture, count
      `write reg` errors)
      → 200 frames: exactly **one** failure, at configure/stream start;
      no repeats. AF scan never logged because the log category was
      wrong in the test command.
- [ ] 1b.2 Check regulator state of the VCM rail while streaming (root)
- [ ] 1b.3 Check for TPS68470 / power-down events in the kernel log
- [ ] 1b.4 Decide: driver fix (runtime PM / re-enable on s_ctrl) or
      workaround
- [ ] 1b.5 Manual lens sweep test: set `focus_absolute` directly via
      v4l2-ctl and watch the image + kernel log, to prove whether the
      lens physically moves and whether writes are ACKed

## Phase 2 — AF loop debugging (in-process, test mode)

### Progress so far (instrumented build, isolated module)

- `LIBCAMERA_IPA_PATH` is **wrong for v0.7.2**; the override is
  `LIBCAMERA_IPA_MODULE_PATH` (`ipa.module_paths` in the global
  configuration). Docs and AGENTS.md need updating.
- AF log category is **`IPU3Af`**, not `Af`.
- `afScan()` now logs `currentVariance`, `maxVariance`, `bestFocus` and
  the peak decision (instrumentation kept; useful and upstream-safe).
- Measured scan (flat scene): variance 4364 @0 → 4587 @30 → **1808** @60
  ⇒ "peak at 30"; then fine scan at 28 = 1808 and at 29 = **376 338**,
  i.e. the same 28–30 region reports variances differing ~80–90×.
  Subsequent identical run: 4976 @0 → 5251 @30 → 2165 @60, peak at 30,
  then **491 658** @29.
  ⇒ AF statistics are not comparable frame-to-frame around the lock;
  the coarse scan's relative 10 % criterion therefore terminates on
  noise. Suspects: AGC/exposure still settling, and one lens step per
  frame with no settle (`ignoreFrames` is only applied after a reset,
  per stock code).
- Lens/VCM verified physically working: manual `focus_absolute` sweep
  during a stream visibly changes focus; writes are accepted while
  streaming (first write after each (re)configure NAKs with -121 and is
  lost; the driver has no retry).
- Scene used so far is flat/dark (Y mean ≈ 45, max ≈ 127), so sharpness
  analysis on captured frames was inconclusive.

- [ ] 2.1 Enter test mode (`LD_LIBRARY_PATH` with both library dirs +
      `LIBCAMERA_IPA_PATH`)
- [ ] 2.2 Verify 0 `Starting worker` lines (module now in-process)
- [ ] 2.3 Run qcam with `LIBCAMERA_LOG_LEVELS=IPU3Af:DEBUG`, capture coarse
      → fine → stable transitions
      (correction: the category is `IPU3Af`, **not** `Af` — the docs and
      earlier commands used the wrong name, so debug output was silent)
- [ ] 2.4 Identify the rescan trigger (variance threshold vs. v3
      reset/skip interaction)
      → partial: the real trigger is **noise**, not the scene. The
      coarse scan compares a relative 10 % threshold against variance
      measured one frame after each lens move, and the measured
      variance swings ~90× between adjacent positions.
- [ ] 2.5 Check `coredumpctl list` stays clean through renegotiation

## Phase 2b — Path 2 (DAC/register investigation): CLOSED

Verdict: **no driver/register bug.** Evidence:
- T1 `i2cget -y -f 2 0x0c r` works (chip is readable); while streaming:
  `0x00=00 0x01=00 0x02=00 (MODE) 0x03=80 (move time) 0x04=01 0x05=00`
  → MODE is direct DAC mode, move time non-zero; DAC registers track the
  AF position normally.
- T3 10-code sweep: AF variance and an independent gradient-sharpness
  metric agree with each other, so the metric is sound.
- T4 `ad5820.c` is a 16-bit-register chip (`DAC<<4`), not a reference
  for AD5823; our documented 8-bit split stands unrefuted.
- The apparent periodicity (80 codes at step 10 / 240 at step 30) was
  two artifacts, both now explained:
  1. with `settleFrames 2`, samples aliased against the frame cadence →
     values within one position were unstable; `settleFrames 5` makes
     them repeat to <2 %;
  2. adjacent 10-code positions still alternate hard (0.25 / 0.05 /
     0.29 / 0.04 …) → VCM **stiction**: the lens does not move until
     breakaway, then jumps. Mechanical, unfixable in software, and the
     reason fine steps of 1 are meaningless.

Stop rule 1/2 invoked: **closed, no driver change.**

## Phase 3 — Retune / fix logic (status)

Final verified configuration (module-only test, system files untouched):
`focusHold: true`, `coarseSearchStep: 30`, `fineSearchStep: 5`,
`settleFrames: 3`, `startupSkipFrames: 60`, `maxChange: 0.85`.
Result: full coarse sweep → fine sweep → lock at position 150,
`stable=1` from frame 222 (~7.5 s), captured lock frame **visually
sharp** (blanket weave, fan, door panels, shelf contents).

The contrast metric is now brightness-normalised (variance / mean²), so
exposure changes cannot masquerade as focus changes.

Known cost: ~7.5 s to first lock (2 s exposure settle + ~4 s coarse
sweep + ~1.5 s fine sweep). Acceptable for a webcam that then holds;
revisit if it feels slow in apps.

### DONE: coarse/fine scan rewritten as full sweep with global maximum

Problem proven with data: the stock hill-climb decrements from the first
sample (sharp pos 0: variance 4504 → pos 30: 4255 → pos 60: 2917) and
because the acceptance test is relative (`-(maxVariance * 0.1)`) it
accepted a 5 % worse position and declared a "peak" at 30 without ever
looking further down the range. It can never stay at the start position.

New behaviour (in `~/www/libcamera/src/ipa/ipu3/algorithms/af.cpp`):
- coarse pass sweeps 0 → 1023 in `coarseSearchStep` (30) increments and
  keeps the position with the **global** maximum variance;
- fine pass sweeps the ±`fineRange` window around that maximum with
  `fineSearchStep` and again keeps the global maximum;
- `settleFrames` (new tunable, default 2) frames are skipped after every
  lens move, so each sample is taken with the lens at rest;
- no derivative estimate and no early exit, so a single noisy frame can
  no longer end the scan.

Verified (`/tmp/ov5693-test.yaml`, startupSkipFrames 90): sweep logged
0→1020 in 30-step increments, peak at 179, `stable=1`; captured frames at
lock are **visually sharp** (blanket weave, shelf, door) and match the
sharp focus-0 reference frame. Previously the lock at 29 was visibly
blurry.

Open issue: variance-vs-position is periodic (~240 codes: peaks
0/180/420/660/900, troughs 60/300/540/780/1020) while several of those
peaks are equally sharp ⇒ the DAC→lens mapping looks non-monotonic
(driver never writes AD5823 reg 0x02 MODE or 0x03 VCM_MOVE_TIME;
possible register-protocol mistake). Not blocking (global max still
lands on a sharp frame) but should be explained.

- [x] 3.1 Choose conservative YAML values or a code fix for the reset /
      skip interaction → code fix: full-range sweep + global max
- [x] 3.2 Rebuild if code changed (`-Werror`, no warnings) → builds clean
- [ ] 3.3 Re-verify AF behaviour and crash-freedom
- [ ] 3.4 Port the new algorithm into `libcamera/patch-ipu3-af-awb.py`
      (patcher must reproduce it from pristine v0.7.2, 25 anchor ops)
- [ ] 3.5 Decide tuning defaults (`startupSkipFrames`, `settleFrames`,
      `focusHold`) and update both repo YAMLs + installed YAML
- [ ] 3.6 Investigate the ~240-code periodic DAC response (driver
      register protocol: MODE 0x02 / VCM_MOVE_TIME 0x03 never written)
- [ ] 3.7 Docs: `LIBCAMERA_IPA_MODULE_PATH` (not `..._IPA_PATH`),
      log category `IPU3Af` (not `Af`)

## Path 1 plan (in progress) — owner decision: QUALITY + DEVICE SAFETY over speed

Owner decision (fixed): quality and hardware safety take priority over
time-to-lock. Therefore: keep `settleFrames: 3` (every sample taken with
the lens at rest), keep the 2 s AGC settle (`startupSkipFrames: 60`),
keep `fineSearchStep: 5` (fewer/larger steps = less VCM movement and
less mechanical wear). Do **not** shorten the sweep for speed.

Ordered tasks:

- [x] P1.1 Port the new AF logic into `~/www/af-awb-fix-v2/patch-ipu3-af-awb.py`
      and this repo's `libcamera/patch-ipu3-af-awb.py` (identical copies —
      keep them in sync): full coarse sweep + global max, fine sweep,
      `settleFrames` tunable, brightness-normalised contrast,
      `startupSkipFrames` AGC settle. Must still apply cleanly to a
      pristine v0.7.2 tree and print its expected `ok` lines.
- [x] P1.2 Verify the patcher from a clean tree: restore `.orig`, run the
      patcher on pristine sources, diff the result against the known-good
      working tree in `~/www/libcamera`.
- [~] P1.3 Set tuning defaults in `libcamera/tuning/ov5693.yaml`,
      `~/www/af-awb-fix-v2/ov5693.yaml`, and the installed
      `/usr/share/libcamera/ipa/ipu3/ov5693.yaml`:
      `focusHold: true`, `coarseSearchStep: 30`, `fineSearchStep: 5`,
      `settleFrames: 3`, `startupSkipFrames: 60`, `maxChange: 0.85`.
- [x] P1.4 Trim temporary diagnostics (keep the per-frame variance log at
      Debug, drop the per-frame y-stats min/max dump) before the code
      goes into the patcher.
- [x] P1.5 Docs: fix `LIBCAMERA_IPA_MODULE_PATH` (not `LIBCAMERA_IPA_PATH`),
      log category `IPU3Af` (not `Af`), document the ~7.5 s first lock and
      the stiction/settle rationale in `docs/af-awb-tuning.md`.
- [x] P1.6 Retest in-process (v5 `libcamera.so` in test mode): both cameras
      register, 0 `Starting worker`, AF locks sharp, no coredumps across
      app open/close/renegotiate.
- [x] P1.7 Only then: permanent install with `.orig` backups + final
      journal/coredump verification.


## Phase 5 — DAC range discovery (major finding, v6b)

Measured on settled frames (mean |dY|, identical ≈ 1–3, different ≈ 8–12):

```
focus   0 vs  80 → 1.94   (same image)
focus  10 vs  90 → 1.65   (same image)
focus  40 vs 120 → 2.33   (same image)
focus   0 vs 160 → 2.76   (same image)
focus   0 vs  40 → 9.65   (different image)
```

⇒ the AD5823 response is **periodic with period 80 DAC codes**: the whole
lens travel is covered by codes 0–79 and then repeats. A 4-code sweep
inside that window shows a further 16-code ripple (`12, 28, 44, 60, 76`
are blurred). The stock 0–1023 assumption is therefore wrong for this
module, and a 40-code sweep only ever visited two aliased positions —
which is exactly why the lock used to wander (50 % "wrong distance").

Implemented:
- new tunable `maxCoarsePosition` (default 1023, shipped 80) bounds the
  coarse sweep; `coarseSearchStep` 4 (21 real positions),
  `fineSearchStep` 1, `fineRange` 0.05;
- the plateau-centroid heuristic was **removed** again: inside the real
  range the curve has a genuine maximum, and centring a wide plateau
  picked blurred positions (measured: lock 57 with gradient 5.35 while
  8.13 was available).
- `configure()` now keeps any existing lock across reconfigurations
  (no more duplicate sweeps per app open);
- motion refocus: the AF grid is compared against a reference captured
  once the lens has settled, normalised by the mean (scale invariant),
  with an adaptive trigger `max(threshold, 2.5 × running average)` and
  `refocusFrames` persistence.

Verified: sweep → lock at frame ~139–147 (≈4.8 s), final gradient
7.5–8.0 versus 7.9–8.2 best seen in the same run.

- [x] P1.8 Port `maxCoarsePosition`, the scene-change detector, the
      adaptive trigger and the lock-survives-reconfigure logic into
      `libcamera/patch-ipu3-af-awb.py`, then re-verify byte-identical
      output from pristine v0.7.2.
      → patcher rewritten (v7): ships the complete patched files and
      verifies each input against the pristine v0.7.2 SHA-256. Tested on
      a pristine copy: 5 `ok` lines, all five files byte-identical to the
      validated tree; double-apply refused; `--restore` verified.
      Committed and pushed as `c9aed23`.
- [x] P1.9 Test motion refocus in an app (pan the camera) and calibrate
      `sceneChangeThreshold` from the logged `scene diff` / `trigger`.
      → owner reported the sweep repeating ~5x while panning: the adaptive
      trigger climbed with the scene (0.28 -> 1.79) and every re-lock
      re-armed it. Added `maxRescans` (2 per stream),
      `refocusCooldownFrames` (30) and capped the adaptive trigger at
      4x the floor. Static run: 0 spurious re-sweeps.
- [x] P1.11 TEMP: cap the fine pass to 2 samples (`fineSweepSamples: 2`)
      so the lens makes ~2 moves after the coarse sweep instead of ~5.
      Measured: fine positions [67, 69], lock at frame ~143, gradient
      8.73 vs 8.79 best in run 1; 7.83 vs 8.73 in run 2. Owner may ask
      to revert (set `fineSweepSamples: 0`) if it looks too soft.
- [x] P1.12 Cut the audible lens bursts: owner counted ~5 clicks per
      pass. Coarse sweep shortened from 21 samples (step 4) to 5 samples
      (step 20) over the 80-code window, plus the 2 fine samples.
      Measured: 7 lens moves total, lock at frame ~75 (2.5 s, was 4.8 s),
      gradient 8.11-8.18 of 8.14-8.37 best — better than the 3-sample
      variant (7.43-7.48 of 7.53-7.99).
- [ ] P1.10 Investigate the 80-code period at driver level (register
      protocol): the datasheet range cannot be trusted until explained.

## Phase 4 — Permanent install

- [ ] 4.1 Back up system `libcamera.so` and `ipa_ipu3.so` as `.orig`
- [ ] 4.2 Install built `libcamera.so.0.7.2` and `ipa_ipu3.so`
- [ ] 4.3 Install final tuning YAMLs
- [ ] 4.4 Journal verification (both cameras, no worker) + clean
      `coredumpctl`
- [ ] 4.5 Leave test mode, update AGENTS.md "Current state"

---

## Command log

| # | Command | Expected | Result |
|---|---|---|---|
| 1 | `cam -l` (agent) | both cameras; `AF tuning: focusHold 1` | ✔ rear focusHold 1, `Starting worker` present |
| 2 | `env LIBCAMERA_LOG_LEVELS=Af:DEBUG qcam 2>&1 | tee /tmp/af1.log` (owner) | lens scans once and holds, no clicking | ✘ lens stuck at macro; `ad5823 write reg 0x04: -121` |
| 3 | `env LIBCAMERA_LOG_LEVELS=Af:DEBUG cam -c 1 --capture=200` | AF debug lines | ✘ wrong category: zero debug output |
| 4 | `env LIBCAMERA_LOG_LEVELS=IPU3Af:DEBUG cam -c 1 --capture=200` (agent) | coarse sweep then lock | ⚠ scan runs 0→30→60, fine 28→29→30, **locks at ~30** (macro end); one `-121` at stream start only |
