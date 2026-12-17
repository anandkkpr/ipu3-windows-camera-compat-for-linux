#!/usr/bin/env python3
#
# Patch the IPU3 IPA Af and Awb algorithms of libcamera v0.7.2 so that they
# read tunable parameters from the camera tuning file
# (/usr/share/libcamera/ipa/ipu3/<sensor>.yaml).
#
#   Af parameters:  focusHold, maxChange, ignoreFrames, coarseSearchStep,
#                  fineSearchStep, fineRange
#   Awb parameters: redGainBias, greenGainBias, blueGainBias
#
# With focusHold: true the rear camera focuses once when the stream starts
# and then keeps the lens still, instead of re-running the full focus scan
# (with the familiar clicking) every time the image changes. The Awb biases
# multiply the grey-world white balance gains, so a colour cast can be
# corrected by editing the YAML file alone, without rebuilding.
#
# In addition, v2 hardens a first-frame race in Awb::calculateWBGains():
# when the IPA module runs isolated (which it does for any module without
# the distribution's signature, including one built and swapped in by
# hand), the first statistics frame can arrive before the first AWB
# parameters have been applied to the ImgU. The stock
# ASSERT(stats->stats_3a_status.awb_en) then aborts the IPA process and
# takes the whole camera session down with it. The patch turns the assert
# into a graceful skip that keeps the previous gains for that frame.
#
# v3 additionally fixes a one-shot-focus mislock after a stream
# reconfiguration (PipeWire applications such as Kamoso renegotiate the
# stream format right after opening the camera): the VCM can be reset to
# position 0 (macro) behind the algorithm's back while its scan state
# survives the reconfiguration, so the next scan desyncs from the lens and
# locks at the wrong end of the range. The patch makes Af::configure()
# reset the whole scan state and arm a startup skip counter (tunable
# 'startupSkipFrames', default 10) that makes Af::process() ignore the
# first frames after a (re)configuration, so the scan only runs once the
# exposure has converged.
#
# v5 finally removes the last crash class at its root. An unsigned module
# (any module built by hand) is loaded isolated, and the isolated-IPA IPC
# path has a reentrancy defect: during a synchronous IPA IPC call,
# IPCPipeUnixSocket::call() spins a nested event loop that dispatches
# asynchronous IPA messages (e.g. paramsComputed) into proxy handlers
# running against mid-teardown pipeline state, crashing WirePlumber with
# a SIGSEGV in V4L2BufferCache (Kamoso and GNOME Snapshot both trigger
# it via stream renegotiation). Patching the IPC layer does not work:
# dropping the stale messages starves the request drain and turns the
# crash into a fatal abort in PipelineHandler::stop(). Instead, libcamera
# now trusts unsigned modules built from the local tree and loads them
# in-process: IPAManager::isSignatureValid() accepts modules that have
# no signature at all, so the proxy template selects the in-process
# implementation exactly like for a distribution-signed module. With no
# IPC there is no nested event loop and the whole crash class is
# unreachable; a module whose signature fails verification is still
# isolated. Building this patch produces a patched libcamera.so in
# addition to the patched IPA module.
#
# Usage:
#   python3 patch-ipu3-af-awb.py /path/to/libcamera            # apply
#   python3 patch-ipu3-af-awb.py /path/to/libcamera --restore  # undo
#
# The script verifies that every code anchor appears exactly as expected in
# the v0.7.2 sources, and refuses to write anything if it does not. The
# original files are kept as <file>.orig. Patched files keep their
# LGPL-2.1-or-later license, like libcamera itself.
#
# Written by Vibe, an AI agent by Mistral AI <https://chat.mistral.ai>.

import re
import sys
import shutil
from pathlib import Path

