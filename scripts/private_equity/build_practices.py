"""Build static/private_equity_practices.json from Brown University's Private
Equity State Tracker data (the "Data (2015-2023)" sheet, saved as CSV).

Each row of that sheet is one practice-location record: a state, a specialty,
a ZIP code and the year of the private equity deal. We publish state counts by
specialty, and counts by ZIP code, kind of care and year. Hospital rows are
left out: they repeat the Kim and others list the lookup already uses. See
README.md.

    python -I scripts/private_equity/build_practices.py --data data.csv
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "fighthealthinsurance" / "static"
OUT = STATIC / "private_equity_practices.json"
ZIPS_OUT = STATIC / "private_equity_practice_zips.json"
# The sheet's spelling, then ours.
SPECIALTIES = {
    "Physical Therapy": "Physical therapy",
    "Opthalmology": "Eye care",
    "Dermatology": "Skin care",
    "Primary Care": "Primary care",
    "Gastroenterology": "Digestive care",
    "Cardiology": "Heart care",
    "Orthopedics": "Bone and joint care",
    "Obstetrics and Gynecology": "Pregnancy and women's health",
    "Oncology": "Cancer care",
}
YEAR = re.compile(r"(19|20)\d\d(\.0)?")
# The sheet stores ZIP codes as numbers, so a leading zero is lost.
ZIP = re.compile(r"\d{3,5}(\.0)?")
STATES = frozenset(
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|Florida|Georgia|"
    "Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|Michigan|Minnesota|"
    "Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|New Mexico|New York|North Carolina|"
    "North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|"
    "Vermont|Virginia|Washington|West Virginia|Wisconsin|Wyoming".split("|")
)
COLUMNS = ("State", "Segment of Practice", "Specialty", "Zip", "Financing Year")


def build(path: Path) -> tuple[dict, dict]:
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    missing = [c for c in COLUMNS if c not in rows[0]]
    if missing:
        raise SystemExit(f"{path}: missing columns {missing}")
    segments = sorted({r["Segment of Practice"] for r in rows} - {"Physician Practice", "Hospital"})
    if segments:
        raise SystemExit(f"{path}: unknown segments {segments}")
    rows = [r for r in rows if r["Segment of Practice"] == "Physician Practice"]
    bad_states = sorted({r["State"] for r in rows} - STATES)
    if bad_states:
        raise SystemExit(f"{path}: not a state: {bad_states}")
    bad_years = sorted({r["Financing Year"] for r in rows if not YEAR.fullmatch(r["Financing Year"])})
    if bad_years:
        raise SystemExit(f"{path}: not a year: {bad_years}")
    unknown = sorted({r["Specialty"] for r in rows} - set(SPECIALTIES))
    if unknown:
        raise SystemExit(f"{path}: specialties we have no name for: {unknown}")
    bad_zips = sorted({r["Zip"] for r in rows if not ZIP.fullmatch(r["Zip"])})
    if bad_zips:
        raise SystemExit(f"{path}: not a ZIP code: {bad_zips}")
    years = [int(float(r["Financing Year"])) for r in rows]
    by_year = collections.Counter(years)
    by_state: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in rows:
        by_state[r["State"]][SPECIALTIES[r["Specialty"]]] += 1
    total = collections.Counter()
    for counts in by_state.values():
        total.update(counts)
    order = [name for name, _ in total.most_common()]
    # ZIP to [kind of care, year, records], for the ZIP search. Repeated rows
    # are kept as the sheet has them: it has no way to tell two offices apart.
    by_zip: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r, year in zip(rows, years):
        by_zip[str(int(float(r["Zip"]))).zfill(5)][(order.index(SPECIALTIES[r["Specialty"]]), year)] += 1
    zips = {
        "first_year": min(years),
        "last_year": max(years),
        "kinds": order,
        "zips": {z: [[k, y, n] for (k, y), n in sorted(c.items())] for z, c in sorted(by_zip.items())},
    }
    return {
        "first_year": min(years),
        "last_year": max(years),
        "records": len(rows),
        "years": [{"year": y, "records": by_year[y]} for y in range(min(years), max(years) + 1)],
        "specialties": [{"name": name, "records": total[name]} for name in order],
        "states": [
            {"name": state, "records": sum(counts.values()), "by_specialty": [counts[name] for name in order]}
            for state, counts in sorted(by_state.items())
        ],
    }, zips


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--zips-out", type=Path, default=ZIPS_OUT)
    args = ap.parse_args(argv)
    bundle, zips = build(args.data)
    args.out.write_text(json.dumps(bundle, separators=(",", ":")) + "\n")
    args.zips_out.write_text(json.dumps(zips, separators=(",", ":")) + "\n")
    print(f"{bundle['records']:,} records, {len(bundle['states'])} states, wrote {args.out}")
    print(f"{len(zips['zips']):,} ZIP codes, wrote {args.zips_out} ({args.zips_out.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
