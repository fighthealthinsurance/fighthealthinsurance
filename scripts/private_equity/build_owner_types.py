"""Build static/owner_types.json: how many Medicare providers of each kind
are government, nonprofit or for-profit, by state, and how many for-profit
ones show a sign of private equity in the lookup bundle.

Usage: python -I scripts/private_equity/build_owner_types.py --raw-dir DIR

Owner type is what each provider reported to Medicare, read by
build_bundle.owner_type. Run build_lookup.py first: the signs come from it.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_bundle import SETTINGS, STATES, file_date, load_government_text, newest, owner_type, read  # noqa: E402

STATIC = Path(__file__).resolve().parents[2] / "fighthealthinsurance" / "static"
OUT = STATIC / "owner_types.json"
LOOKUP = STATIC / "private_equity_lookup.json"
TYPES = {"G": "government", "N": "nonprofit", "P": "for_profit", "U": "unclear", "D": "not_given"}
LETTER = {"hospitals": "H", "hospices": "C", "home_health": "A"}


def count(key: str, enrollments: Path, government_text: dict[str, str]) -> tuple[dict, dict]:
    """State to a count of each owner type, and how government was read."""
    seen: dict[str, tuple[str, str]] = {}
    how: Counter = Counter()
    counted: set[str] = set()
    for r in read(enrollments):
        # Hospital units (psychiatric, rehabilitation, swing bed) have a letter in their number.
        if key == "hospitals" and not r["CCN"].isdigit():
            continue
        row = (r["STATE"], owner_type(r, government_text))
        if seen.setdefault(r["ENROLLMENT ID"], row) != row:
            raise SystemExit(f"{enrollments.name}: {r['ENROLLMENT ID']} is listed twice with different state or type")
        # The same places the chart counts: the 50 states and D.C.
        if row[1] == "G" and row[0] in STATES and r["ENROLLMENT ID"] not in counted:
            flag = r.get("PROPRIETARY NONPROFIT") or r.get("PROPRIETARY_NONPROFIT") or ""
            counted.add(r["ENROLLMENT ID"])
            how["from_field" if r.get("ORGANIZATION TYPE STRUCTURE") == "GOVERNMENT" else "from_text"] += 1
            how["also_says_for_profit"] += flag == "P"
    by_state: dict[str, Counter] = {}
    for state, kind in seen.values():
        by_state.setdefault(state, Counter())[kind] += 1
    return by_state, {k: how[k] for k in ("from_field", "from_text", "also_says_for_profit")}


def shape(kinds: Counter, signs: Counter | None) -> dict:
    out = {"providers": sum(kinds.values()), **{name: kinds[letter] for letter, name in TYPES.items()}}
    if signs is not None:
        # A sign on a provider not recorded as for-profit is counted apart, never folded in.
        out["for_profit_with_sign"] = signs["P"]
        out["other_with_sign"] = sum(signs.values()) - signs["P"]
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", type=Path, required=True)
    ap.add_argument("--lookup", type=Path, default=LOOKUP)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    government_text = load_government_text()
    lookup = json.loads(args.lookup.read_text())
    settings = []
    for key, label, _, enroll_prefix in SETTINGS:
        enrollments = newest(args.raw_dir, enroll_prefix)
        by_state, how = count(key, enrollments, government_text)
        signs: dict[str, Counter] | None = None
        if key in LETTER:
            if lookup["counts"][key]["as_of"] != file_date(enrollments):
                raise SystemExit(f"{key}: the lookup bundle is from a different release than {enrollments.name}")
            signs = {}
            for p in lookup["providers"]:
                if p["t"] == LETTER[key] and "w" in p:
                    signs.setdefault(p["s"], Counter())[p["w"]] += 1
        us, us_signs = Counter(), Counter()
        states = {}
        for st in STATES:
            us.update(by_state.get(st, Counter()))
            if signs is not None:
                us_signs.update(signs.get(st, Counter()))
            states[st] = shape(by_state.get(st, Counter()), None if signs is None else signs.get(st, Counter()))
        settings.append({"key": key, "label": label, "as_of": file_date(enrollments), "government_read": how, "us": shape(us, None if signs is None else us_signs), "by_state": states})
        print(key, settings[-1]["us"], how)
    args.out.write_text(json.dumps({"settings": settings}, separators=(",", ":"), sort_keys=True) + "\n")
    print(f"wrote {args.out} ({args.out.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
