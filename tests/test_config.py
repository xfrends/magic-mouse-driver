import dataclasses
import os
import sys
import tempfile
import tomllib
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from magicmouse_driver import Config, load_config, render_config, save_config  # noqa: E402


def parse(text):
    return tomllib.loads(text)


class RenderConfigTest(unittest.TestCase):
    def test_example_round_trips_to_defaults(self):
        with open(os.path.join(ROOT, "config.example.toml"), encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(render_config(text, Config()), text)

    def test_changes_value_and_keeps_comment(self):
        text = "speed = 0.5              # hi-res unit\ninvert_y = false\n"
        cfg = dataclasses.replace(Config(), speed=1.25, invert_y=True)
        out = render_config(text, cfg)
        lines = out.splitlines()
        self.assertEqual(lines[0], "speed = 1.25             # hi-res unit")
        self.assertEqual(lines[1], "invert_y = true")
        data = parse(out)
        self.assertEqual(data["speed"], 1.25)
        self.assertIs(data["invert_y"], True)

    def test_hash_inside_string_is_not_a_comment(self):
        text = 'swipe_left = "a#b"   # note\n'
        cfg = dataclasses.replace(Config(), swipe_left="ctrl+#")
        out = render_config(text, cfg)
        self.assertTrue(out.splitlines()[0].endswith("# note"))
        self.assertEqual(parse(out)["swipe_left"], "ctrl+#")

    def test_strings_are_escaped(self):
        cfg = dataclasses.replace(Config(), device='/dev/"x"\\y')
        self.assertEqual(parse(render_config("", cfg))["device"], '/dev/"x"\\y')

    def test_missing_keys_appended_and_unknown_kept(self):
        out = render_config("# header\nfoo = 1\n", Config())
        data = parse(out)
        self.assertEqual(data["foo"], 1)
        self.assertEqual(set(data) - {"foo"}, {f.name for f in dataclasses.fields(Config)})
        self.assertTrue(out.startswith("# header\nfoo = 1\n"))

    def test_commented_out_key_untouched(self):
        out = render_config("# speed = 9\n", Config())
        self.assertIn("# speed = 9", out)
        self.assertEqual(parse(out)["speed"], 0.5)

    def test_save_then_load(self):
        cfg = dataclasses.replace(Config(), speed=0.8, inertia=False, swipe_right="ctrl+alt+left")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sub", "config.toml")
            save_config(path, cfg, template="# hi\nspeed = 0.5\n")
            self.assertEqual(load_config(path), cfg)
            with open(path, encoding="utf-8") as f:
                self.assertTrue(f.read().startswith("# hi\nspeed = 0.8\n"))


if __name__ == "__main__":
    unittest.main()