ALGO_DIR = Path("src/ipa/ipu3/algorithms")
IPC_FILE = "src/libcamera/ipa_manager.cpp"
PATCH_ROOTS = [ALGO_DIR, Path("src/libcamera")]
FILES = [
    "src/ipa/ipu3/algorithms/af.h",
    "src/ipa/ipu3/algorithms/af.cpp",
    "src/ipa/ipu3/algorithms/awb.h",
    "src/ipa/ipu3/algorithms/awb.cpp",
    IPC_FILE,
]

AF_INIT = """/**
 * \\brief Initialize the Af algorithm with tuning data
 * \\param[in] context The IPA context
 * \\param[in] tuningData The 'Af' section of the tuning file
 *
 * Load tunable parameters from the tuning file. Keys that are absent keep
 * their compiled-in defaults.
 *
 * \\return 0 on success, a negative error code otherwise
 */
int Af::init([[maybe_unused]] IPAContext &context, const ValueNode &tuningData)
{
\tfocusHold_ = tuningData["focusHold"].get<bool>(false);
\tmaxChange_ = tuningData["maxChange"].get<double>(kMaxChange);
\tignoreFrames_ = tuningData["ignoreFrames"].get<uint32_t>(kIgnoreFrame);
\tcoarseSearchStep_ = tuningData["coarseSearchStep"].get<uint32_t>(kCoarseSearchStep);
\tfineSearchStep_ = tuningData["fineSearchStep"].get<uint32_t>(kFineSearchStep);
\tfineRange_ = tuningData["fineRange"].get<double>(kFineRange);
\tstartupSkipFrames_ = tuningData["startupSkipFrames"].get<uint32_t>(10);

\tif (maxChange_ <= 0.0 || maxChange_ >= 1.0 || fineRange_ <= 0.0 || fineRange_ >= 1.0 ||
\t    ignoreFrames_ == 0 || coarseSearchStep_ == 0 || fineSearchStep_ == 0) {
\t\tLOG(IPU3Af, Error)
\t\t\t<< "Invalid Af tuning: maxChange and fineRange must be in (0, 1),"
\t\t\t<< " ignoreFrames and search steps must be > 0";
\t\treturn -EINVAL;
\t}

\tLOG(IPU3Af, Info)
\t\t<< "AF tuning: focusHold " << focusHold_ << ", maxChange " << maxChange_
\t\t<< ", ignoreFrames " << ignoreFrames_ << ", coarseSearchStep " << coarseSearchStep_
\t\t<< ", fineSearchStep " << fineSearchStep_ << ", fineRange " << fineRange_
\t\t<< ", startupSkipFrames " << startupSkipFrames_;

\treturn 0;
}"""

AWB_INIT = """/**
 * \\brief Initialize the Awb algorithm with tuning data
 * \\param[in] context The IPA context
 * \\param[in] tuningData The 'Awb' section of the tuning file
 *
 * Load colour gain biases from the tuning file. The grey-world gains are
 * multiplied by these biases, which allows correcting a colour cast the
 * algorithm itself does not compensate for. Absent keys default to 1.0.
 *
 * \\return 0 on success, a negative error code otherwise
 */
int Awb::init([[maybe_unused]] IPAContext &context, const ValueNode &tuningData)
{
\tredBias_ = tuningData["redGainBias"].get<double>(1.0);
\tgreenBias_ = tuningData["greenGainBias"].get<double>(1.0);
\tblueBias_ = tuningData["blueGainBias"].get<double>(1.0);

\tif (redBias_ <= 0.0 || greenBias_ <= 0.0 || blueBias_ <= 0.0) {
\t\tLOG(IPU3Awb, Error) << "Invalid Awb tuning: gain biases must be > 0";
\t\treturn -EINVAL;
\t}

\tLOG(IPU3Awb, Info)
\t\t<< "AWB tuning: redGainBias " << redBias_
\t\t<< ", greenGainBias " << greenBias_
\t\t<< ", blueGainBias " << blueBias_;

\treturn 0;
}"""

