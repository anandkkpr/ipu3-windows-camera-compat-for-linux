#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""
Anchor-based patcher: adds Lenovo Miix 700-12ISK (80QL) TPS68470 board data
to a pristine upstream tps68470_board_data.c.

Run in the directory containing tps68470_board_data.c:
    python3 patch-board-data.py
Refuses to patch twice. All anchors are asserted, so this fails loudly if
the upstream file layout ever changes.
"""
from pathlib import Path

p = Path("tps68470_board_data.c")
c = p.read_text()
if "miix_700_tps68470_board_data" in c:
	raise SystemExit("file already patched? refusing to patch twice")

miix = """/* Settings for Lenovo Miix 700-12ISK (80QL) */

/*
 * Regulator wiring measured by userspace i2c probing on this machine:
 *  - every camera stops acking without the VSIO LDO (it powers the S_I2C
 *    passthrough and the camera-module pull-ups), so VSIO is always-on;
 *  - the front OV5693 stops acking without ANA (its 2.8V rail);
 *  - the rear OV5670 stops acking without AUX2 (its 1.8V pad rail);
 *  - the CORE buck never stays enabled on this unit, so both sensors'
 *    1.2V digital rails are powered from AUX1 instead;
 *  - the VCM LDO feeds the front module's AF actuator.
 */
static struct regulator_consumer_supply miix_ana_consumer_supplies[] = {
\tREGULATOR_SUPPLY("avdd", "i2c-INT33BE:00"),
\tREGULATOR_SUPPLY("avdd", "i2c-INT3479:00"),
};

static struct regulator_consumer_supply miix_vcm_consumer_supplies[] = {
\tREGULATOR_SUPPLY("vdd", "i2c-INT33BE:00-VCM"),
};

static struct regulator_consumer_supply miix_vsio_consumer_supplies[] = {
\tREGULATOR_SUPPLY("dovdd", "i2c-INT33BE:00"),
\tREGULATOR_SUPPLY("vsio", "i2c-INT33BE:00-VCM"),
};

static struct regulator_consumer_supply miix_aux1_consumer_supplies[] = {
\tREGULATOR_SUPPLY("dvdd", "i2c-INT33BE:00"),
\tREGULATOR_SUPPLY("dvdd", "i2c-INT3479:00"),
};

static struct regulator_consumer_supply miix_aux2_consumer_supplies[] = {
\tREGULATOR_SUPPLY("dovdd", "i2c-INT3479:00"),
};

/* CORE never stays enabled on this unit, so it gets no consumers. */
static const struct regulator_init_data miix_tps68470_core_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 1200000,
\t\t.max_uV = 1200000,
\t\t.apply_uV = 1,
\t\t.valid_ops_mask = REGULATOR_CHANGE_STATUS,
\t},
};

static const struct regulator_init_data miix_tps68470_ana_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 2815200,
\t\t.max_uV = 2815200,
\t\t.apply_uV = 1,
\t\t.valid_ops_mask = REGULATOR_CHANGE_STATUS,
\t},
\t.num_consumer_supplies = ARRAY_SIZE(miix_ana_consumer_supplies),
\t.consumer_supplies = miix_ana_consumer_supplies,
};

static const struct regulator_init_data miix_tps68470_vcm_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 2815200,
\t\t.max_uV = 2815200,
\t\t.apply_uV = 1,
\t\t.valid_ops_mask = REGULATOR_CHANGE_STATUS,
\t},
\t.num_consumer_supplies = ARRAY_SIZE(miix_vcm_consumer_supplies),
\t.consumer_supplies = miix_vcm_consumer_supplies,
};

/* Ensure the always-on VIO regulator has the same voltage as VSIO */
static const struct regulator_init_data miix_tps68470_vio_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 1800600,
\t\t.max_uV = 1800600,
\t\t.apply_uV = 1,
\t\t.always_on = true,
\t},
};

/*
 * VSIO powers the camera i2c buses: keep it always-on so the rear camera
 * works even while the front camera (its only sensor consumer) is off.
 */
