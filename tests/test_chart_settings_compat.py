from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from wos_filter.plot_workbench import COLOR_DEFAULTS, PlotWorkbench, normalize_chart_settings


class Variable:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        if value is None or isinstance(value, (dict, list, tuple)):
            raise TypeError("not a scalar Tk variable value")
        self.value = value


def workbench():
    """Exercise the real load method without opening a desktop window."""
    result = SimpleNamespace(
        _building=False, _update_choices=Mock(),
        label_interval_var=Variable("1"), palette_var=Variable("湖蓝薄荷"),
        view_var=Variable("trend"), title_var=Variable("original title"),
        group_var=Variable(False), width_var=Variable("10"),
        color_vars={name: Variable(value) for name, value in COLOR_DEFAULTS.items()},
    )
    for name in result.color_vars:
        setattr(result, f"color_button_{name}", Mock())
    return result


class ChartSettingsCompatibilityTests(unittest.TestCase):
    def load(self, data):
        result = workbench()
        PlotWorkbench.load_settings(result, data)
        self.assertFalse(result._building)
        result._update_choices.assert_called_once_with()
        return result

    def test_optional_top_level_non_objects_do_not_break_restoration(self):
        for data in (None, False, 2, "old setting", ["not", "a", "mapping"], [("view", "authors")]):
            with self.subTest(data=data):
                loaded = self.load(data)
                self.assertEqual(loaded.label_interval_var.get(), "1")
                self.assertEqual(loaded.view_var.get(), "trend")

    def test_null_nested_settings_restore_as_empty_optional_maps(self):
        loaded = self.load({"palette": "经典蓝橙", "colors": None, "text_offsets": None,
                            "legend_positions": None, "legend_names": None,
                            "label_interval_version": None})
        self.assertEqual(loaded.palette_var.get(), "经典蓝橙")
        self.assertEqual(loaded.text_offsets, {})
        self.assertEqual(loaded.legend_positions, {})
        self.assertEqual(loaded.legend_names, {})

    def test_non_mapping_nested_values_are_ignored(self):
        for value in (False, 1, "invalid", ["invalid"], [("papers", "#000000")]):
            with self.subTest(value=value):
                loaded = self.load({name: value for name in
                                    ("colors", "text_offsets", "legend_positions", "legend_names")})
                self.assertEqual(loaded.text_offsets, {})
                self.assertEqual(loaded.legend_positions, {})
                self.assertEqual(loaded.legend_names, {})
                self.assertEqual(loaded.color_vars["papers"].get(), COLOR_DEFAULTS["papers"])

    def test_invalid_version_markers_keep_the_legacy_label_interval_migration(self):
        for version in (None, False, [], {}, "unknown", float("nan"), float("inf")):
            with self.subTest(version=version):
                loaded = self.load({"label_interval_version": version, "label_interval": "0"})
                self.assertEqual(loaded.label_interval_var.get(), "1")

    def test_legacy_and_current_label_interval_semantics_are_preserved(self):
        for version, expected in ((1, "1"), (1.5, "1"), (2, "0"), (2.0, "0"), ("2", "0")):
            with self.subTest(version=version):
                loaded = self.load({"label_interval_version": version, "label_interval": "0"})
                self.assertEqual(loaded.label_interval_var.get(), expected)
        self.assertEqual(self.load({"label_interval": "0"}).label_interval_var.get(), "1")

    def test_null_interval_and_malformed_scalar_controls_are_not_sent_to_tk(self):
        loaded = self.load({"label_interval": None, "title": None, "group": {},
                            "width": [10, 20], "view": {"name": "authors"}})
        self.assertEqual(loaded.label_interval_var.get(), "1")
        self.assertEqual(loaded.title_var.get(), "original title")
        self.assertFalse(loaded.group_var.get())
        self.assertEqual(loaded.width_var.get(), "10")
        self.assertEqual(loaded.view_var.get(), "trend")

    def test_invalid_colors_do_not_replace_valid_controls(self):
        loaded = self.load({"colors": {"papers": None, "citations": 100, "label": "invalid",
                                       "regression": "#aabbcc"},
                            "trend_color": None, "ranking_color": ["#123456"]})
        self.assertEqual(loaded.color_vars["papers"].get(), COLOR_DEFAULTS["papers"])
        self.assertEqual(loaded.color_vars["citations"].get(), COLOR_DEFAULTS["citations"])
        self.assertEqual(loaded.color_vars["label"].get(), COLOR_DEFAULTS["label"])
        self.assertEqual(loaded.color_vars["regression"].get(), "#AABBCC")

    def test_old_valid_color_fields_and_palette_migration_are_preserved(self):
        loaded = self.load({"trend_color": "#abcdef", "ranking_color": "#012345"})
        self.assertEqual(loaded.color_vars["papers"].get(), "#ABCDEF")
        self.assertEqual(loaded.color_vars["citations"].get(), "#012345")
        loaded = self.load({"palette": "经典蓝橙", "colors": {"papers": "#4C78A8"}})
        self.assertEqual(loaded.palette_var.get(), "湖蓝薄荷")
        self.assertEqual(loaded.color_vars["papers"].get(), COLOR_DEFAULTS["papers"])

    def test_malformed_coordinate_entries_cannot_reach_layout_rendering(self):
        values = {"valid": [0.125, -0.25], "tuple": (1, 2), "null": None,
                  "scalar": 3, "text": "xy", "mapping": {"x": 1, "y": 2},
                  "short": [1], "long": [1, 2, 3], "nonnumeric": [1, "2"],
                  "boolean": [True, 1], "nonfinite": [0, float("nan")]}
        loaded = self.load({"text_offsets": values, "legend_positions": values})
        expected = {"valid": [0.125, -0.25], "tuple": [1, 2]}
        self.assertEqual(loaded.text_offsets, expected)
        self.assertEqual(loaded.legend_positions, expected)

    def test_valid_controls_coordinates_and_legend_labels_keep_their_values(self):
        data = {"view": "authors", "title": "中文 title", "group": False, "width": "12.5",
                "label_interval_version": 2, "label_interval": "0",
                "text_offsets": {"text:1": [0.0, -0.03125]},
                "legend_positions": {"legend:0": [0.125, 0.875]},
                "legend_names": {"英文": "English", "中文": "中文"}}
        loaded = self.load(data)
        self.assertEqual(loaded.view_var.get(), "authors")
        self.assertEqual(loaded.title_var.get(), "中文 title")
        self.assertFalse(loaded.group_var.get())
        self.assertEqual(loaded.width_var.get(), "12.5")
        self.assertEqual(loaded.text_offsets, data["text_offsets"])
        self.assertEqual(loaded.legend_positions, data["legend_positions"])
        self.assertEqual(loaded.legend_names, data["legend_names"])

    def test_restoration_does_not_mutate_the_saved_settings(self):
        data = {"label_interval": "0", "colors": {"papers": "#abcdef"},
                "text_offsets": {"text:1": [0.25, 0.5]},
                "legend_positions": {"legend:0": [0.5, 0.75]},
                "legend_names": {"source": "display name"}}
        snapshot = deepcopy(data)
        loaded = self.load(data)
        loaded.text_offsets["text:1"][0] = 1
        loaded.legend_positions["legend:0"][0] = 1
        self.assertEqual(data, snapshot)
        self.assertEqual(normalize_chart_settings(None)["label_interval"], "1")


if __name__ == "__main__":
    unittest.main()