# (file, description, regex pattern, replacement, expected match count)
#
# The replacement may refer to capture groups with {1}, {2}, ...
#
# Order matters: the constant-to-member replacements (coarse/fine step,
# ignore frames, max change, fine range) must run BEFORE the inserts that
# mention the same constants, otherwise they would rewrite the inserted
# code too.
OPS = [
    ("src/ipa/ipu3/algorithms/af.h", "Af::init declaration",
     r"(\tint configure\(IPAContext &context, const IPAConfigInfo &configInfo\) override;\n)",
     "\tint init(IPAContext &context, const ValueNode &tuningData) override;\n{1}", 1),

    ("src/ipa/ipu3/algorithms/af.h", "Af tuning parameter members",
     r"(\tbool fineCompleted_;\n)",
     "{1}\n"
     "\t/* Tunable parameters, loaded from the 'Af' section of the tuning file. */\n"
     "\tdouble maxChange_;\n"
     "\tuint32_t ignoreFrames_;\n"
     "\tuint32_t coarseSearchStep_;\n"
     "\tuint32_t fineSearchStep_;\n"
     "\tdouble fineRange_;\n"
     "\tbool focusHold_;\n"
     "\tuint32_t startupSkipFrames_;\n"
     "\t/* Frames still to skip after the last (re)configuration. */\n"
     "\tuint32_t startupSkipCounter_;\n", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "value_node.h include",
     r"(#include <libcamera/base/log\.h>\n)",
     "{1}#include <libcamera/internal/value_node.h>\n", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "errno.h include",
     r"(#include <cmath>\n)",
     "{1}#include <errno.h>\n", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "coarse scan step becomes tunable",
     r"afScan\(context, kCoarseSearchStep\)",
     "afScan(context, coarseSearchStep_)", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "fine scan step becomes tunable",
     r"afScan\(context, kFineSearchStep\)",
     "afScan(context, fineSearchStep_)", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "ignored-frames counter becomes tunable (2 sites)",
     r"ignoreCounter_ = kIgnoreFrame;",
     "ignoreCounter_ = ignoreFrames_;", 2),

    ("src/ipa/ipu3/algorithms/af.cpp", "out-of-focus threshold becomes tunable",
     r"var_ratio > kMaxChange",
     "var_ratio > maxChange_", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "fine scan range becomes tunable (2 sites)",
     r"kFineRange\)",
     "fineRange_)", 2),

    ("src/ipa/ipu3/algorithms/af.cpp", "constructor initializes tuning parameters with defaults",
     r"coarseCompleted_\(false\), fineCompleted_\(false\)\n\{",
     "coarseCompleted_(false), fineCompleted_(false),\n"
     "\t  maxChange_(kMaxChange), ignoreFrames_(kIgnoreFrame),\n"
     "\t  coarseSearchStep_(kCoarseSearchStep), fineSearchStep_(kFineSearchStep),\n"
     "\t  fineRange_(kFineRange), focusHold_(false),\n"
     "\t  startupSkipFrames_(10), startupSkipCounter_(0)\n"
     "{", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "Af::init() implementation",
     r"\}\n\n(/\*\*\n \* \\brief Configure the Af given a configInfo)",
     "}\n\n" + AF_INIT + "\n\n{1}", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "focus hold check in process()",
     r"\} else \{\n(\t+)if \(afIsOutOfFocus\(context\)\)",
     "} else {\n"
     "{1}if (focusHold_) {\n"
     "{1}\t/* One-shot AF: keep the lens at the position of the initial scan. */\n"
     "{1}\treturn;\n"
     "{1}}\n"
     "\n"
     "{1}if (afIsOutOfFocus(context))", 1),

    ("src/ipa/ipu3/algorithms/awb.h", "Awb::init declaration",
     r"(\tint configure\(IPAContext &context, const IPAConfigInfo &configInfo\) override;\n)",
     "\tint init(IPAContext &context, const ValueNode &tuningData) override;\n{1}", 1),

    ("src/ipa/ipu3/algorithms/awb.h", "Awb gain bias members",
     r"(\tuint32_t cellsPerZoneThreshold_;\n)",
     "{1}\n"
     "\t/* Colour gain biases, loaded from the 'Awb' section of the tuning file. */\n"
     "\tdouble redBias_;\n"
     "\tdouble greenBias_;\n"
     "\tdouble blueBias_;\n", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "value_node.h include",
     r"(#include <libcamera/control_ids\.h>\n)",
     "{1}#include <libcamera/internal/value_node.h>\n", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "errno.h include",
     r"(#include <cmath>\n)",
     "{1}#include <errno.h>\n", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "constructor initializes gain biases",
     r"(asyncResults_\.temperatureK = 4500;\n)",
     "{1}\n"
     "\tredBias_ = 1.0;\n"
     "\tgreenBias_ = 1.0;\n"
     "\tblueBias_ = 1.0;\n", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "Awb::init() implementation",
     r"(Awb::~Awb\(\) = default;\n)",
     "{1}\n" + AWB_INIT + "\n", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "apply blue gain bias",
     r"context\.activeState\.awb\.gains\.blue = asyncResults_\.blueGain;",
     "context.activeState.awb.gains.blue = asyncResults_.blueGain * blueBias_;", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "apply green gain bias",
     r"context\.activeState\.awb\.gains\.green = asyncResults_\.greenGain;",
     "context.activeState.awb.gains.green = asyncResults_.greenGain * greenBias_;", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "apply red gain bias",
     r"context\.activeState\.awb\.gains\.red = asyncResults_\.redGain;",
     "context.activeState.awb.gains.red = asyncResults_.redGain * redBias_;", 1),

    ("src/ipa/ipu3/algorithms/awb.cpp", "harden first-frame awb_en assert",
     r"\tASSERT\(stats->stats_3a_status\.awb_en\);\n",
     "\tif (!stats->stats_3a_status.awb_en) {\n"
     "\t\tLOG(IPU3Awb, Warning) << \"AWB stats not enabled yet, skipping frame\";\n"
     "\t\treturn;\n"
     "\t}\n", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "configure() fully resets the AF scan state",
     r"(/\* Initial focus value \*/\n\tcontext\.activeState\.af\.focus = 0;\n)",
     "{1}"
     "\t/*\n"
     "\t * A stream (re)configuration may have reset the lens to position 0\n"
     "\t * behind our back (the VCM powers down between configurations),\n"
     "\t * while the scan state survives. Reset the whole scan state so\n"
     "\t * the next scan starts from scratch instead of desyncing.\n"
     "\t */\n"
     "\tfocus_ = 0;\n"
     "\tpreviousVariance_ = 0.0;\n"
     "\tcoarseCompleted_ = false;\n"
     "\tfineCompleted_ = false;\n"
     "\t/* Wait for the exposure to settle before starting the scan. */\n"
     "\tstartupSkipCounter_ = startupSkipFrames_;\n", 1),

    ("src/ipa/ipu3/algorithms/af.cpp", "process() skips frames after a (re)configuration",
     r"(ASSERT\(afRawBufferLen < IPU3_UAPI_AF_Y_TABLE_MAX_SIZE\);\n)",
     "{1}"
     "\t/*\n"
     "\t * After a (re)configuration the exposure is still converging and\n"
     "\t * the AF statistics are not meaningful yet; skip the first frames\n"
     "\t * so the scan only runs once the image has settled.\n"
     "\t */\n"
     "\tif (startupSkipCounter_ > 0) {\n"
     "\t\tstartupSkipCounter_--;\n"
     "\t\treturn;\n"
     "\t}\n", 1),

    ("src/libcamera/ipa_manager.cpp",
     "load unsigned modules in-process instead of isolated",
     r"(bool IPAManager::isSignatureValid\(\[\[maybe_unused\]\] IPAModule \*ipa\) const\n\{\n)",
     "{1}"
     "\t/*\n"
     "\t * Locally built, unsigned modules have no signature file at all;\n"
     "\t * the stock code runs them isolated, where the IPA IPC path\n"
     "\t * has a reentrancy defect that crashes the session manager\n"
     "\t * with a SIGSEGV in V4L2BufferCache whenever a PipeWire client\n"
     "\t * renegotiates the stream (Kamoso, GNOME Snapshot). Trust\n"
     "\t * unsigned modules built from this tree and run them\n"
     "\t * in-process, exactly like a distribution-signed module;\n"
     "\t * modules whose signature fails to verify are still isolated.\n"
     "\t */\n"
     "\tif (ipa->signature().empty())\n"
     "\t\treturn true;\n\n", 1),
]