static const struct regulator_init_data miix_tps68470_vsio_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 1800600,
\t\t.max_uV = 1800600,
\t\t.apply_uV = 1,
\t\t.valid_ops_mask = REGULATOR_CHANGE_STATUS,
\t\t.always_on = true,
\t},
\t.num_consumer_supplies = ARRAY_SIZE(miix_vsio_consumer_supplies),
\t.consumer_supplies = miix_vsio_consumer_supplies,
};

static const struct regulator_init_data miix_tps68470_aux1_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 1213200,
\t\t.max_uV = 1213200,
\t\t.apply_uV = 1,
\t\t.valid_ops_mask = REGULATOR_CHANGE_STATUS,
\t},
\t.num_consumer_supplies = ARRAY_SIZE(miix_aux1_consumer_supplies),
\t.consumer_supplies = miix_aux1_consumer_supplies,
};

static const struct regulator_init_data miix_tps68470_aux2_reg_init_data = {
\t.constraints = {
\t\t.min_uV = 1800600,
\t\t.max_uV = 1800600,
\t\t.apply_uV = 1,
\t\t.valid_ops_mask = REGULATOR_CHANGE_STATUS,
\t},
\t.num_consumer_supplies = ARRAY_SIZE(miix_aux2_consumer_supplies),
\t.consumer_supplies = miix_aux2_consumer_supplies,
};

static const struct tps68470_regulator_platform_data miix_tps68470_pdata = {
\t.reg_init_data = {
\t\t[TPS68470_CORE] = &miix_tps68470_core_reg_init_data,
\t\t[TPS68470_ANA]  = &miix_tps68470_ana_reg_init_data,
\t\t[TPS68470_VCM]  = &miix_tps68470_vcm_reg_init_data,
\t\t[TPS68470_VIO]  = &miix_tps68470_vio_reg_init_data,
\t\t[TPS68470_VSIO] = &miix_tps68470_vsio_reg_init_data,
\t\t[TPS68470_AUX1] = &miix_tps68470_aux1_reg_init_data,
\t\t[TPS68470_AUX2] = &miix_tps68470_aux2_reg_init_data,
\t},
};

/*
 * GPIO wiring discovered by userspace i2c probing:
 *  - front OV5693: released from reset by the TPS68470 s_resetn logic
 *    output (GPIO 9, active-low, the same convention Surface Go, MSI and
 *    Intel NVL board data use for their sensors). It has no powerdown
 *    line; the ov5693 driver treats powerdown as optional.
 *  - rear OV5670: needs no GPIOs at all (ov5670.c has no gpiod calls).
 *  - GPIO0 (camera-module power gate) and GPIO1 (daisy-chain SDA) must
 *    never be driven by a lookup; driving either kills the i2c bus.
 */
static struct gpiod_lookup_table miix_int33be_gpios = {
\t.dev_id = "i2c-INT33BE:00",
\t.table = {
\t\tGPIO_LOOKUP("tps68470-gpio", 9, "reset", GPIO_ACTIVE_LOW),
\t\t{ }
\t}
};

static const struct int3472_tps68470_board_data miix_700_tps68470_board_data = {
\t.dev_name = "i2c-INT3472:00",
\t.tps68470_regulator_pdata = &miix_tps68470_pdata,
\t.n_gpiod_lookups = 1,
\t.tps68470_gpio_lookup_tables = {
\t\t&miix_int33be_gpios,
\t},
};

"""

anchor = 'static const struct dmi_system_id int3472_tps68470_board_data_table[] = {'
assert c.count(anchor) == 1, "DMI table anchor not found exactly once"
c = c.replace(anchor, miix + anchor)

tail = '\t{ }\n};\n\nconst struct int3472_tps68470_board_data *'
assert c.count(tail) == 1, "DMI table tail anchor not found exactly once"
entry = ('\t{\n'
         '\t\t.matches = {\n'
         '\t\t\tDMI_EXACT_MATCH(DMI_SYS_VENDOR, "LENOVO"),\n'
         '\t\t\tDMI_EXACT_MATCH(DMI_PRODUCT_NAME, "80QL"),\n'
         '\t\t},\n'
         '\t\t.driver_data = (void *)&miix_700_tps68470_board_data,\n'
         '\t},\n')
c = c.replace(tail, entry + tail)

p.write_text(c)
print("board data patched")