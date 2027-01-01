import unittest

from transloadit.optionbuilder import OptionBuilder


class OptionBuilderTest(unittest.TestCase):
    def setUp(self):
        self.option_builder = OptionBuilder()

    def test_add_step(self):
        self.option_builder.add_step(
            "resize", "/image/resize", {"width": 70, "height": 70}
        )

        self.assertEqual(
            self.option_builder.steps,
            {"resize": {"robot": "/image/resize", "width": 70, "height": 70}},
        )

    def test_remove_step(self):
        self.option_builder.add_step(
            "resize", "/image/resize", {"width": 70, "height": 70}
        )
        self.assertTrue("resize" in self.option_builder.steps)

        self.option_builder.remove_step("resize")
        self.assertFalse("resize" in self.option_builder.steps)

    def test_get_options(self):
        self.option_builder.add_step(
            "resize", "/image/resize", {"width": 70, "height": 70}
        )
        self.option_builder.options["template_id"] = "foo"

        self.assertEqual(
            self.option_builder.get_options(),
            {
                "steps": {
                    "resize": {"robot": "/image/resize", "width": 70, "height": 70}
                },
                "template_id": "foo",
            },
        )

    def test_keeps_steps_from_options(self):
        params = {"steps": {"resize": {"robot": "/image/resize", "width": 70}}}
        option_builder = OptionBuilder(params)

        self.assertEqual(option_builder.get_options(), params)

        option_builder.add_step("encode", "/video/encode", {"preset": "ipad-high"})
        self.assertEqual(
            option_builder.get_options()["steps"],
            {
                "resize": {"robot": "/image/resize", "width": 70},
                "encode": {"robot": "/video/encode", "preset": "ipad-high"},
            },
        )
        self.assertEqual(list(params["steps"]), ["resize"])

        option_builder.remove_step("resize")
        self.assertEqual(list(option_builder.get_options()["steps"]), ["encode"])

    def test_assembly_options_omit_steps_when_only_template_id(self):
        # A template-only Assembly must not send a "steps" key at all: newer
        # Console Templates reject replacement Steps, and an empty {} counts as
        # replacing. See api2#13215.
        option_builder = OptionBuilder({"template_id": "foo"})

        options = option_builder.get_assembly_options()
        self.assertNotIn("steps", options)
        self.assertEqual(options, {"template_id": "foo"})

    def test_assembly_options_drop_caller_supplied_empty_steps(self):
        # Even if the caller passes an explicit empty steps object alongside a
        # template, it must not be forwarded as a replacement.
        option_builder = OptionBuilder({"template_id": "foo", "steps": {}})

        self.assertNotIn("steps", option_builder.get_assembly_options())

    def test_assembly_options_send_steps_when_a_step_is_set(self):
        option_builder = OptionBuilder({"template_id": "foo"})
        option_builder.add_step("resize", "/image/resize", {"width": 70})

        options = option_builder.get_assembly_options()
        self.assertEqual(
            options["steps"],
            {"resize": {"robot": "/image/resize", "width": 70}},
        )
        self.assertEqual(options["template_id"], "foo")

    def test_get_options_still_includes_empty_steps(self):
        # Template create/update relies on get_options() always carrying a
        # "steps" key (Template.create pops it unconditionally), so the
        # Assembly-only change must not touch this.
        option_builder = OptionBuilder({"template_id": "foo"})

        self.assertEqual(option_builder.get_options(), {"template_id": "foo", "steps": {}})
