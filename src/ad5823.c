// SPDX-License-Identifier: GPL-2.0
/*
 * AD5823 10-bit VCM (voice coil motor) autofocus driver
 * for the Lenovo Miix 700-12ISK front camera module (OV5693 + AD5823).
 */

#include <linux/bits.h>
#include <linux/delay.h>
#include <linux/i2c.h>
#include <linux/module.h>
#include <linux/regulator/consumer.h>
#include <media/v4l2-ctrls.h>
#include <media/v4l2-device.h>
#include <media/v4l2-event.h>

#define AD5823_NAME "ad5823"

/* AD5823/AD5823-1 register map (Analog Devices datasheet, Table 9) */
#define AD5823_REG_RESET		0x01
#define AD5823_REG_MODE			0x02
#define AD5823_REG_VCM_MOVE_TIME		0x03
#define AD5823_REG_VCM_CODE_MSB		0x04
#define AD5823_REG_VCM_CODE_LSB		0x05

#define AD5823_RESET_SW			BIT(0)
#define AD5823_MAX_FOCUS_POS		1023

struct ad5823_device {
	struct v4l2_ctrl_handler ctrls;
	struct v4l2_subdev sd;
	struct regulator *vdd;
	u16 val;
};

static inline struct ad5823_device *sd_to_ad5823(struct v4l2_subdev *sd)
{
	return container_of(sd, struct ad5823_device, sd);
}

static int ad5823_write(struct i2c_client *client, u8 reg, u8 val)
{
	int ret = i2c_smbus_write_byte_data(client, reg, val);

	if (ret < 0)
		dev_err(&client->dev, "write reg 0x%02x failed: %d\n", reg, ret);
	return ret;
}

static int ad5823_set_focus(struct ad5823_device *ad, u16 val)
{
	struct i2c_client *client = v4l2_get_subdevdata(&ad->sd);
	int ret;

	if (val > AD5823_MAX_FOCUS_POS)
		return -EINVAL;

	/*
	 * 10-bit DAC code split across two registers: MSB register =
	 * code[9:2], LSB register = code[1:0] << 6.  The ISINK output is
	 * updated when the LSB register is written.
	 */
	ret = ad5823_write(client, AD5823_REG_VCM_CODE_MSB, val >> 2);
	if (ret)
		return ret;
	ret = ad5823_write(client, AD5823_REG_VCM_CODE_LSB,
			   (u8)((val & 0x3) << 6));
	if (ret)
		return ret;

	ad->val = val;
	return 0;
}

static int ad5823_s_ctrl(struct v4l2_ctrl *ctrl)
{
	struct ad5823_device *ad = container_of(ctrl->handler,
					       struct ad5823_device, ctrls);

	if (ctrl->id == V4L2_CID_FOCUS_ABSOLUTE)
		return ad5823_set_focus(ad, ctrl->val);

	return -EINVAL;
}

static const struct v4l2_ctrl_ops ad5823_ctrl_ops = {
	.s_ctrl = ad5823_s_ctrl,
};

static const struct v4l2_subdev_core_ops ad5823_core_ops = {
	.log_status = v4l2_ctrl_subdev_log_status,
	.subscribe_event = v4l2_ctrl_subdev_subscribe_event,
	.unsubscribe_event = v4l2_event_subdev_unsubscribe,
};

static const struct v4l2_subdev_ops ad5823_ops = {
	.core = &ad5823_core_ops,
};

static int ad5823_probe(struct i2c_client *client)
{
	struct ad5823_device *ad;
	int ret;

	ad = devm_kzalloc(&client->dev, sizeof(*ad), GFP_KERNEL);
	if (!ad)
		return -ENOMEM;

	/*
	 * The VCM rail (TPS68470 "VCM" LDO, ~2.8V) is wired in the int3472
	 * board data as supply "vdd" of this device.  If the lookup fails,
	 * keep going anyway: the VCM then stays unpowered and focus writes
	 * fail, but the subdev still binds -- and binding is what unblocks
	 * the cio2 async tree (and thus the cameras).
	 */
	ad->vdd = devm_regulator_get_optional(&client->dev, "vdd");
	if (IS_ERR(ad->vdd)) {
		if (PTR_ERR(ad->vdd) != -ENODEV)
			return PTR_ERR(ad->vdd);
		dev_warn(&client->dev,
			 "no vdd regulator found; focus may not move\n");
		ad->vdd = NULL;
	}

	if (ad->vdd) {
		ret = regulator_enable(ad->vdd);
		if (ret) {
			dev_err(&client->dev,
				"failed to enable vdd: %d\n", ret);
			return ret;
		}
	}

	usleep_range(10000, 12000);

	/* Soft reset; a NAK here is not fatal (device may be unpowered). */
	ret = ad5823_write(client, AD5823_REG_RESET, AD5823_RESET_SW);
	if (ret)
		dev_warn(&client->dev,
			 "soft reset failed (%d); continuing\n", ret);
	usleep_range(1000, 1500);

	v4l2_i2c_subdev_init(&ad->sd, client, &ad5823_ops);
	ad->sd.flags |= V4L2_SUBDEV_FL_HAS_DEVNODE | V4L2_SUBDEV_FL_HAS_EVENTS;

	ret = v4l2_ctrl_handler_init(&ad->ctrls, 1);
	if (ret)
		goto err_regulator;

	v4l2_ctrl_new_std(&ad->ctrls, &ad5823_ctrl_ops, V4L2_CID_FOCUS_ABSOLUTE,
			  0, AD5823_MAX_FOCUS_POS, 1, 0);
	if (ad->ctrls.error) {
		ret = ad->ctrls.error;
		goto err_ctrls;
	}
	ad->sd.ctrl_handler = &ad->ctrls;

	ret = media_entity_pads_init(&ad->sd.entity, 0, NULL);
	if (ret)
		goto err_ctrls;
	ad->sd.entity.function = MEDIA_ENT_F_LENS;

	ret = v4l2_async_register_subdev(&ad->sd);
	if (ret < 0)
		goto err_entity;

	dev_info(&client->dev, "%s VCM driver registered\n", AD5823_NAME);
	return 0;

err_entity:
	media_entity_cleanup(&ad->sd.entity);
err_ctrls:
	v4l2_ctrl_handler_free(&ad->ctrls);
err_regulator:
	if (ad->vdd)
		regulator_disable(ad->vdd);
	return ret;
}

static void ad5823_remove(struct i2c_client *client)
{
	struct v4l2_subdev *sd = i2c_get_clientdata(client);
	struct ad5823_device *ad = sd_to_ad5823(sd);

	v4l2_async_unregister_subdev(sd);
	v4l2_ctrl_handler_free(&ad->ctrls);
	media_entity_cleanup(&sd->entity);

	if (ad->vdd)
		regulator_disable(ad->vdd);
}

static const struct i2c_device_id ad5823_id[] = {
	{ .name = AD5823_NAME },
	{ }
};
MODULE_DEVICE_TABLE(i2c, ad5823_id);

static struct i2c_driver ad5823_driver = {
	.driver = {
		.name = AD5823_NAME,
	},
	.probe = ad5823_probe,
	.remove = ad5823_remove,
	.id_table = ad5823_id,
};
module_i2c_driver(ad5823_driver);

MODULE_DESCRIPTION("AD5823 VCM autofocus driver (Lenovo Miix 700 rear camera)");
MODULE_AUTHOR("Vibe, an AI agent by Mistral AI <https://chat.mistral.ai>");
MODULE_LICENSE("GPL v2");