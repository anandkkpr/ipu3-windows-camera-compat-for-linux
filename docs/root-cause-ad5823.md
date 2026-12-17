# Why an unbound AF voice coil made libcamera see no cameras

This documents the second, sneakier of the two problems on this machine.
Even with the PMIC fully working and both sensors identifying and binding,
`cam --list` reported an empty list. The root cause is a v4l2-async
dependency chain through the rear camera's *autofocus voice coil*.

## Symptom

After a clean boot:

- Both sensors bound to their drivers (`ov5693`, `ov5670`) and probed
  successfully (chip ID verified).
- The cio2 bridge had "Connected 2 cameras".
- `media-ctl -p` on the cio2 media device showed both sensor entities but
  with **zero links** to the CSI-2 receivers, and neither sensor had a
  `/dev/v4l-subdev*` node.
- `cam --list`: "Available cameras:" and nothing.

## Mechanism

1. The kernel's ipu-bridge instantiates an i2c client for the rear
   module's voice coil (AD5823, 0x0c, type from its supported-VCM list)
   and records it as the sensor's `lens-focus` firmware reference.
2. The ov5693 driver registers with
   `v4l2_async_register_subdev_sensor()`, which parses `lens-focus` and
   registers a **sub-notifier** waiting for the VCM subdevice.
3. v4l2-async organizes notifiers as a tree: the cio2's notifier only runs
   its `.complete()` callback when the whole subtree below it is bound.
4. The kernel has **no ad5823 driver at all**, so the VCM connection never
   binds, the sensor's sub-notifier never completes, and therefore
   `cio2_notifier_complete()` never runs.
5. `cio2_notifier_complete()` is exactly what creates the sensor->CSI2
   media links (`v4l2_create_fwnode_links_to_pad()`) and registers the
   subdev nodes (`v4l2_device_register_subdev_nodes()`).
6. libcamera's IPU3 pipeline handler walks sensor->CSI2->CIO2 in the media
   graph; with no enabled links there is nothing to match, hence no
   cameras. Silently, with no errors in dmesg.

## Fix

`src/ad5823.c`: a minimal but functional AD5823 VCM driver (i2c id
"ad5823", V4L2_CID_FOCUS_ABSOLUTE 0..1023, AD5823 register protocol: 8-bit
registers, 10-bit DAC code split across VCM_CODE_MSB (code[9:2]) and
VCM_CODE_LSB (code[1:0]<<6); writing the LSB register updates the output).
Modeled on the in-tree dw9714 driver so it uses the same async
registration path. Binding it completes the v4l2-async tree and the whole
pipeline comes up: links, subdev nodes, and two cameras in libcamera.

## Notes for anyone debugging similar "sensors bound but no cameras" states

- Sensor entities present in the bridge's media graph without links, and
  missing sensor subdev nodes, mean the notifier `.complete()` never ran.
- Check the journal for "Instantiated <type> VCM" (ipu-bridge) and verify
  a driver actually bound to that i2c client.
- `media-ctl` can only *toggle existing* links; it cannot create links the
  kernel never made (it fails to parse with EINVAL). Don't try to fix the
  graph by hand.
- The ipu-bridge supports VCM types (ad5823, dw9714, ad5816, dw9719,
  dw9718, dw9806b, wv517s, lc898122xa, lc898212axb) but the kernel tree
  only contains drivers for some of them; machines with an unsupported
  type hit exactly this failure.
