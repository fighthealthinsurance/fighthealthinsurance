"""Build static/owner_lookup/<STATE>.json: every Medicare nursing home,
hospital, hospice and home health agency in a state with the owner type it
reported, for the lookup on Who owns your care.

Usage: python -I scripts/private_equity/build_owner_lookup.py --raw-dir DIR

A row is [kind, name, city, owner type, sign, enrollments]. Kind is N, H, C
or A. Owner type is build_bundle.owner_type's letter. Sign is 1 when the
private equity lookup lists the same enrollment with a sign today. No owner is
named. Run build_lookup.py first: the signs come from it.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_bundle import SETTINGS, STATES, file_date, load_government_text, newest, owner_type, read  # noqa: E402

STATIC = Path(__file__).resolve().parents[2] / "fighthealthinsurance" / "static"
OUT = STATIC / "owner_lookup"
LOOKUP = STATIC / "private_equity_lookup.json"
LETTER = {"nursing_homes": "N", "hospitals": "H", "hospices": "C", "home_health": "A"}


def shown_name(row: dict) -> str:
    return (row["DOING BUSINESS AS NAME"] or row["ORGANIZATION NAME"]).title()


def rows_by_state(key: str, enrollments: Path, government_text: dict[str, str], signs: set) -> dict[str, Counter]:
    """State to a count of enrollments for each (kind, name, city, type, sign)."""
    seen: set[str] = set()
    out: dict[str, Counter] = {}
    for r in read(enrollments):
        # Hospital units (psychiatric, rehabilitation, swing bed) have a letter in their number.
        if key == "hospitals" and not r["CCN"].isdigit():
            continue
        if r["STATE"] not in STATES or r["ENROLLMENT ID"] in seen:
            continue
        seen.add(r["ENROLLMENT ID"])
        kind, name, city = LETTER[key], shown_name(r), r["CITY"].title()
        sign = 1 if r["ENROLLMENT ID"] in signs else 0
        out.setdefault(r["STATE"], Counter())[(kind, name, city, owner_type(r, government_text), sign)] += 1
    return out


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", type=Path, required=True)
    ap.add_argument("--lookup", type=Path, default=LOOKUP)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    government_text = load_government_text()
    lookup = json.loads(args.lookup.read_text())
    # "w" marks a provider with a sign of private equity today.
    signs = {p["i"] for p in lookup["providers"] if "w" in p}
    states: dict[str, list] = {st: [] for st in STATES}
    as_of = {}
    for key, _, _, enroll_prefix in SETTINGS:
        enrollments = newest(args.raw_dir, enroll_prefix)
        as_of[LETTER[key]] = file_date(enrollments)
        for st, counts in rows_by_state(key, enrollments, government_text, signs).items():
            states[st] += [[*row, n] for row, n in counts.items()]
    args.out.mkdir(exist_ok=True)
    total = 0
    for st, rows in states.items():
        rows.sort(key=lambda r: (r[1], r[2], r[0], r[3]))
        total += len(rows)
        (args.out / f"{st}.json").write_text(json.dumps({"as_of": as_of, "providers": rows}, separators=(",", ":"), ensure_ascii=False) + "\n")
    size = sum(f.stat().st_size for f in args.out.glob("*.json"))
    print(f"{total:,} rows in {len(states)} files, {size:,} bytes, largest {max(f.stat().st_size for f in args.out.glob('*.json')):,}")


if __name__ == "__main__":
    main()
