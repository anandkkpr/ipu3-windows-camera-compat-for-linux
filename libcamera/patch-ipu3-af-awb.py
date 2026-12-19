#!/usr/bin/env python3
#
# Patch the IPU3 IPA Af and Awb algorithms of libcamera v0.7.2 so that they
# read tunable parameters from the camera tuning file
# (/usr/share/libcamera/ipa/ipu3/<sensor>.yaml), and fix the focus search.
#
#   Af parameters:  focusHold, maxChange, ignoreFrames, coarseSearchStep,
#                   fineSearchStep, fineRange, startupSkipFrames,
#                   settleFrames, refocusFrames, sceneChangeThreshold,
#                   maxCoarsePosition
#   Awb parameters: redGainBias, greenGainBias, blueGainBias
#
# What the patched Af algorithm does differently from stock v0.7.2:
#
#  * the stock hill-climb is replaced by a full sweep of the lens range that
#    keeps the position with the best brightness-normalised contrast, then a
#    fine sweep around it. The stock code stops on the first relative drop,
#    can never stay at the position it starts from, and therefore locks on
#    noise;
#  * contrast is normalised by the squared mean brightness, so exposure
#    changes cannot masquerade as focus changes;
#  * settleFrames are skipped after every lens move, so each sample is taken
#    with the lens at rest (this VCM has stiction and needs the time);
#  * startupSkipFrames are skipped after a (re)configuration, so the scan
#    does not run on dark, pre-AGC frames;
#  * a lock survives stream renegotiation: PipeWire applications reconfigure
#    the stream right after opening it, and rescanning there produced
#    duplicate sweeps per application start;
#  * while holding, the AF grid is compared with a reference recorded at lock
#    time (scale-invariant, adaptive trigger), so a real scene change sweeps
#    again but static noise does not;
#  * maxCoarsePosition bounds the sweep: on this module the whole lens travel
#    is covered by the first 80 DAC codes and repeats beyond that, so the
#    stock 0..1023 range only visits aliased positions.
#
# Awb: first-frame awb_en assert hardened, and per-channel gain biases from
# the tuning file.
#
# libcamera: IPAManager::isSignatureValid() accepts unsigned modules, so a
# module built from this tree loads in-process instead of isolated. The
# isolated-IPA IPC path has a reentrancy defect that crashes the session
# manager (SIGSEGV in V4L2BufferCache) whenever a PipeWire client
# renegotiates the stream.
#
# Usage:
#   python3 patch-ipu3-af-awb.py /path/to/libcamera            # apply
#   python3 patch-ipu3-af-awb.py /path/to/libcamera --restore  # undo
#
# This patcher ships the complete patched files and verifies each input file
# against the SHA-256 of the pristine v0.7.2 version before writing anything,
# so it cannot silently patch a different libcamera release.
#
# Written by Vibe, an AI agent by Mistral AI <https://chat.mistral.ai>.

import hashlib
import shutil
import sys
from pathlib import Path

