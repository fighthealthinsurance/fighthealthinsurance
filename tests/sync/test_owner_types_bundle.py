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
        self.assertEqual(text["POLITICAL SUBDIVISION"], "government")
        # A "public benefit" body may be a state corporation or a private nonprofit.
        self.assertEqual(text["PUBLIC BENEFIT CORPORATION"], "unclear")
        for phrase in ("CA NONPROFIT PUBLIC BENEFIT CORP", "NON-PROFIT", "501(C)(3)", "LIMITED PARTNERSHIP"):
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
            self.assertEqual(read["from_field"] + read["from_text"], s["us"]["government"])
            for kind in ("government", "nonprofit", "for_profit", "unclear", "not_given"):
                self.assertEqual(s["us"][kind], sum(p[kind] for p in s["by_state"].values()), (s["key"], kind))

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


class OwnerTypesBuilderTest(SimpleTestCase):
    """build_owner_types.count on a small made-up enrollment file."""

    COLS = ["ENROLLMENT ID", "CCN", "STATE", "ORGANIZATION TYPE STRUCTURE", "PROPRIETARY NONPROFIT", "ORGANIZATION OTHER TYPE TEXT"]

    def _count(self, rows, key="hospitals"):
        import tempfile

        build = _module("build_owner_types")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Hospital_Enrollments_2026.01.01.csv"
            with path.open("w", newline="", encoding="latin-1") as f:
                writer = csv.writer(f)
                writer.writerow(self.COLS)
                writer.writerows(rows)
            return build.count(key, path, {"COUNTY HOSPITAL": "government", "STATE": "unclear"})

    def test_each_enrollment_is_counted_once_under_its_owner_type_and_state(self):
        by_state, how = self._count([
            ["E1", "100001", "OH", "GOVERNMENT", "N", ""],
            ["E2", "100002", "OH", "OTHER", "N", "County Hospital"],
            ["E2", "100002", "OH", "OTHER", "N", "County Hospital"],
            ["E3", "100003", "OH", "OTHER", "N", "State"],
            ["E4", "100004", "TX", "LLC", "P", ""],
            ["E5", "100005", "TX", "CORPORATION", "N", ""],
            ["E6", "100006", "TX", "LLC", "D", ""],
            ["E7", "10S007", "TX", "LLC", "P", ""],
        ])
        self.assertEqual(dict(by_state["OH"]), {"G": 2, "U": 1})
        self.assertEqual(dict(by_state["TX"]), {"P": 1, "N": 1, "D": 1})
        self.assertEqual(how, {"from_field": 1, "from_text": 1, "also_says_for_profit": 0})

    def test_government_outside_the_states_is_not_in_the_method_totals(self):
        by_state, how = self._count([["E1", "400001", "PR", "GOVERNMENT", "N", ""], ["E2", "100002", "OH", "GOVERNMENT", "P", ""]])
        self.assertEqual(how, {"from_field": 1, "from_text": 0, "also_says_for_profit": 1})
        self.assertEqual(dict(by_state["PR"]), {"G": 1})

    def test_one_enrollment_with_two_different_answers_stops_the_build(self):
        with self.assertRaises(SystemExit):
            self._count([["E1", "100001", "OH", "GOVERNMENT", "N", ""], ["E1", "100001", "TX", "GOVERNMENT", "N", ""]])