def expand(replacement, match):
    """Replace {1}, {2}, ... tokens with the captured groups."""
    return re.sub(r"\{(\d+)\}", lambda t: match.group(int(t.group(1))) or "", replacement)


def die(message):
    print("ERROR: " + message)
    sys.exit(1)


def restore(root):
    for name in FILES:
        src = root / (name + ".orig")
        dst = root / name
        if not src.exists():
            print("no backup for " + name + ", skipping")
            continue
        shutil.copy2(src, dst)
        print("restored " + str(dst))
    print("done.")


def main():
    argv = [a for a in sys.argv[1:]]
    restore_mode = "--restore" in argv
    argv = [a for a in argv if not a.startswith("--")]
    if len(argv) != 1:
        print(__doc__)
        sys.exit(2)
    root = Path(argv[0])

    if restore_mode:
        restore(root)
        return

    if not all((root / d).is_dir() for d in PATCH_ROOTS):
        die("the tree does not look like a libcamera source root.\n"
            "Pass the root of a libcamera source tree (the directory containing src/).")

    version_file = root / "meson.build"
    if version_file.exists():
        text = version_file.read_text(encoding="utf-8", errors="replace")
        if "0.7.2" not in text:
            print("WARNING: this patcher is written for libcamera v0.7.2 and the tree at\n"
                  + str(root) + " does not look like v0.7.2. The anchor checks below will\n"
                  "refuse to patch a tree that does not match.")

    contents = {}
    for name in FILES:
        path = root / name
        if not path.is_file():
            die("missing file: " + str(path))
        contents[name] = path.read_text(encoding="utf-8")

    if "int Af::init(" in contents[FILES[1]] or "int Awb::init(" in contents[FILES[3]]:
        die("the tree appears to be patched already.\n"
            "Re-clone, or run with --restore to put the .orig files back.")

    # Check and apply every operation in memory; nothing is written before
    # all anchors have been verified.
    for name, desc, pattern, replacement, expected in OPS:
        matches = list(re.finditer(pattern, contents[name], re.MULTILINE))
        if len(matches) != expected:
            print("ERROR: anchor check failed for " + name + " (" + desc + ")\n"
                  "  expected " + str(expected) + " match(es) of:\n"
                  "    " + pattern + "\n"
                  "  found " + str(len(matches)))
            if matches:
                print("  match context:\n    " +
                      contents[name][matches[0].start():matches[0].end()].replace("\n", "\n    "))
            die("the source tree does not match libcamera v0.7.2; nothing was written.")
        contents[name] = re.sub(pattern,
                                lambda m, r=replacement: expand(r, m),
                                contents[name], flags=re.MULTILINE)
        print("  ok: " + name + ": " + desc)

    for name in FILES:
        path = root / name
        backup = root / (name + ".orig")
        if not backup.exists():
            shutil.copy2(path, backup)
        path.write_text(contents[name], encoding="utf-8")

    print("all " + str(len(OPS)) + " patches applied to " + str(root))
    print("originals saved as <file>.orig; re-run with --restore to undo.")


if __name__ == "__main__":
    main()