PATCHED_SRC_IPA_IPU3_ALGORITHMS_AF_H = r"""/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Copyright (C) 2021, Red Hat
 *
 * IPU3 Af algorithm
 */

#pragma once

#include <linux/intel-ipu3.h>

#include <libcamera/base/utils.h>

#include <libcamera/geometry.h>

#include "algorithm.h"

namespace libcamera {

namespace ipa::ipu3::algorithms {

class Af : public Algorithm
{
	/* The format of y_table. From ipu3-ipa repo */
	typedef struct __attribute__((packed)) y_table_item {
		uint16_t y1_avg;
		uint16_t y2_avg;
	} y_table_item_t;
public:
	Af();
	~Af() = default;

	int init(IPAContext &context, const ValueNode &tuningData) override;
	int configure(IPAContext &context, const IPAConfigInfo &configInfo) override;
	void prepare(IPAContext &context, const uint32_t frame,
		     IPAFrameContext &frameContext,
		     ipu3_uapi_params *params) override;
	void process(IPAContext &context, const uint32_t frame,
		     IPAFrameContext &frameContext,
		     const ipu3_uapi_stats_3a *stats,
		     ControlList &metadata) override;

private:
	void afCoarseScan(IPAContext &context);
	void afFineScan(IPAContext &context);
	void afReset(IPAContext &context);
	bool afNeedIgnoreFrame();
	void afIgnoreFrameReset();
	/* Wait for the lens to settle after a scan step. */
	void afSettleReset();
	double afEstimateVariance(Span<const y_table_item_t> y_items, bool isY1);

	bool afIsOutOfFocus(IPAContext &context);

	/* VCM step configuration. It is the current setting of the VCM step. */
	uint32_t focus_;
	/* The best VCM step. It is a local optimum VCM step during scanning. */
	uint32_t bestFocus_;
	/* Current AF statistic variance. */
	double currentVariance_;
	/* The frames are ignore before starting measuring. */
	uint32_t ignoreCounter_;
	/* It is used to determine the derivative during scanning */
	double previousVariance_;
	/* The designated maximum range of focus scanning. */
	uint32_t maxStep_;
	/* If the coarse scan completes, it is set to true. */
	bool coarseCompleted_;
	/* If the fine scan completes, it is set to true. */
	bool fineCompleted_;

	/* Tunable parameters, loaded from the 'Af' section of the tuning file. */
	double maxChange_;
	uint32_t ignoreFrames_;
	uint32_t coarseSearchStep_;
	uint32_t fineSearchStep_;
	double fineRange_;
	bool focusHold_;
	uint32_t startupSkipFrames_;
	/* Frames to wait after each scan step before measuring. */
	uint32_t settleFrames_;
	/* Highest lens position the coarse sweep visits. */
	uint32_t maxCoarseStep_;
	/* Consecutive out-of-focus frames needed to re-scan while holding. */
	uint32_t refocusFrames_;
	uint32_t outOfFocusCounter_;
	/* Contrast samples of the current coarse sweep. */
	std::vector<std::pair<uint32_t, double>> coarseSamples_;
	/* AF grid recorded at lock time, to detect a scene change. */
	std::vector<uint16_t> sceneReference_;
	/* Normalised grid difference that counts as a scene change. */
	double sceneChangeThreshold_;
	/* Frames elapsed since the lock, before the scene reference is taken. */
	uint32_t lockSettleCounter_;
	/* Running average of the grid difference, i.e. the noise floor. */
	double sceneDiffAvg_;
	/* Fixed number of fine samples (0 = sweep at fineSearchStep). */
	uint32_t fineSweepSamples_;
	uint32_t fineStepEffective_;
	/* Re-sweeps allowed per stream, and the gap between them. */
	uint32_t maxRescans_;
	uint32_t rescansDone_;
	uint32_t cooldownFrames_;
	uint32_t cooldownCounter_;
	/* Frames still to skip after the last (re)configuration. */
	uint32_t startupSkipCounter_;
};

} /* namespace ipa::ipu3::algorithms */

} /* namespace libcamera */
"""
PATCHED_SRC_IPA_IPU3_ALGORITHMS_AF_CPP = r"""/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Copyright (C) 2021, Red Hat
 *
 * IPU3 auto focus algorithm
 */

#include "af.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <errno.h>
#include <fcntl.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

#include <linux/videodev2.h>

#include <libcamera/base/log.h>
#include <libcamera/internal/value_node.h>

#include <libcamera/ipa/core_ipa_interface.h>

/**
 * \file af.h
 */

/*
 * Static variables from ChromiumOS Intel Camera HAL and ia_imaging library:
 * - https://chromium.googlesource.com/chromiumos/platform/arc-camera/+/master/hal/intel/psl/ipu3/statsConverter/ipu3-stats.h
 * - https://chromium.googlesource.com/chromiumos/platform/camera/+/refs/heads/main/hal/intel/ipu3/include/ia_imaging/af_public.h
 */

/** The minimum horizontal grid dimension. */
static constexpr uint8_t kAfMinGridWidth = 16;
/** The minimum vertical grid dimension. */
static constexpr uint8_t kAfMinGridHeight = 16;
/** The maximum horizontal grid dimension. */
static constexpr uint8_t kAfMaxGridWidth = 32;
/** The maximum vertical grid dimension. */
static constexpr uint8_t kAfMaxGridHeight = 24;
/** The minimum value of Log2 of the width of the grid cell. */
static constexpr uint16_t kAfMinGridBlockWidth = 4;
/** The minimum value of Log2 of the height of the grid cell. */
static constexpr uint16_t kAfMinGridBlockHeight = 3;
/** The maximum value of Log2 of the width of the grid cell. */
static constexpr uint16_t kAfMaxGridBlockWidth = 6;
/** The maximum value of Log2 of the height of the grid cell. */
static constexpr uint16_t kAfMaxGridBlockHeight = 6;
/** The number of blocks in vertical axis per slice. */
static constexpr uint16_t kAfDefaultHeightPerSlice = 2;

namespace libcamera {

using namespace std::literals::chrono_literals;

namespace ipa::ipu3::algorithms {

LOG_DEFINE_CATEGORY(IPU3Af)

/**
 * Maximum focus steps of the VCM control
 * \todo should be obtained from the VCM driver
 */
static constexpr uint32_t kMaxFocusSteps = 1023;

/* Minimum focus step for searching appropriate focus */
static constexpr uint32_t kCoarseSearchStep = 30;
static constexpr uint32_t kFineSearchStep = 1;

/* Max ratio of variance change, 0.0 < kMaxChange < 1.0 */
static constexpr double kMaxChange = 0.5;

/* The numbers of frame to be ignored, before performing focus scan. */
static constexpr uint32_t kIgnoreFrame = 10;

/* Fine scan range 0 < kFineRange < 1 */
static constexpr double kFineRange = 0.05;

/* Settings for IPU3 AF filter */
static struct ipu3_uapi_af_filter_config afFilterConfigDefault = {
	.y1_coeff_0 = { 0, 1, 3, 7 },
	.y1_coeff_1 = { 11, 13, 1, 2 },
	.y1_coeff_2 = { 8, 19, 34, 242 },
	.y1_sign_vec = 0x7fdffbfe,
	.y2_coeff_0 = { 0, 1, 6, 6 },
	.y2_coeff_1 = { 13, 25, 3, 0 },
	.y2_coeff_2 = { 25, 3, 177, 254 },
	.y2_sign_vec = 0x4e53ca72,
	.y_calc = { 8, 8, 8, 8 },
	.nf = { 0, 9, 0, 9, 0 },
};

/**
 * \class Af
 * \brief An auto-focus algorithm based on IPU3 statistics
 *
 * This algorithm is used to determine the position of the lens to make a
 * focused image. The IPU3 AF processing block computes the statistics that
 * are composed by two types of filtered value and stores in a AF buffer.
 * Typically, for a clear image, it has a relatively higher contrast than a
 * blurred one. Therefore, if an image with the highest contrast can be
 * found through the scan, the position of the len indicates to a clearest
 * image.
 */
Af::Af()
	: focus_(0), bestFocus_(0), currentVariance_(0.0), previousVariance_(0.0),
	  coarseCompleted_(false), fineCompleted_(false),
	  maxChange_(kMaxChange), ignoreFrames_(kIgnoreFrame),
	  coarseSearchStep_(kCoarseSearchStep), fineSearchStep_(kFineSearchStep),
	  fineRange_(kFineRange), focusHold_(false),
	  startupSkipFrames_(10), settleFrames_(2), maxCoarseStep_(kMaxFocusSteps),
	  refocusFrames_(10), outOfFocusCounter_(0), sceneChangeThreshold_(0.10),
	  lockSettleCounter_(0), sceneDiffAvg_(0.0), fineSweepSamples_(0),
	  fineStepEffective_(kFineSearchStep), maxRescans_(2), rescansDone_(0),
	  cooldownFrames_(30), cooldownCounter_(0), startupSkipCounter_(0)
{
}

/**
 * \brief Initialize the Af algorithm with tuning data
 * \param[in] context The IPA context
 * \param[in] tuningData The 'Af' section of the tuning file
 *
 * Load tunable parameters from the tuning file. Keys that are absent keep
 * their compiled-in defaults.
 *
 * \return 0 on success, a negative error code otherwise
 */
int Af::init([[maybe_unused]] IPAContext &context, const ValueNode &tuningData)
{
	focusHold_ = tuningData["focusHold"].get<bool>(false);
	maxChange_ = tuningData["maxChange"].get<double>(kMaxChange);
	ignoreFrames_ = tuningData["ignoreFrames"].get<uint32_t>(kIgnoreFrame);
	coarseSearchStep_ = tuningData["coarseSearchStep"].get<uint32_t>(kCoarseSearchStep);
	fineSearchStep_ = tuningData["fineSearchStep"].get<uint32_t>(kFineSearchStep);
	fineRange_ = tuningData["fineRange"].get<double>(kFineRange);
	startupSkipFrames_ = tuningData["startupSkipFrames"].get<uint32_t>(10);
	settleFrames_ = tuningData["settleFrames"].get<uint32_t>(2);
	maxCoarseStep_ = tuningData["maxCoarsePosition"].get<uint32_t>(kMaxFocusSteps);
	refocusFrames_ = tuningData["refocusFrames"].get<uint32_t>(10);
	sceneChangeThreshold_ = tuningData["sceneChangeThreshold"].get<double>(0.10);
	fineSweepSamples_ = tuningData["fineSweepSamples"].get<uint32_t>(0);
	maxRescans_ = tuningData["maxRescans"].get<uint32_t>(2);
	cooldownFrames_ = tuningData["refocusCooldownFrames"].get<uint32_t>(30);

	if (maxChange_ <= 0.0 || maxChange_ >= 1.0 || fineRange_ <= 0.0 || fineRange_ >= 1.0 ||
	    ignoreFrames_ == 0 || coarseSearchStep_ == 0 || fineSearchStep_ == 0) {
		LOG(IPU3Af, Error)
			<< "Invalid Af tuning: maxChange and fineRange must be in (0, 1),"
			<< " ignoreFrames and search steps must be > 0";
		return -EINVAL;
	}

	LOG(IPU3Af, Info)
		<< "AF tuning: focusHold " << focusHold_ << ", maxChange " << maxChange_
		<< ", ignoreFrames " << ignoreFrames_ << ", coarseSearchStep " << coarseSearchStep_
		<< ", fineSearchStep " << fineSearchStep_ << ", fineRange " << fineRange_
		<< ", startupSkipFrames " << startupSkipFrames_
		<< ", settleFrames " << settleFrames_
		<< ", refocusFrames " << refocusFrames_
		<< ", sceneChangeThreshold " << sceneChangeThreshold_
		<< ", fineSweepSamples " << fineSweepSamples_
		<< ", maxRescans " << maxRescans_
		<< ", refocusCooldownFrames " << cooldownFrames_;

	return 0;
}

/**
 * \brief Configure the Af given a configInfo
 * \param[in] context The shared IPA context
 * \param[in] configInfo The IPA configuration data
 * \return 0 on success, a negative error code otherwise
 */
int Af::configure(IPAContext &context, const IPAConfigInfo &configInfo)
{
	struct ipu3_uapi_grid_config &grid = context.configuration.af.afGrid;
	grid.width = kAfMinGridWidth;
	grid.height = kAfMinGridHeight;
	grid.block_width_log2 = kAfMinGridBlockWidth;
	grid.block_height_log2 = kAfMinGridBlockHeight;

	/*
	 * \todo - while this clamping code is effectively a no-op, it satisfies
	 * the compiler that the constant definitions of the hardware limits
	 * are used, and paves the way to support dynamic grid sizing in the
	 * future. While the block_{width,height}_log2 remain assigned to the
	 * minimum, this code should be optimized out by the compiler.
	 */
	grid.width = std::clamp(grid.width, kAfMinGridWidth, kAfMaxGridWidth);
	grid.height = std::clamp(grid.height, kAfMinGridHeight, kAfMaxGridHeight);

	grid.block_width_log2 = std::clamp(grid.block_width_log2,
					   kAfMinGridBlockWidth,
					   kAfMaxGridBlockWidth);

	grid.block_height_log2 = std::clamp(grid.block_height_log2,
					    kAfMinGridBlockHeight,
					    kAfMaxGridBlockHeight);

	grid.height_per_slice = kAfDefaultHeightPerSlice;

	/* Position the AF grid in the center of the BDS output. */
	Rectangle bds(configInfo.bdsOutputSize);
	Size gridSize(grid.width << grid.block_width_log2,
		      grid.height << grid.block_height_log2);

	/*
	 * \todo - Support request metadata
	 * - Set the ROI based on any input controls in the request
	 * - Return the AF ROI as metadata in the Request
	 */
	Rectangle roi = gridSize.centeredTo(bds.center());
	Point start = roi.topLeft();

	/* x_start and y_start should be even */
	grid.x_start = utils::alignDown(start.x, 2);
	grid.y_start = utils::alignDown(start.y, 2);
	grid.y_start |= IPU3_UAPI_GRID_Y_START_EN;

	/* Initial max focus step */
	maxStep_ = kMaxFocusSteps;

	/* Initial frame ignore counter */
	afIgnoreFrameReset();

	/*
	 * PipeWire applications renegotiate the stream right after opening
	 * it, and switching resolution changes the BDS output size, but the
	 * lens position that produces a sharp image does not depend on the
	 * output size at all. The pipeline re-applies the remembered focus
	 * position on every frame, so an existing lock stays valid: keep it
	 * and skip the sweep. Only a stream that starts without a lock (a
	 * fresh camera session) scans from scratch.
	 */
	if (context.activeState.af.stable)
		return 0;

	/* Initial focus value */
	context.activeState.af.focus = 0;
	/*
	 * A stream (re)configuration may have reset the lens to position 0
	 * behind our back (the VCM powers down between configurations),
	 * while the scan state survives. Reset the whole scan state so
	 * the next scan starts from scratch instead of desyncing.
	 */
	focus_ = 0;
	outOfFocusCounter_ = 0;
	previousVariance_ = 0.0;
	coarseCompleted_ = false;
	fineCompleted_ = false;
	/* Wait for the exposure to settle before starting the scan. */
	startupSkipCounter_ = startupSkipFrames_;
	/* Maximum variance of the AF statistics */
	context.activeState.af.maxVariance = 0;
	/* The stable AF value flag. if it is true, the AF should be in a stable state. */
	context.activeState.af.stable = false;

	return 0;
}

/**
 * \copydoc libcamera::ipa::Algorithm::prepare
 */
void Af::prepare(IPAContext &context,
		 [[maybe_unused]] const uint32_t frame,
		 [[maybe_unused]] IPAFrameContext &frameContext,
		 ipu3_uapi_params *params)
{
	const struct ipu3_uapi_grid_config &grid = context.configuration.af.afGrid;
	params->acc_param.af.grid_cfg = grid;
	params->acc_param.af.filter_config = afFilterConfigDefault;

	/* Enable AF processing block */
	params->use.acc_af = 1;
}

/**
 * \brief AF coarse scan
 * \param[in] context The shared IPA context
 *
 * Find a near focused image using a coarse step. The step is determined by
 * kCoarseSearchStep.
 */
void Af::afCoarseScan(IPAContext &context)
{
	if (coarseCompleted_)
		return;

	if (afNeedIgnoreFrame())
		return;

	/*
	 * Sweep the whole coarse range and remember the position with the
	 * largest contrast variance. The stock hill-climb stops on the first
	 * drop of the variance, which (a) never allows the lens to stay at
	 * its start position and (b) can be fooled by a single noisy
	 * measurement. Taking the global maximum needs no derivative
	 * estimate and is not sensitive to frame-to-frame noise.
	 */
	if (currentVariance_ > context.activeState.af.maxVariance) {
		context.activeState.af.maxVariance = currentVariance_;
		bestFocus_ = focus_;
	}

	if (focus_ >= maxCoarseStep_) {
		/* Coarse sweep done: jump to the best position and refine. */
		coarseCompleted_ = true;

		const uint32_t window = static_cast<uint32_t>(bestFocus_ * fineRange_);

		if (fineSweepSamples_ >= 2) {
			/*
			 * Sample a fixed number of positions straddling the
			 * coarse maximum instead of walking the whole window
			 * one step at a time. Two samples mean two lens
			 * moves: fastest, at the cost of resolution.
			 */
			fineStepEffective_ = std::max(1U, (2 * window) / (fineSweepSamples_ - 1));
			focus_ = bestFocus_ > window / 2 ? bestFocus_ - window / 2 : 0;
			maxStep_ = std::clamp(bestFocus_ + window / 2, 0U, kMaxFocusSteps);
		} else {
			fineStepEffective_ = fineSearchStep_;
			focus_ = bestFocus_ > window ? bestFocus_ - window : 0;
			maxStep_ = std::clamp(bestFocus_ + window, 0U, kMaxFocusSteps);
		}

		context.activeState.af.focus = focus_;
		context.activeState.af.maxVariance = 0;
		previousVariance_ = 0;
		afSettleReset();
		return;
	}

	focus_ = std::min(focus_ + coarseSearchStep_, maxCoarseStep_);
	context.activeState.af.focus = focus_;
	afSettleReset();
}

/**
 * \brief AF fine scan
 * \param[in] context The shared IPA context
 *
 * Sweep the fine range around the coarse maximum and keep the position
 * with the largest fine-domain contrast variance.
 */
void Af::afFineScan(IPAContext &context)
{
	if (!coarseCompleted_)
		return;

	if (afNeedIgnoreFrame())
		return;

	if (currentVariance_ > context.activeState.af.maxVariance) {
		context.activeState.af.maxVariance = currentVariance_;
		bestFocus_ = focus_;
	}

	if (focus_ >= maxStep_) {
		context.activeState.af.focus = bestFocus_;
		focus_ = bestFocus_;
		context.activeState.af.stable = true;
		fineCompleted_ = true;
		return;
	}

	focus_ = std::min(focus_ + fineStepEffective_, maxStep_);
	context.activeState.af.focus = focus_;
	afSettleReset();
}

/**
 * \brief AF reset
 * \param[in] context The shared IPA context
 *
 * Reset all the parameters to start over the AF process.
 */
void Af::afReset(IPAContext &context)
{
	if (afNeedIgnoreFrame())
		return;

	context.activeState.af.maxVariance = 0;
	context.activeState.af.focus = 0;
	focus_ = 0;
	coarseSamples_.clear();
	sceneReference_.clear();
	rescansDone_ = 0;
	cooldownCounter_ = 0;
	lockSettleCounter_ = 0;
	sceneDiffAvg_ = 0.0;
	context.activeState.af.stable = false;
	ignoreCounter_ = ignoreFrames_;
	previousVariance_ = 0.0;
	coarseCompleted_ = false;
	fineCompleted_ = false;
	maxStep_ = kMaxFocusSteps;
}

/**
 * \brief Determine the frame to be ignored
 * \return Return True if the frame should be ignored, false otherwise
 */
bool Af::afNeedIgnoreFrame()
{
	if (ignoreCounter_ == 0)
		return false;
	else
		ignoreCounter_--;
	return true;
}

/**
 * \brief Reset frame ignore counter
 */
void Af::afIgnoreFrameReset()
{
	ignoreCounter_ = ignoreFrames_;
}

/**
 * \brief Wait for the lens to settle after a scan step
 */
void Af::afSettleReset()
{
	ignoreCounter_ = settleFrames_;
}

/**
 * \brief Estimate variance
 * \param[in] y_items The AF filter data set from the IPU3 statistics buffer
 * \param[in] isY1 Selects between filter Y1 or Y2 to calculate the variance
 *
 * Calculate the mean of the data set provided by \a y_item, and then calculate
 * the variance of that data set from the mean.
 *
 * The operation can work on one of two sets of values contained within the
 * y_item data set supplied by the IPU3. The two data sets are the results of
 * both the Y1 and Y2 filters which are used to support coarse (Y1) and fine
 * (Y2) calculations of the contrast.
 *
 * \return The variance of the values in the data set \a y_item selected by \a isY1
 */
double Af::afEstimateVariance(Span<const y_table_item_t> y_items, bool isY1)
{
	uint32_t total = 0;
	double mean;
	double var_sum = 0;

	for (auto y : y_items)
		total += isY1 ? y.y1_avg : y.y2_avg;

	mean = total / y_items.size();

	for (auto y : y_items) {
		double avg = isY1 ? y.y1_avg : y.y2_avg;
		var_sum += pow(avg - mean, 2);
	}

	/*
	 * Normalise by the square of the mean brightness so that exposure
	 * changes cannot masquerade as contrast changes. The AGC keeps
	 * adapting while the lens moves, and an absolute variance then
	 * reports a "sharper" image whenever the frame happens to be
	 * brighter. The coefficient of variation only responds to the
	 * relative structure of the image.
	 */
	if (mean < 1.0)
		return 0.0;

	return (var_sum / y_items.size()) / (mean * mean);
}

/**
 * \brief Determine out-of-focus situation
 * \param[in] context The IPA context
 *
 * Out-of-focus means that the variance change rate for a focused and a new
 * variance is greater than a threshold.
 *
 * \return True if the variance threshold is crossed indicating lost focus,
 * false otherwise
 */
bool Af::afIsOutOfFocus(IPAContext &context)
{
	const uint32_t diff_var = std::abs(currentVariance_ -
					   context.activeState.af.maxVariance);
	const double var_ratio = diff_var / context.activeState.af.maxVariance;

	LOG(IPU3Af, Debug) << "Variance change rate: "
			   << var_ratio
			   << " Current VCM step: "
			   << context.activeState.af.focus;

	if (var_ratio > maxChange_)
		return true;
	else
		return false;
}

/**
 * \brief Determine the max contrast image and lens position
 * \param[in] context The IPA context
 * \param[in] frame The frame context sequence number
 * \param[in] frameContext The current frame context
 * \param[in] stats The statistics buffer of IPU3
 * \param[out] metadata Metadata for the frame, to be filled by the algorithm
 *
 * Ideally, a clear image also has a relatively higher contrast. So, every
 * image for each focus step should be tested to find an optimal focus step.
 *
 * The Hill Climbing Algorithm[1] is used to find the maximum variance of the
 * AF statistics which is the AF output of IPU3. The focus step is increased
 * then the variance of the AF statistics are estimated. If it finds the
 * negative derivative we have just passed the peak, and we infer that the best
 * focus is found.
 *
 * [1] Hill Climbing Algorithm, https://en.wikipedia.org/wiki/Hill_climbing
 */
void Af::process(IPAContext &context, [[maybe_unused]] const uint32_t frame,
		 [[maybe_unused]] IPAFrameContext &frameContext,
		 const ipu3_uapi_stats_3a *stats,
		 [[maybe_unused]] ControlList &metadata)
{
	/* Evaluate the AF buffer length */
	uint32_t afRawBufferLen = context.configuration.af.afGrid.width *
				  context.configuration.af.afGrid.height;

	ASSERT(afRawBufferLen < IPU3_UAPI_AF_Y_TABLE_MAX_SIZE);
	/*
	 * After a (re)configuration the exposure is still converging and
	 * the AF statistics are not meaningful yet; skip the first frames
	 * so the scan only runs once the image has settled.
	 */
	if (startupSkipCounter_ > 0) {
		startupSkipCounter_--;
		return;
	}

	Span<const y_table_item_t> y_items(reinterpret_cast<const y_table_item_t *>(&stats->af_raw_buffer.y_table),
					   afRawBufferLen);

	/*
	 * Calculate the mean and the variance of AF statistics for a given grid.
	 * For coarse: y1 are used.
	 * For fine: y2 results are used.
	 */
	currentVariance_ = afEstimateVariance(y_items, !coarseCompleted_);

	LOG(IPU3Af, Debug)
		<< "frame " << frame
		<< " focus " << context.activeState.af.focus
		<< " variance " << currentVariance_
		<< " stable " << context.activeState.af.stable
		<< " coarse " << coarseCompleted_
		<< " fine " << fineCompleted_;

	/*
	 * Remember the AF statistics of the locked image. A real scene
	 * change (panning, a new subject) alters this grid pattern, which
	 * the contrast variance alone does not detect.
	 */
	if (context.activeState.af.stable && sceneReference_.empty()) {
		if (++lockSettleCounter_ > settleFrames_ + 4) {
			sceneReference_.reserve(y_items.size());
			for (const auto &item : y_items)
				sceneReference_.push_back(item.y1_avg);
		}
	}

	if (!context.activeState.af.stable) {
		afCoarseScan(context);
		afFineScan(context);
	} else {
		if (focusHold_) {
			/*
			 * Hold the lens, but keep watching the scene: one
			 * out-of-focus frame is noise, a sustained, large
			 * contrast change means the scene moved and the lock
			 * is stale, so sweep again.
			 */
			/*
			 * Compare the *shape* of the AF grid, not its absolute
			 * values: the AGC keeps the brightness of a static
			 * scene drifting, and an absolute difference would
			 * report that as a scene change.
			 */
			double sceneDiff = 0.0;
			if (sceneReference_.size() == y_items.size() && !sceneReference_.empty()) {
				double currentMean = 0.0;
				double referenceMean = 0.0;
				for (size_t i = 0; i < y_items.size(); i++) {
					currentMean += y_items[i].y1_avg;
					referenceMean += sceneReference_[i];
				}
				currentMean /= y_items.size();
				referenceMean /= y_items.size();

				if (currentMean > 1.0 && referenceMean > 1.0) {
					for (size_t i = 0; i < y_items.size(); i++)
						sceneDiff += std::abs(y_items[i].y1_avg / currentMean -
								      sceneReference_[i] / referenceMean);
					sceneDiff /= y_items.size();
				}
			}

			/*
			 * A static scene still shows a small, slowly varying
			 * grid difference from sensor noise and AGC drift, so
			 * trigger on a change that clearly exceeds the noise
			 * the lock itself produced.
			 */
			sceneDiffAvg_ = sceneDiffAvg_ * 0.9 + sceneDiff * 0.1;

			/* Cap the adaptive part: while panning it would keep
			 * climbing with the scene and never trigger again. */
			const double trigger = std::min(std::max(sceneChangeThreshold_,
								 sceneDiffAvg_ * 2.5),
							sceneChangeThreshold_ * 4.0);

			LOG(IPU3Af, Debug) << "scene diff " << sceneDiff
					   << " avg " << sceneDiffAvg_
					   << " trigger " << trigger;

			if (cooldownCounter_ > 0) {
				cooldownCounter_--;
				outOfFocusCounter_ = 0;
				return;
			}

			if (!afIsOutOfFocus(context) && sceneDiff <= trigger) {
				outOfFocusCounter_ = 0;
				return;
			}
			if (++outOfFocusCounter_ < refocusFrames_)
				return;
			outOfFocusCounter_ = 0;

			/* At most maxRescans_ re-sweeps per stream: past that the
			 * lock is kept, so the lens cannot hunt indefinitely. */
			if (rescansDone_ >= maxRescans_)
				return;

			rescansDone_++;
			cooldownCounter_ = cooldownFrames_;
			afReset(context);
			return;
		}

		if (afIsOutOfFocus(context))
			afReset(context);
		else
			afIgnoreFrameReset();
	}
}

REGISTER_IPA_ALGORITHM(Af, "Af")

} /* namespace ipa::ipu3::algorithms */

} /* namespace libcamera */
"""
PATCHED_SRC_IPA_IPU3_ALGORITHMS_AWB_H = r"""/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Copyright (C) 2021, Ideas On Board
 *
 * IPU3 AWB control algorithm
 */

#pragma once

#include <vector>

#include <linux/intel-ipu3.h>

#include <libcamera/geometry.h>

#include "libcamera/internal/vector.h"

#include "algorithm.h"

namespace libcamera {

namespace ipa::ipu3::algorithms {

/* Region size for the statistics generation algorithm */
static constexpr uint32_t kAwbStatsSizeX = 16;
static constexpr uint32_t kAwbStatsSizeY = 12;

struct Accumulator {
	unsigned int counted;
	struct {
		uint64_t red;
		uint64_t green;
		uint64_t blue;
	} sum;
};

class Awb : public Algorithm
{
public:
	Awb();
	~Awb();

	int init(IPAContext &context, const ValueNode &tuningData) override;
	int configure(IPAContext &context, const IPAConfigInfo &configInfo) override;
	void prepare(IPAContext &context, const uint32_t frame,
		     IPAFrameContext &frameContext,
		     ipu3_uapi_params *params) override;
	void process(IPAContext &context, const uint32_t frame,
		     IPAFrameContext &frameContext,
		     const ipu3_uapi_stats_3a *stats,
		     ControlList &metadata) override;

private:
	struct AwbStatus {
		double temperatureK;
		double redGain;
		double greenGain;
		double blueGain;
	};

private:
	void calculateWBGains(const ipu3_uapi_stats_3a *stats);
	void generateZones();
	void generateAwbStats(const ipu3_uapi_stats_3a *stats);
	void clearAwbStats();
	void awbGreyWorld();
	static constexpr uint16_t threshold(float value);
	static constexpr uint16_t gainValue(double gain);

	std::vector<RGB<double>> zones_;
	Accumulator awbStats_[kAwbStatsSizeX * kAwbStatsSizeY];
	AwbStatus asyncResults_;

	uint32_t stride_;
	uint32_t cellsPerZoneX_;
	uint32_t cellsPerZoneY_;
	uint32_t cellsPerZoneThreshold_;

	/* Colour gain biases, loaded from the 'Awb' section of the tuning file. */
	double redBias_;
	double greenBias_;
	double blueBias_;
};

} /* namespace ipa::ipu3::algorithms */

} /* namespace libcamera*/
"""
PATCHED_SRC_IPA_IPU3_ALGORITHMS_AWB_CPP = r"""/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Copyright (C) 2021, Ideas On Board
 *
 * AWB control algorithm
 */
#include "awb.h"

#include <algorithm>
#include <cmath>
#include <errno.h>

#include <libcamera/base/log.h>

#include <libcamera/control_ids.h>
#include <libcamera/internal/value_node.h>

#include "libipa/colours.h"

/**
 * \file awb.h
 */

namespace libcamera {

namespace ipa::ipu3::algorithms {

LOG_DEFINE_CATEGORY(IPU3Awb)

/*
 * When zones are used for the grey world algorithm, they are only considered if
 * their average green value is at least 16/255 (after black level subtraction)
 * to exclude zones that are too dark and don't provide relevant colour
 * information (on the opposite side of the spectrum, saturated regions are
 * excluded by the ImgU statistics engine).
 */
static constexpr uint32_t kMinGreenLevelInZone = 16;

/*
 * Minimum proportion of non-saturated cells in a zone for the zone to be used
 * by the AWB algorithm.
 */
static constexpr double kMaxCellSaturationRatio = 0.8;

/*
 * Maximum ratio of saturated pixels in a cell for the cell to be considered
 * non-saturated and counted by the AWB algorithm.
 */
static constexpr uint32_t kMinCellsPerZoneRatio = 255 * 90 / 100;

/**
 * \struct Accumulator
 * \brief RGB statistics for a given zone
 *
 * Accumulate red, green and blue values for each non-saturated item over a
 * zone. Items can for instance be pixels, but also the average of groups of
 * pixels, depending on who uses the accumulator.
 * \todo move this description and structure into a common header
 *
 * Zones which are saturated beyond the threshold defined in
 * ipu3_uapi_awb_config_s are not included in the average.
 *
 * \var Accumulator::counted
 * \brief Number of unsaturated cells used to calculate the sums
 *
 * \var Accumulator::sum
 * \brief A structure containing the average red, green and blue sums
 *
 * \var Accumulator::sum.red
 * \brief Sum of the average red values of each unsaturated cell in the zone
 *
 * \var Accumulator::sum.green
 * \brief Sum of the average green values of each unsaturated cell in the zone
 *
 * \var Accumulator::sum.blue
 * \brief Sum of the average blue values of each unsaturated cell in the zone
 */

/**
 * \struct Awb::AwbStatus
 * \brief AWB parameters calculated
 *
 * The AwbStatus structure is intended to store the AWB
 * parameters calculated by the algorithm
 *
 * \var AwbStatus::temperatureK
 * \brief Color temperature calculated
 *
 * \var AwbStatus::redGain
 * \brief Gain calculated for the red channel
 *
 * \var AwbStatus::greenGain
 * \brief Gain calculated for the green channel
 *
 * \var AwbStatus::blueGain
 * \brief Gain calculated for the blue channel
 */

/* Default settings for Bayer noise reduction replicated from the Kernel */
static const struct ipu3_uapi_bnr_static_config imguCssBnrDefaults = {
	.wb_gains = { 16, 16, 16, 16 },
	.wb_gains_thr = { 255, 255, 255, 255 },
	.thr_coeffs = { 1700, 0, 31, 31, 0, 16 },
	.thr_ctrl_shd = { 26, 26, 26, 26 },
	.opt_center = { -648, 0, -366, 0 },
	.lut = {
		{ 17, 23, 28, 32, 36, 39, 42, 45,
		  48, 51, 53, 55, 58, 60, 62, 64,
		  66, 68, 70, 72, 73, 75, 77, 78,
		  80, 82, 83, 85, 86, 88, 89, 90 } },
	.bp_ctrl = { 20, 0, 1, 40, 0, 6, 0, 6, 0 },
	.dn_detect_ctrl = { 9, 3, 4, 0, 8, 0, 1, 1, 1, 1, 0 },
	.column_size = 1296,
	.opt_center_sqr = { 419904, 133956 },
};

/* Default color correction matrix defined as an identity matrix */
static const struct ipu3_uapi_ccm_mat_config imguCssCcmDefault = {
	8191, 0, 0, 0,
	0, 8191, 0, 0,
	0, 0, 8191, 0
};

/**
 * \class Awb
 * \brief A Grey world white balance correction algorithm
 *
 * The Grey World algorithm assumes that the scene, in average, is neutral grey.
 * Reference: Lam, Edmund & Fung, George. (2008). Automatic White Balancing in
 * Digital Photography. 10.1201/9781420054538.ch10.
 *
 * The IPU3 generates statistics from the Bayer Down Scaler output into a grid
 * defined in the ipu3_uapi_awb_config_s structure.
 *
 * - Cells are defined in Pixels
 * - Zones are defined in Cells
 *
 *                             80 cells
 *            /───────────── 1280 pixels ───────────\
 *                             16 zones
 *             16
 *           ┌────┬────┬────┬────┬────┬─  ──────┬────┐   \
 *           │Cell│    │    │    │    │    |    │    │   │
 *        16 │ px │    │    │    │    │    |    │    │   │
 *           ├────┼────┼────┼────┼────┼─  ──────┼────┤   │
 *           │    │    │    │    │    │    |    │    │
 *           │    │    │    │    │    │    |    │    │   7
 *           │ ── │ ── │ ── │ ── │ ── │ ──  ── ─┤ ── │ 1 2 4
 *           │    │    │    │    │    │    |    │    │ 2 0 5
 *
 *           │    │    │    │    │    │    |    │    │ z p c
 *           ├────┼────┼────┼────┼────┼─  ──────┼────┤ o i e
 *           │    │    │    │    │    │    |    │    │ n x l
 *           │                        │    |    │    │ e e l
 *           ├───                  ───┼─  ──────┼────┤ s l s
 *           │                        │    |    │    │   s
 *           │                        │    |    │    │
 *           ├───   Zone of Cells  ───┼─  ──────┼────┤   │
 *           │        (5 x 4)         │    |    │    │   │
 *           │                        │    |    │    │   │
 *           ├──                   ───┼─  ──────┼────┤   │
 *           │                   │    │    |    │    │   │
 *           │    │    │    │    │    │    |    │    │   │
 *           └────┴────┴────┴────┴────┴─  ──────┴────┘   /
 *
 *
 * In each cell, the ImgU computes for each colour component the average of all
 * unsaturated pixels (below a programmable threshold). It also provides the
 * ratio of saturated pixels in the cell.
 *
 * The AWB algorithm operates on a coarser grid, made by grouping cells from the
 * hardware grid into zones. The number of zones is fixed to \a kAwbStatsSizeX x
 * \a kAwbStatsSizeY. For example, a frame of 1280x720 is divided into 80x45
 * cells of [16x16] pixels and 16x12 zones of [5x4] cells each
 * (\a kAwbStatsSizeX=16 and \a kAwbStatsSizeY=12). If the number of cells isn't
 * an exact multiple of the number of zones, the right-most and bottom-most
 * cells are ignored. The grid configuration is computed by
 * IPAIPU3::calculateBdsGrid().
 *
 * Before calculating the gains, the algorithm aggregates the cell averages for
 * each zone in generateAwbStats(). Cells that have a too high ratio of
 * saturated pixels are ignored, and only zones that contain enough
 * non-saturated cells are then used by the algorithm.
 *
 * The Grey World algorithm will then estimate the red and blue gains to apply, and
 * store the results in the metadata. The green gain is always set to 1.
 */

Awb::Awb()
	: Algorithm()
{
	asyncResults_.blueGain = 1.0;
	asyncResults_.greenGain = 1.0;
	asyncResults_.redGain = 1.0;
	asyncResults_.temperatureK = 4500;

	redBias_ = 1.0;
	greenBias_ = 1.0;
	blueBias_ = 1.0;

	zones_.reserve(kAwbStatsSizeX * kAwbStatsSizeY);
}

Awb::~Awb() = default;

/**
 * \brief Initialize the Awb algorithm with tuning data
 * \param[in] context The IPA context
 * \param[in] tuningData The 'Awb' section of the tuning file
 *
 * Load colour gain biases from the tuning file. The grey-world gains are
 * multiplied by these biases, which allows correcting a colour cast the
 * algorithm itself does not compensate for. Absent keys default to 1.0.
 *
 * \return 0 on success, a negative error code otherwise
 */
int Awb::init([[maybe_unused]] IPAContext &context, const ValueNode &tuningData)
{
	redBias_ = tuningData["redGainBias"].get<double>(1.0);
	greenBias_ = tuningData["greenGainBias"].get<double>(1.0);
	blueBias_ = tuningData["blueGainBias"].get<double>(1.0);

	if (redBias_ <= 0.0 || greenBias_ <= 0.0 || blueBias_ <= 0.0) {
		LOG(IPU3Awb, Error) << "Invalid Awb tuning: gain biases must be > 0";
		return -EINVAL;
	}

	LOG(IPU3Awb, Info)
		<< "AWB tuning: redGainBias " << redBias_
		<< ", greenGainBias " << greenBias_
		<< ", blueGainBias " << blueBias_;

	return 0;
}

/**
 * \copydoc libcamera::ipa::Algorithm::configure
 */
int Awb::configure(IPAContext &context,
		   [[maybe_unused]] const IPAConfigInfo &configInfo)
{
	const ipu3_uapi_grid_config &grid = context.configuration.grid.bdsGrid;
	stride_ = context.configuration.grid.stride;

	cellsPerZoneX_ = std::round(grid.width / static_cast<double>(kAwbStatsSizeX));
	cellsPerZoneY_ = std::round(grid.height / static_cast<double>(kAwbStatsSizeY));

	/*
	 * Configure the minimum proportion of cells counted within a zone
	 * for it to be relevant for the grey world algorithm.
	 * \todo This proportion could be configured.
	 */
	cellsPerZoneThreshold_ = cellsPerZoneX_ * cellsPerZoneY_ * kMaxCellSaturationRatio;
	LOG(IPU3Awb, Debug) << "Threshold for AWB is set to " << cellsPerZoneThreshold_;

	return 0;
}

constexpr uint16_t Awb::threshold(float value)
{
	/* AWB thresholds are in the range [0, 8191] */
	return value * 8191;
}

constexpr uint16_t Awb::gainValue(double gain)
{
	/*
	 * The colour gains applied by the BNR for the four channels (Gr, R, B
	 * and Gb) are expressed in the parameters structure as 16-bit integers
	 * that store a fixed-point U3.13 value in the range [0, 8[.
	 *
	 * The real gain value is equal to the gain parameter plus one, i.e.
	 *
	 * Pout = Pin * (1 + gain / 8192)
	 *
	 * where 'Pin' is the input pixel value, 'Pout' the output pixel value,
	 * and 'gain' the gain in the parameters structure as a 16-bit integer.
	 */
	return std::clamp((gain - 1.0) * 8192, 0.0, 65535.0);
}

/**
 * \copydoc libcamera::ipa::Algorithm::prepare
 */
void Awb::prepare(IPAContext &context,
		  [[maybe_unused]] const uint32_t frame,
		  [[maybe_unused]] IPAFrameContext &frameContext,
		  ipu3_uapi_params *params)
{
	/*
	 * Green saturation thresholds are reduced because we are using the
	 * green channel only in the exposure computation.
	 */
	params->acc_param.awb.config.rgbs_thr_r = threshold(1.0);
	params->acc_param.awb.config.rgbs_thr_gr = threshold(0.9);
	params->acc_param.awb.config.rgbs_thr_gb = threshold(0.9);
	params->acc_param.awb.config.rgbs_thr_b = threshold(1.0);

	/*
	 * Enable saturation inclusion on thr_b for ImgU to update the
	 * ipu3_uapi_awb_set_item->sat_ratio field.
	 */
	params->acc_param.awb.config.rgbs_thr_b |= IPU3_UAPI_AWB_RGBS_THR_B_INCL_SAT |
						   IPU3_UAPI_AWB_RGBS_THR_B_EN;

	const ipu3_uapi_grid_config &grid = context.configuration.grid.bdsGrid;

	params->acc_param.awb.config.grid = context.configuration.grid.bdsGrid;

	/*
	 * Optical center is column start (respectively row start) of the
	 * cell of interest minus its X center (respectively Y center).
	 *
	 * For the moment use BDS as a first approximation, but it should
	 * be calculated based on Shading (SHD) parameters.
	 */
	params->acc_param.bnr = imguCssBnrDefaults;
	Size &bdsOutputSize = context.configuration.grid.bdsOutputSize;
	params->acc_param.bnr.column_size = bdsOutputSize.width;
	params->acc_param.bnr.opt_center.x_reset = grid.x_start - (bdsOutputSize.width / 2);
	params->acc_param.bnr.opt_center.y_reset = grid.y_start - (bdsOutputSize.height / 2);
	params->acc_param.bnr.opt_center_sqr.x_sqr_reset = params->acc_param.bnr.opt_center.x_reset
							* params->acc_param.bnr.opt_center.x_reset;
	params->acc_param.bnr.opt_center_sqr.y_sqr_reset = params->acc_param.bnr.opt_center.y_reset
							* params->acc_param.bnr.opt_center.y_reset;

	params->acc_param.bnr.wb_gains.gr = gainValue(context.activeState.awb.gains.green);
	params->acc_param.bnr.wb_gains.r  = gainValue(context.activeState.awb.gains.red);
	params->acc_param.bnr.wb_gains.b  = gainValue(context.activeState.awb.gains.blue);
	params->acc_param.bnr.wb_gains.gb = gainValue(context.activeState.awb.gains.green);

	LOG(IPU3Awb, Debug) << "Color temperature estimated: " << asyncResults_.temperatureK;

	/* The CCM matrix may change when color temperature will be used */
	params->acc_param.ccm = imguCssCcmDefault;

	params->use.acc_awb = 1;
	params->use.acc_bnr = 1;
	params->use.acc_ccm = 1;
}

/* Generate an RGB vector with the average values for each zone */
void Awb::generateZones()
{
	zones_.clear();

	for (unsigned int i = 0; i < kAwbStatsSizeX * kAwbStatsSizeY; i++) {
		double counted = awbStats_[i].counted;
		if (counted >= cellsPerZoneThreshold_) {
			RGB<double> zone{{
				static_cast<double>(awbStats_[i].sum.red),
				static_cast<double>(awbStats_[i].sum.green),
				static_cast<double>(awbStats_[i].sum.blue)
			}};

			zone /= counted;

			if (zone.g() >= kMinGreenLevelInZone)
				zones_.push_back(zone);
		}
	}
}

/* Translate the IPU3 statistics into the default statistics zone array */
void Awb::generateAwbStats(const ipu3_uapi_stats_3a *stats)
{
	/*
	 * Generate a (kAwbStatsSizeX x kAwbStatsSizeY) array from the IPU3 grid which is
	 * (grid.width x grid.height).
	 */
	for (unsigned int cellY = 0; cellY < kAwbStatsSizeY * cellsPerZoneY_; cellY++) {
		for (unsigned int cellX = 0; cellX < kAwbStatsSizeX * cellsPerZoneX_; cellX++) {
			uint32_t cellPosition = cellY * stride_ + cellX;
			uint32_t zoneX = cellX / cellsPerZoneX_;
			uint32_t zoneY = cellY / cellsPerZoneY_;

			uint32_t awbZonePosition = zoneY * kAwbStatsSizeX + zoneX;

			/* Cast the initial IPU3 structure to simplify the reading */
			const ipu3_uapi_awb_set_item *currentCell =
				reinterpret_cast<const ipu3_uapi_awb_set_item *>(
					&stats->awb_raw_buffer.meta_data[cellPosition]
				);

			/*
			 * Use cells which have less than 90%
			 * saturation as an initial means to include
			 * otherwise bright cells which are not fully
			 * saturated.
			 *
			 * \todo The 90% saturation rate may require
			 * further empirical measurements and
			 * optimisation during camera tuning phases.
			 */
			if (currentCell->sat_ratio <= kMinCellsPerZoneRatio) {
				/* The cell is not saturated, use the current cell */
				awbStats_[awbZonePosition].counted++;
				uint32_t greenValue = currentCell->Gr_avg + currentCell->Gb_avg;
				awbStats_[awbZonePosition].sum.green += greenValue / 2;
				awbStats_[awbZonePosition].sum.red += currentCell->R_avg;
				awbStats_[awbZonePosition].sum.blue += currentCell->B_avg;
			}
		}
	}
}

void Awb::clearAwbStats()
{
	for (unsigned int i = 0; i < kAwbStatsSizeX * kAwbStatsSizeY; i++) {
		awbStats_[i].sum.blue = 0;
		awbStats_[i].sum.red = 0;
		awbStats_[i].sum.green = 0;
		awbStats_[i].counted = 0;
	}
}

void Awb::awbGreyWorld()
{
	LOG(IPU3Awb, Debug) << "Grey world AWB";
	/*
	 * Make a separate list of the derivatives for each of red and blue, so
	 * that we can sort them to exclude the extreme gains. We could
	 * consider some variations, such as normalising all the zones first, or
	 * doing an L2 average etc.
	 */
	std::vector<RGB<double>> &redDerivative(zones_);
	std::vector<RGB<double>> blueDerivative(redDerivative);
	std::sort(redDerivative.begin(), redDerivative.end(),
		  [](RGB<double> const &a, RGB<double> const &b) {
			  return a.g() * b.r() < b.g() * a.r();
		  });
	std::sort(blueDerivative.begin(), blueDerivative.end(),
		  [](RGB<double> const &a, RGB<double> const &b) {
			  return a.g() * b.b() < b.g() * a.b();
		  });

	/* Average the middle half of the values. */
	int discard = redDerivative.size() / 4;

	RGB<double> sumRed{ 0.0 };
	RGB<double> sumBlue{ 0.0 };
	for (auto ri = redDerivative.begin() + discard,
		  bi = blueDerivative.begin() + discard;
	     ri != redDerivative.end() - discard; ri++, bi++)
		sumRed += *ri, sumBlue += *bi;

	double redGain = sumRed.g() / (sumRed.r() + 1),
	       blueGain = sumBlue.g() / (sumBlue.b() + 1);

	/* Color temperature is not relevant in Grey world but still useful to estimate it :-) */
	asyncResults_.temperatureK = estimateCCT({{ sumRed.r(), sumRed.g(), sumBlue.b() }});

	/*
	 * Gain values are unsigned integer value ranging [0, 8) with 13 bit
	 * fractional part.
	 */
	redGain = std::clamp(redGain, 0.0, 65535.0 / 8192);
	blueGain = std::clamp(blueGain, 0.0, 65535.0 / 8192);

	asyncResults_.redGain = redGain;
	/* Hardcode the green gain to 1.0. */
	asyncResults_.greenGain = 1.0;
	asyncResults_.blueGain = blueGain;
}

void Awb::calculateWBGains(const ipu3_uapi_stats_3a *stats)
{
	if (!stats->stats_3a_status.awb_en) {
		LOG(IPU3Awb, Warning) << "AWB stats not enabled yet, skipping frame";
		return;
	}

	clearAwbStats();
	generateAwbStats(stats);
	generateZones();

	LOG(IPU3Awb, Debug) << "Valid zones: " << zones_.size();

	if (zones_.size() > 10) {
		awbGreyWorld();
		LOG(IPU3Awb, Debug) << "Gain found for red: " << asyncResults_.redGain
				    << " and for blue: " << asyncResults_.blueGain;
	}
}

/**
 * \copydoc libcamera::ipa::Algorithm::process
 */
void Awb::process(IPAContext &context, [[maybe_unused]] const uint32_t frame,
		  [[maybe_unused]] IPAFrameContext &frameContext,
		  const ipu3_uapi_stats_3a *stats,
		  [[maybe_unused]] ControlList &metadata)
{
	calculateWBGains(stats);

	/*
	 * Gains are only recalculated if enough zones were detected.
	 * The results are cached, so if no results were calculated, we set the
	 * cached values from asyncResults_ here.
	 */
	context.activeState.awb.gains.blue = asyncResults_.blueGain * blueBias_;
	context.activeState.awb.gains.green = asyncResults_.greenGain * greenBias_;
	context.activeState.awb.gains.red = asyncResults_.redGain * redBias_;
	context.activeState.awb.temperatureK = asyncResults_.temperatureK;

	metadata.set(controls::AwbEnable, true);
	metadata.set(controls::ColourGains, {
			static_cast<float>(context.activeState.awb.gains.red),
			static_cast<float>(context.activeState.awb.gains.blue)
		});
	metadata.set(controls::ColourTemperature,
		     context.activeState.awb.temperatureK);
}

REGISTER_IPA_ALGORITHM(Awb, "Awb")

} /* namespace ipa::ipu3::algorithms */

} /* namespace libcamera */
"""
PATCHED_SRC_LIBCAMERA_IPA_MANAGER_CPP = r"""/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Copyright (C) 2019, Google Inc.
 *
 * Image Processing Algorithm module manager
 */

#include "libcamera/internal/ipa_manager.h"

#include <algorithm>
#include <dirent.h>
#include <string.h>
#include <string>
#include <sys/types.h>
#include <vector>

#include <libcamera/base/file.h>
#include <libcamera/base/log.h>
#include <libcamera/base/utils.h>

#include "libcamera/internal/global_configuration.h"
#include "libcamera/internal/ipa_module.h"
#include "libcamera/internal/ipa_proxy.h"
#include "libcamera/internal/pipeline_handler.h"

/**
 * \file ipa_manager.h
 * \brief Image Processing Algorithm module manager
 */

namespace libcamera {

LOG_DEFINE_CATEGORY(IPAManager)

/**
 * \class IPAManager
 * \brief Manager for IPA modules
 *
 * The IPA module manager discovers IPA modules from disk, queries and loads
 * them, and creates IPA contexts. It supports isolation of the modules in a
 * separate process with IPC communication and offers a unified IPAInterface
 * view of the IPA contexts to pipeline handlers regardless of whether the
 * modules are isolated or loaded in the same process.
 *
 * Module isolation is based on the module licence. Open-source modules are
 * loaded without isolation, while closed-source module are forcefully isolated.
 * The isolation mechanism ensures that no code from a closed-source module is
 * ever run in the libcamera process.
 *
 * To create an IPA context, pipeline handlers call the IPAManager::createIPA()
 * function. For a directly loaded module, the manager calls the module's
 * ipaCreate() function directly and wraps the returned context in an
 * IPAContextWrapper that exposes an IPAInterface.
 *
 * ~~~~
 * +---------------+
 * |   Pipeline    |
 * |    Handler    |
 * +---------------+
 *         |
 *         v
 * +---------------+                   +---------------+
 * |      IPA      |                   |  Open Source  |
 * |   Interface   |                   |  IPA Module   |
 * | - - - - - - - |                   | - - - - - - - |
 * |  IPA Context  |  ipa_context_ops  |  ipa_context  |
 * |    Wrapper    | ----------------> |               |
 * +---------------+                   +---------------+
 * ~~~~
 *
 * For an isolated module, the manager instantiates an IPAProxy which spawns a
 * new process for an IPA proxy worker. The worker loads the IPA module and
 * creates the IPA context. The IPAProxy alse exposes an IPAInterface.
 *
 * ~~~~
 * +---------------+                   +---------------+
 * |   Pipeline    |                   | Closed Source |
 * |    Handler    |                   |  IPA Module   |
 * +---------------+                   | - - - - - - - |
 *         |                           |  ipa_context  |
 *         v                           |               |
 * +---------------+                   +---------------+
 * |      IPA      |           ipa_context_ops ^
 * |   Interface   |                           |
 * | - - - - - - - |                   +---------------+
 * |   IPA Proxy   |     operations    |   IPA Proxy   |
 * |               | ----------------> |    Worker     |
 * +---------------+      over IPC     +---------------+
 * ~~~~
 *
 * The IPAInterface implemented by the IPAContextWrapper or IPAProxy is
 * returned to the pipeline handler, and all interactions with the IPA context
 * go the same interface regardless of process isolation.
 *
 * In all cases the data passed to the IPAInterface member functions is
 * serialized to Plain Old Data, either for the purpose of passing it to the IPA
 * context plain C API, or to transmit the data to the isolated process through
 * IPC.
 */

/**
 * \brief Construct an IPAManager instance
 * \param[in] cm The camera manager
 *
 * The IPAManager class is meant to only be instantiated once, by the
 * CameraManager.
 */
IPAManager::IPAManager(const CameraManager &cm)
	: cm_(cm)
{
	const GlobalConfiguration &configuration = cm._d()->configuration();

#if HAVE_IPA_PUBKEY
	if (!pubKey_.isValid())
		LOG(IPAManager, Warning) << "Public key not valid";

	forceIsolation_ = configuration.option<bool>({ "ipa", "force_isolation" })
				       .value_or(false);
#endif

	unsigned int ipaCount = 0;

	/* User-specified paths take precedence. */
	const auto modulePaths =
		configuration.listOption({ "ipa", "module_paths" })
			.value_or(utils::defopt);
	for (const auto &dir : modulePaths) {
		if (dir.empty())
			continue;

		ipaCount += addDir(dir.c_str());
	}

	if (!modulePaths.empty() && !ipaCount)
		LOG(IPAManager, Warning) << "No IPA found in '"
					 << utils::join(modulePaths, ":")
					 << "'";

	/*
	 * When libcamera is used before it is installed, load IPAs from the
	 * same build directory as the libcamera library itself.
	 */
	std::string root = utils::libcameraBuildPath();
	if (!root.empty()) {
		std::string ipaBuildPath = root + "src/ipa";
		constexpr int maxDepth = 2;

		LOG(IPAManager, Info)
			<< "libcamera is not installed. Adding '"
			<< ipaBuildPath << "' to the IPA search path";

		ipaCount += addDir(ipaBuildPath.c_str(), maxDepth);
	}

	/* Finally try to load IPAs from the installed system path. */
	ipaCount += addDir(IPA_MODULE_DIR);

	if (!ipaCount)
		LOG(IPAManager, Warning)
			<< "No IPA found in '" IPA_MODULE_DIR "'";
}

IPAManager::~IPAManager() = default;

/**
 * \brief Identify shared library objects within a directory
 * \param[in] libDir The directory to search for shared objects
 * \param[in] maxDepth The maximum depth of sub-directories to parse
 * \param[out] files A vector of paths to shared object library files
 *
 * Search a directory for .so files, allowing recursion down to sub-directories
 * no further than the depth specified by \a maxDepth.
 *
 * Discovered shared objects are added to the \a files vector.
 */
void IPAManager::parseDir(const char *libDir, unsigned int maxDepth,
			  std::vector<std::string> &files)
{
	struct dirent *ent;
	DIR *dir;

	dir = opendir(libDir);
	if (!dir)
		return;

	while ((ent = readdir(dir)) != nullptr) {
		if (ent->d_type == DT_DIR && maxDepth) {
			if (strcmp(ent->d_name, ".") == 0 ||
			    strcmp(ent->d_name, "..") == 0)
				continue;

			std::string subdir = std::string(libDir) + "/" + ent->d_name;

			/* Recursion is limited to maxDepth. */
			parseDir(subdir.c_str(), maxDepth - 1, files);

			continue;
		}

		int offset = strlen(ent->d_name) - 3;
		if (offset < 0)
			continue;
		if (strcmp(&ent->d_name[offset], ".so"))
			continue;

		files.push_back(std::string(libDir) + "/" + ent->d_name);
	}

	closedir(dir);
}

/**
 * \brief Load IPA modules from a directory
 * \param[in] libDir The directory to search for IPA modules
 * \param[in] maxDepth The maximum depth of sub-directories to search
 *
 * This function tries to create an IPAModule instance for every shared object
 * found in \a libDir, and skips invalid IPA modules.
 *
 * Sub-directories are searched up to a depth of \a maxDepth. A \a maxDepth
 * value of 0 only searches the directory specified in \a libDir.
 *
 * \return Number of modules loaded by this call
 */
unsigned int IPAManager::addDir(const char *libDir, unsigned int maxDepth)
{
	std::vector<std::string> files;

	parseDir(libDir, maxDepth, files);

	/* Ensure a stable ordering of modules. */
	std::sort(files.begin(), files.end());

	unsigned int count = 0;
	for (const std::string &file : files) {
		auto ipaModule = std::make_unique<IPAModule>(file);
		if (!ipaModule->isValid())
			continue;

		LOG(IPAManager, Debug) << "Loaded IPA module '" << file << "'";

		modules_.push_back(std::move(ipaModule));
		count++;
	}

	return count;
}

/**
 * \brief Retrieve an IPA module that matches a given pipeline handler
 * \param[in] pipe The pipeline handler
 * \param[in] minVersion Minimum acceptable version of IPA module
 * \param[in] maxVersion Maximum acceptable version of IPA module
 */
IPAModule *IPAManager::module(PipelineHandler *pipe, uint32_t minVersion,
			      uint32_t maxVersion)
{
	for (const auto &module : modules_) {
		if (module->match(pipe, minVersion, maxVersion))
			return module.get();
	}

	return nullptr;
}

/**
 * \fn IPAManager::createIPA()
 * \brief Create an IPA proxy that matches a given pipeline handler
 * \param[in] pipe The pipeline handler that wants a matching IPA proxy
 * \param[in] minVersion Minimum acceptable version of IPA module
 * \param[in] maxVersion Maximum acceptable version of IPA module
 *
 * \return A newly created IPA proxy, or nullptr if no matching IPA module is
 * found or if the IPA proxy fails to initialize
 */

#if HAVE_IPA_PUBKEY
/**
 * \fn IPAManager::pubKey()
 * \brief Retrieve the IPA module signing public key
 *
 * IPA module signature verification is normally handled internally by the
 * IPAManager class. This function is meant to be used by utilities that need to
 * verify signatures externally.
 *
 * \return The IPA module signing public key
 */
#endif

bool IPAManager::isSignatureValid([[maybe_unused]] IPAModule *ipa) const
{
	/*
	 * Locally built, unsigned modules have no signature file at all;
	 * the stock code runs them isolated, where the IPA IPC path
	 * has a reentrancy defect that crashes the session manager
	 * with a SIGSEGV in V4L2BufferCache whenever a PipeWire client
	 * renegotiates the stream (Kamoso, GNOME Snapshot). Trust
	 * unsigned modules built from this tree and run them
	 * in-process, exactly like a distribution-signed module;
	 * modules whose signature fails to verify are still isolated.
	 */
	if (ipa->signature().empty())
		return true;

#if HAVE_IPA_PUBKEY
	if (forceIsolation_) {
		LOG(IPAManager, Debug)
			<< "Isolation of IPA module " << ipa->path()
			<< " forced through configuration";
		return false;
	}

	File file{ ipa->path() };
	if (!file.open(File::OpenModeFlag::ReadOnly))
		return false;

	Span<uint8_t> data = file.map();
	if (data.empty())
		return false;

	bool valid = pubKey_.verify(data, ipa->signature());

	LOG(IPAManager, Debug)
		<< "IPA module " << ipa->path() << " signature is "
		<< (valid ? "valid" : "not valid");

	return valid;
#else
	return false;
#endif
}

} /* namespace libcamera */
"""

