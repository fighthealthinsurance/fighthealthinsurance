"""Build static/private_equity.json from CMS's public ownership files.

Usage: python -I scripts/private_equity/build_bundle.py --raw-dir DIR

Counts what each Medicare provider reported about itself and its owners. See
README.md for the files, what the flags mean and why they are incomplete.
"""

import argparse
import csv
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

OUT = (
    Path(__file__).resolve().parents[2]
    / "fighthealthinsurance"
    / "static"
    / "private_equity.json"
)

# key, label, owners file prefix, enrollments file prefix
SETTINGS = [
    ("nursing_homes", "Nursing homes", "SNF_All_Owners", "SNF_Enrollments"),
    ("hospitals", "Hospitals", "Hospital_All_Owners", "Hospital_Enrollments"),
    ("hospices", "Hospices", "Hospice_All_Owners", "Hospice_Enrollments"),
    ("home_health", "Home health agencies", "HHA_All_Owners", "HHA_Enrollments"),
]

# Another name CMS has used for the same file.
ALSO_NAMED = {"Hospital_All_Owners": ("Hospital_Owners",)}

STATES = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
).split()

PE = "PRIVATE EQUITY COMPANY - OWNER"
REIT = "REIT - OWNER"


def newest(raw: Path, prefix: str) -> Path:
    """The latest dated file for a prefix, e.g. SNF_All_Owners_2026.11.12.csv."""
    names = [f"{name}_*.csv" for name in (prefix, *ALSO_NAMED.get(prefix, ()))]
    files = [f for name in names for f in raw.glob(name)]
    if not files:
        raise SystemExit(f"missing {' or '.join(names)} in {raw}")
    # By the date, not the whole name: two prefixes don't sort by date.
    return max(files, key=lambda f: (file_date(f), f.name))


def file_date(path: Path) -> str:
    # CMS has reissued a file as ..._2026.07.31_update.csv.
    m = re.search(r"(\d{4})\.(\d{2})\.(\d{2})(?:_update)?\.csv$", path.name)
    if not m:
        raise SystemExit(f"no date in {path.name}")
    return "-".join(m.groups())


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read(path: Path):
    with path.open(encoding="latin-1", newline="") as f:
        yield from csv.DictReader(f)


GOVERNMENT_TEXT = Path(__file__).resolve().parent / "government_text.csv"


def load_government_text(path: Path = GOVERNMENT_TEXT) -> dict[str, str]:
    """Our reviewed reading of the free text a provider gave for an "other"
    organization type: the exact text to "government" or "unclear"."""
    out = {}
    for r in csv.DictReader(path.open(newline="")):
        if r["text"] in out or r["answer"] not in ("government", "unclear") or r["text"] != " ".join(r["text"].upper().split()):
            raise SystemExit(f"{path.name}: bad or repeated row {r['text']!r}")
        out[r["text"]] = r["answer"]
    return out


def owner_type(row: dict, government_text: dict[str, str]) -> str:
    """G government, P for-profit, N nonprofit, U a public-sounding body we
    could not settle, D not given. Government is read first: most public
    hospitals also report themselves as nonprofit."""
    structure = row.get("ORGANIZATION TYPE STRUCTURE", "")
    flag = row.get("PROPRIETARY NONPROFIT") or row.get("PROPRIETARY_NONPROFIT") or ""
    if structure == "GOVERNMENT":
        return "G"
    if structure == "OTHER":
        answer = government_text.get(" ".join(row.get("ORGANIZATION OTHER TYPE TEXT", "").upper().split()))
        if answer:
            return "G" if answer == "government" else "U"
    return flag if flag in ("P", "N") else "D"


def tally(key: str, owners: Path, enrollments: Path, government_text: dict[str, str] | None = None) -> dict:
    """Counts for the 50 states and D.C., by where the provider is, with the
    owner type read as owner_type reads it: the same providers and types as
    build_owner_types, so the two pages agree."""
    if government_text is None:
        government_text = load_government_text()
    providers = {}
    for r in read(enrollments):
        # Hospital units (psychiatric, rehabilitation, swing bed) have a letter in their number.
        if key == "hospitals" and not r["CCN"].isdigit():
            continue
        if r["STATE"] not in STATES:
            continue
        row = (r["STATE"], owner_type(r, government_text))
        # One enrollment listed twice with different facts would be counted by its last row.
        if providers.setdefault(r["ENROLLMENT ID"], row) != row:
            raise SystemExit(f"{enrollments.name}: {r['ENROLLMENT ID']} is listed twice with different state or type")

    answered, pe, reit = set(), set(), set()
    for r in read(owners):
        e = r["ENROLLMENT ID"]
        if e not in providers:
            continue
        if r[PE] in ("Y", "N"):
            answered.add(e)
        if r[PE] == "Y":
            pe.add(e)
        if r[REIT] == "Y":
            reit.add(e)

    def counts(ids) -> dict:
        ids = set(ids)
        kinds = Counter(providers[e][1] for e in ids)
        return {
            "providers": len(ids),
            "for_profit": kinds["P"],
            "nonprofit": kinds["N"],
            "government": kinds["G"],
            "kind_not_given": kinds["U"] + kinds["D"],
            "answered": len(ids & answered),
            "pe_reported": len(ids & pe),
            "reit_reported": len(ids & reit),
        }

    by_state = {}
    for st in STATES:
        by_state[st] = counts(e for e, (s, _) in providers.items() if s == st)
    return {"us": counts(providers), "by_state": by_state}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)

    bundle: dict = {"settings": [], "sources": []}
    for key, label, owners_prefix, enroll_prefix in SETTINGS:
        owners = newest(args.raw_dir, owners_prefix)
        enrollments = newest(args.raw_dir, enroll_prefix)
        if file_date(owners) != file_date(enrollments):
            raise SystemExit(
                f"{owners.name} and {enrollments.name} are different releases"
            )
        result = tally(key, owners, enrollments)
        bundle["settings"].append(
            {"key": key, "label": label, "as_of": file_date(owners), **result}
        )
        for p in (owners, enrollments):
            bundle["sources"].append(
                {"setting": key, "file": p.name, "sha256": sha256(p)}
            )
        us = result["us"]
        print(
            f"{label}: {us['providers']:,} providers, "
            f"{us['for_profit'] / us['providers']:.1%} for-profit, "
            f"{us['answered'] / us['providers']:.1%} answered, "
            f"{us['pe_reported']:,} report a private equity owner, "
            f"{us['reit_reported']:,} a real estate trust"
        )

    args.out.write_text(json.dumps(bundle, indent=1, sort_keys=True) + "\n")
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
