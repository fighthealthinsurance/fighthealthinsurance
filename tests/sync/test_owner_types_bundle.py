"""static/owner_types.json and the reading behind it: government, nonprofit or for-profit."""

import csv
import importlib.util
import json
import sys
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "scripts" / "private_equity"
BUNDLE = json.loads((ROOT / "fighthealthinsurance" / "static" / "owner_types.json").read_text())
LOOKUP = json.loads((ROOT / "fighthealthinsurance" / "static" / "private_equity_lookup.json").read_text())


def _module(name: str):
    sys.path.insert(0, str(FOLDER))
    try:
        spec = importlib.util.spec_from_file_location("pe_" + name, FOLDER / (name + ".py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(FOLDER))


class OwnerTypeReadingTest(SimpleTestCase):
    def setUp(self):
        self.build = _module("build_bundle")
        self.text = {"COUNTY HOSPITAL": "government", "STATE": "unclear"}

    def _type(self, structure, flag, other=""):
        return self.build.owner_type({"ORGANIZATION TYPE STRUCTURE": structure, "PROPRIETARY NONPROFIT": flag, "ORGANIZATION OTHER TYPE TEXT": other}, self.text)

    def test_government_is_read_before_the_nonprofit_flag(self):
        self.assertEqual(self._type("GOVERNMENT", "N"), "G")
        self.assertEqual(self._type("GOVERNMENT", "P"), "G")
        self.assertEqual(self._type("OTHER", "N", " county   hospital "), "G")

    def test_text_we_could_not_settle_is_unclear_not_government(self):
        self.assertEqual(self._type("OTHER", "N", "State"), "U")

    def test_other_text_we_have_not_reviewed_keeps_its_flag(self):
        self.assertEqual(self._type("OTHER", "N", "501(c)(3)"), "N")
        self.assertEqual(self._type("OTHER", "P", "Limited partnership"), "P")
        # The free text counts only when the structure is "other".
        self.assertEqual(self._type("CORPORATION", "N", "county hospital"), "N")

    def test_a_missing_flag_is_not_given(self):
        self.assertEqual(self._type("LLC", "D"), "D")
        self.assertEqual(self._type("LLC", ""), "D")

    def test_the_hospice_spelling_of_the_flag_is_read_too(self):
        self.assertEqual(self.build.owner_type({"ORGANIZATION TYPE STRUCTURE": "LLC", "PROPRIETARY_NONPROFIT": "P"}, {}), "P")

    def test_the_reviewed_text_file_loads_and_private_nonprofit_wording_is_not_in_it(self):
        text = self.build.load_government_text()
        self.assertEqual(text["HOSPITAL DISTRICT"], "government")
        self.assertEqual(text["STATE"], "unclear")
        for phrase in ("PUBLIC BENEFIT CORPORATION", "NON-PROFIT", "501(C)(3)", "LIMITED PARTNERSHIP"):
            self.assertNotIn(phrase, text)
        rows = list(csv.DictReader((FOLDER / "government_text.csv").open(newline="")))
        self.assertEqual(len(rows), len(text))


class OwnerTypesBundleTest(SimpleTestCase):
    def test_every_provider_has_exactly_one_type(self):
        self.assertEqual([s["key"] for s in BUNDLE["settings"]], ["nursing_homes", "hospitals", "hospices", "home_health"])
        for s in BUNDLE["settings"]:
            for place in [s["us"], *s["by_state"].values()]:
                self.assertEqual(place["providers"], sum(place[k] for k in ("government", "nonprofit", "for_profit", "unclear", "not_given")), s["key"])
            self.assertEqual(s["us"]["providers"], sum(p["providers"] for p in s["by_state"].values()))
            self.assertEqual(len(s["by_state"]), 51)
            read = s["government_read"]
            self.assertGreaterEqual(read["from_field"] + read["from_text"], s["us"]["government"])

    def test_private_equity_signs_are_a_part_of_for_profit_on_the_same_records(self):
        letters = {"hospitals": "H", "hospices": "C", "home_health": "A"}
        for s in BUNDLE["settings"]:
            if s["key"] == "nursing_homes":
                # No signs are assessed for nursing homes: the bundle must not say "none".
                self.assertNotIn("for_profit_with_sign", s["us"])
                continue
            with_sign = [p for p in LOOKUP["providers"] if p["t"] == letters[s["key"]] and "w" in p]
            in_states = [p for p in with_sign if p["s"] in s["by_state"]]
            self.assertEqual(s["us"]["for_profit_with_sign"], sum(1 for p in in_states if p["w"] == "P"))
            self.assertEqual(s["us"]["other_with_sign"], sum(1 for p in in_states if p["w"] != "P"))
            self.assertLessEqual(s["us"]["for_profit_with_sign"], s["us"]["for_profit"])
            for place in s["by_state"].values():
                self.assertLessEqual(place["for_profit_with_sign"], place["for_profit"])
            self.assertEqual(s["as_of"], LOOKUP["counts"][s["key"]]["as_of"])

    def test_a_sign_carries_an_owner_type_and_nothing_else_does(self):
        for p in LOOKUP["providers"]:
            self.assertEqual("w" in p, bool({"f", "e", "y", "k"} & set(p)), p["n"])
            if "w" in p:
                self.assertIn(p["w"], "GNPUD")