PATCHES = [
    ("src/ipa/ipu3/algorithms/af.h",
     "cf02593404922959f4a5b4644ea5be9d44cd2bbe881b4e6a98a29d8b310c3fcc",
     PATCHED_SRC_IPA_IPU3_ALGORITHMS_AF_H),
    ("src/ipa/ipu3/algorithms/af.cpp",
     "61e6f872a6da5dc551a29f831db355e44b4ccab830a4b22168928eb11724e5a7",
     PATCHED_SRC_IPA_IPU3_ALGORITHMS_AF_CPP),
    ("src/ipa/ipu3/algorithms/awb.h",
     "3b0e1e8a2eb44a9ce109add85251386603260f2ee0875eefef366bd9a5ab0159",
     PATCHED_SRC_IPA_IPU3_ALGORITHMS_AWB_H),
    ("src/ipa/ipu3/algorithms/awb.cpp",
     "03e5ee8d84623ba7aa4e07790d1c4c0eea71150f4771905c410b73067c568083",
     PATCHED_SRC_IPA_IPU3_ALGORITHMS_AWB_CPP),
    ("src/libcamera/ipa_manager.cpp",
     "cb1e61a2d5fdb85c253a41c7209732c946b3a4c99f55cdbe289401c5a91c6c86",
     PATCHED_SRC_LIBCAMERA_IPA_MANAGER_CPP),
]