class OwnerLookupFilesTest(SimpleTestCase):
    """static/owner_lookup/<STATE>.json: every provider with its owner type."""

    FOLDER = ROOT / "fighthealthinsurance" / "static" / "owner_lookup"
    KIND = {"nursing_homes": "N", "hospitals": "H", "hospices": "C", "home_health": "A"}
    TYPE = {"G": "government", "N": "nonprofit", "P": "for_profit", "U": "unclear", "D": "not_given"}

    def test_each_states_file_adds_up_to_the_chart_and_holds_only_the_six_fields(self):
        files = sorted(self.FOLDER.glob("??.json"))
        self.assertEqual([f.stem for f in files], sorted(BUNDLE["settings"][0]["by_state"]))
        for f in files:
            data = json.loads(f.read_text())
            self.assertEqual(set(data), {"as_of", "providers"})
            counts, signs = {}, {}
            for row in data["providers"]:
                kind, name, city, owner, sign, enrollments = row[:6]
                self.assertLessEqual(len(row), 7)
                self.assertIn(kind, "NHCA")
                self.assertIn(owner, self.TYPE)
                self.assertIn(sign, (0, 1))
                self.assertTrue(name and isinstance(city, str) and enrollments >= 1)
                counts[(kind, owner)] = counts.get((kind, owner), 0) + enrollments
                signs[(kind, owner == "P")] = signs.get((kind, owner == "P"), 0) + sign * enrollments
            for s in BUNDLE["settings"]:
                place, kind = s["by_state"][f.stem], self.KIND[s["key"]]
                for letter, name in self.TYPE.items():
                    self.assertEqual(counts.get((kind, letter), 0), place[name], (f.stem, s["key"], name))
                self.assertEqual(signs.get((kind, True), 0), place.get("for_profit_with_sign", 0), (f.stem, s["key"]))
                self.assertEqual(signs.get((kind, False), 0), place.get("other_with_sign", 0), (f.stem, s["key"]))

    def test_the_builder_matches_signs_by_enrollment_and_merges_repeats(self):
        import tempfile

        build = _module("build_owner_lookup")
        cols = ["ENROLLMENT ID", "CCN", "STATE", "CITY", "ORGANIZATION NAME", "DOING BUSINESS AS NAME", "ORGANIZATION TYPE STRUCTURE", "PROPRIETARY NONPROFIT", "ORGANIZATION OTHER TYPE TEXT"]
        rows = [
            ["E1", "100001", "OH", "DAYTON", "ELIZABETH BLACKWELL CARE LLC", "BLACKWELL HOSPITAL", "LLC", "P", ""],
            ["E2", "100002", "OH", "DAYTON", "ELIZABETH BLACKWELL CARE LLC", "BLACKWELL HOSPITAL", "LLC", "P", ""],
            ["E3", "100003", "OH", "DAYTON", "ELIZABETH BLACKWELL CARE LLC", "BLACKWELL HOSPITAL", "LLC", "P", ""],
            ["E4", "100004", "PR", "PONCE", "NIGHTINGALE HEALTH", "", "GOVERNMENT", "N", ""],
            ["E5", "10S005", "OH", "DAYTON", "A UNIT", "", "LLC", "P", ""],
        ]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Hospital_Enrollments_2026.01.01.csv"
            with path.open("w", newline="", encoding="latin-1") as f:
                writer = csv.writer(f)
                writer.writerow(cols)
                writer.writerows(rows)
            out = build.rows_by_state("hospitals", path, {}, {"E1"})
        self.assertNotIn("PR", out)
        # Same name and city with different answers: each row keeps its provider number.
        self.assertEqual(sorted(build.merge(out["OH"])), [["H", "Blackwell Hospital", "Dayton", "P", 0, 1, "100002"], ["H", "Blackwell Hospital", "Dayton", "P", 0, 1, "100003"], ["H", "Blackwell Hospital", "Dayton", "P", 1, 1, "100001"]])

    def test_records_that_agree_merge_and_names_keep_their_abbreviations(self):
        from collections import Counter

        build = _module("build_owner_lookup")
        same = Counter({("N", "Nightingale Home", "Akron", "G", 0, "365001"): 1, ("N", "Nightingale Home", "Akron", "G", 0, "365002"): 2})
        self.assertEqual(build.merge(same), [["N", "Nightingale Home", "Akron", "G", 0, 3]])
        self.assertEqual(build.tidy("BLACKWELL CHILDREN'S CARE LLC"), "Blackwell Children's Care LLC")
        self.assertEqual(build.tidy("ST MARY'S HOSPITAL OF MT VERNON"), "St Mary's Hospital Of Mt Vernon")
        self.assertEqual(build.tidy("FT LAUDERDALE"), "Ft Lauderdale")
        self.assertEqual(build.tidy("BJC HOME CARE LP"), "BJC Home Care LP")
        self.assertEqual(build.tidy("MT CARMEL HOME HEALTH BUTTE MT"), "Mt Carmel Home Health Butte MT")

    def test_no_name_or_city_shouts_an_everyday_abbreviation(self):
        for f in self.FOLDER.glob("??.json"):
            for row in json.loads(f.read_text())["providers"]:
                # A name can end in Montana's MT.
                words = set(f"{row[1].removesuffix(' MT')} {row[2]}".split(" "))
                self.assertFalse(words & {"ST", "MT", "FT", "DR", "JR", "SR"}, (f.stem, row))

    def test_every_sign_in_a_state_file_is_an_enrollment_the_private_equity_bundle_marks(self):
        per_state = {}
        for p in LOOKUP["providers"]:
            if "w" in p:
                self.assertTrue(p["i"])
                per_state[(p["t"], p["s"])] = per_state.get((p["t"], p["s"]), 0) + 1
        self.assertTrue(per_state)
        for f in self.FOLDER.glob("??.json"):
            got = {}
            for row in json.loads(f.read_text())["providers"]:
                got[row[0]] = got.get(row[0], 0) + row[4] * row[5]
            for kind in "HCA":
                self.assertEqual(got.get(kind, 0), per_state.get((kind, f.stem), 0), (f.stem, kind))

    def test_the_version_file_changes_with_any_state_file(self):
        import hashlib

        digest = hashlib.sha256()
        order = list(_module("build_bundle").STATES)
        for f in sorted(self.FOLDER.glob("??.json"), key=lambda f: order.index(f.stem)):
            digest.update(f.stem.encode() + f.read_bytes())
        self.assertEqual(json.loads((self.FOLDER / "version.json").read_text()), {"version": digest.hexdigest()[:12]})
