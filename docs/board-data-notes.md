# Miix 700 (80QL) TPS68470 board data: measurements and notes

All values below were measured on a physical Lenovo Miix 700-12ISK (80QL,
`LENOVO` / `80QL` DMI) by driving the TPS68470 PMIC directly from userspace
i2c and observing which camera i2c devices started acknowledging. The board
data in `patch/patch-board-data.py` encodes exactly this wiring.

## I2C topology

| Device | HID | Address | Bus |
|---|---|---|---|
| TPS68470 PMIC (INT3472) | INT3472 | 0x4D | i2c-2 |
| Rear camera OV5693 | INT33BE (CAM1) | 0x10 | i2c-2 |
| Rear AF voice coil AD5823 | (instantiated by ipu-bridge) | 0x0C | i2c-2 |
| Front camera OV5670 | INT3479 (CAM2) | 0x36 | i2c-3 |

The platform is `DESIGNED_FOR_WINDOWS` (CLDB type 2): sensor power wiring
lives in this out-of-tree board data instead of ACPI/DT.

## Regulator wiring (measured)

| PMIC rail | Voltage | Consumers | Notes |
|---|---|---|---|
| VSIO | 1.8006 V | `dovdd`(OV5693) + `vsio`(front VCM) | **always_on**: it also powers *both* camera i2c buses (S_I2C passthrough + module pull-ups). Without always_on, the rear bus goes dark whenever the rear camera idles. |
| ANA | 2.8152 V | `avdd`(OV5693) + `avdd`(OV5670) | |
| AUX1 | 1.2132 V | `dvdd`(OV5693) + `dvdd`(OV5670) | Stands in for CORE (see below) |
| AUX2 | 1.8006 V | `dovdd`(OV5670) | |
| VCM | 2.8152 V | `vdd` of `i2c-INT33BE:00-VCM` | Rear AF actuator (AD5823, 0x0C) |
| VIO | 1.8006 V | none | always_on, voltage-only (same as upstream board data) |
| CORE | (unused) | none | The CORE/VDCTL enable never sticks on this unit; AUX1 covers the 1.2 V dvdd class rails |

Rail-ack dependencies measured from userspace:

- OV5693 (rear) acks iff: MCLK 19.2 MHz + ANA + VSIO + s_resetn HIGH
- OV5670 (front) acks iff: MCLK + VSIO + AUX2
- AD5823 VCM acks when the VCM rail is on
- CORE is invisible to i2c-ack tests (1.2 V dvdd class)
- Writing 0x43 (S_I2C_CTL) = 0 kills everything (VSIO enables the bus
  passthrough; the kernel's GENMASK(1,0) mask covers both bits)

## GPIO wiring

- Rear OV5693 reset = tps68470-gpio **9** (`s_resetn`), GPIO_ACTIVE_LOW.
  The ov5693 driver powers the rails with resetn asserted, then releases it.
  Same convention as Surface Go / MSI / Intel NVL board data.
- Front OV5670 needs no GPIOs at all (ov5670.c has no gpiod calls).
- **GPIO0** = camera-module power / bus pull-up gate. **Never** drive it.
- **GPIO1** = daisy-chain SDA. **Never** drive it either.
- Kernel GPIO numbering on this machine: gpio-tps68470 offsets
  7 = s_enable, 8 = s_idle, 9 = s_resetn.

## Physical camera mapping (corrected)

Originally this project assumed OV5693 = front and OV5670 = rear. Physical
testing after everything worked proved the opposite, which matches the
product design (main camera with AF, fixed-focus selfie cam):

- **Rear (main) camera**: OV5693 + AD5823 autofocus, CAM1 / INT33BE,
  libcamera "Internal back camera", CSI-2 receiver 1
- **Front (selfie) camera**: OV5670, fixed focus, CAM2 / INT3479,
  libcamera "Internal front camera", CSI-2 receiver 2