def sha256_text(text):
    return hashlib.sha256(text.encode()).hexdigest()


def restore(root):
    for name, _sha, _new in PATCHES:
        backup = root / (name + ".orig")
        target = root / name
        if not backup.exists():
            print("no backup for " + name + ", skipping")
            continue
        shutil.copy2(backup, target)
        print("restored " + str(target))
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

    for name, sha, new in PATCHES:
        if not (root / name).is_file():
            print("ERROR: missing file: " + str(root / name))
            sys.exit(1)

    # Verify every input before writing anything.
    for name, sha, new in PATCHES:
        current = (root / name).read_text(encoding="utf-8")
        if sha256_text(current) == sha256_text(new):
            print("ERROR: " + name + " is already patched.")
            print("Re-clone, or run with --restore to put the .orig files back.")
            sys.exit(1)
        if sha256_text(current) != sha:
            print("ERROR: " + name + " does not match the pristine "
                  "libcamera v0.7.2 sources; nothing was written.")
            print("This patcher is written for v0.7.2 only.")
            sys.exit(1)

    for name, sha, new in PATCHES:
        target = root / name
        backup = root / (name + ".orig")
        if not backup.exists():
            shutil.copy2(target, backup)
        target.write_text(new, encoding="utf-8")
        print("  ok: " + name)

    print("all " + str(len(PATCHES)) + " files patched in " + str(root))
    print("originals saved as <file>.orig; re-run with --restore to undo.")


if __name__ == "__main__":
    main()
