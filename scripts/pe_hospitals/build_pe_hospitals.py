"""Build static/pe_hospitals.json: hospitals that reported a private equity owner.

The Avoiding the Bills page lists these. The source is Medicare's own file of
hospital owners, where each hospital answers whether an owner is a private
equity company. Download the two CSVs of the same month from data.cms.gov:

    Hospital All Owners:
    https://data.cms.gov/provider-characteristics/hospitals-and-other-facilities/hospital-all-owners
    Hospital Enrollments:
    https://data.cms.gov/provider-characteristics/hospitals-and-other-facilities/hospital-enrollments

Then, with the date in the files' names:

    python scripts/pe_hospitals/build_pe_hospitals.py \\
        --owners Hospital_Owners_2026.11.12.csv \\
        --enrollments Hospital_Enrollments_2026.11.12.csv --as-of 2026-11-12

It prints what it kept so a person can compare it with the last build before
committing. This runs by hand, not in the app: the site only reads the JSON.

The answer is self-reported and known to miss many hospitals (some name a
private equity fund as an owner and still answer no). The page says so; this
script reports what the file says and never adds a hospital from elsewhere.
"""

import argparse
import csv
import datetime
import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent.parent
DEFAULT_OUT = REPO / "fighthealthinsurance" / "static" / "pe_hospitals.json"

PE_FLAG = "PRIVATE EQUITY COMPANY - OWNER"
# A lender (mortgage or security interest) is in the owners file too, but
# holding a mortgage isn't owning the hospital.
OWNERSHIP_ROLES = {
    "5% OR GREATER DIRECT OWNERSHIP INTEREST",
    "5% OR GREATER INDIRECT OWNERSHIP INTEREST",
    "GENERAL PARTNERSHIP INTEREST",
    "LIMITED PARTNERSHIP INTEREST",
}
KINDS = (
    ("SUBGROUP - ACUTE CARE", "General hospital"),
    ("SUBGROUP - GENERAL", "General hospital"),
    ("SUBGROUP - LONG-TERM", "Long-term care hospital"),
    ("SUBGROUP - REHABILITATION", "Rehabilitation hospital"),
    ("SUBGROUP - REHABILITATION UNIT", "Rehabilitation hospital"),
    ("SUBGROUP - PSYCHIATRIC", "Psychiatric hospital"),
)

# The file is in capitals. These stay in capitals or take their own spelling;
# the misspelling and the names cut off at 60 characters are the file's.
SPELLINGS = {
    "COXHEALTH": "CoxHealth",
    "TRUSTPOINT": "TrustPoint",
    "HOSPTIAL": "Hospital",
    "INTL": "International",
    "OPPS": "Opportunities",
}
CAPITALS = {
    "LP",
    "LLC",
    "WCAS",
    "DFP",
    "DK",
    "DKLDOI",
    "LDOI",
    "PHS",
    "GC",
    "BT",
    "AIV",
}
SMALL_WORDS = {"of", "the", "and", "at", "for"}
COMPANY_SUFFIX = re.compile(r",? (LLC|Inc|LP)$")
ROMAN = re.compile(r"[IVX]+(-[A-Z])?")
CUT_OFF = {"FUND IV L": "FUND IV LP"}


def tidy(name: str) -> str:
    """The file's all-capitals name, in ordinary capitalization."""
    name = " ".join(name.split())
    for cut, whole in CUT_OFF.items():
        if name.endswith(cut):
            name = name.removesuffix(cut) + whole
    words = []
    for word in name.split(" "):
        bare = word.strip(",.")
        if bare in SPELLINGS:
            words.append(word.replace(bare, SPELLINGS[bare]))
        elif bare in CAPITALS or ROMAN.fullmatch(bare):
            words.append(word)
        elif words and word.lower() in SMALL_WORDS:
            words.append(word.lower())
        else:
            words.append("-".join(part.capitalize() for part in word.split("-")))
    return " ".join(words)


def is_unit(ccn: str) -> bool:
    """Whether a CMS certification number is a unit inside another hospital.

    Units (a hospital's psychiatric or rehabilitation wing) have a letter
    where a hospital has a digit, and enroll beside the hospital itself.
    """
    return not ccn.isdigit()


def kind_of(enrollment: dict[str, str]) -> str:
    for column, kind in KINDS:
        if enrollment.get(column) == "Y":
            return kind
    return "Hospital"


def build(
    owners: list[dict[str, str]], enrollments: list[dict[str, str]]
) -> list[dict[str, object]]:
    pe_owners: dict[str, set[str]] = {}
    for row in owners:
        if row[PE_FLAG] == "Y" and row["ROLE TEXT - OWNER"] in OWNERSHIP_ROLES:
            pe_owners.setdefault(row["ENROLLMENT ID"], set()).add(
                tidy(row["ORGANIZATION NAME - OWNER"])
            )
    hospitals = []
    for enrollment in enrollments:
        names = pe_owners.get(enrollment["ENROLLMENT ID"])
        if not names or is_unit(enrollment["CCN"]):
            continue
        hospitals.append(
            {
                "ccn": enrollment["CCN"],
                "name": COMPANY_SUFFIX.sub(
                    "",
                    tidy(
                        enrollment["DOING BUSINESS AS NAME"]
                        or enrollment["ORGANIZATION NAME"]
                    ),
                ),
                "city": tidy(enrollment["CITY"]),
                "state": enrollment["STATE"],
                "kind": kind_of(enrollment),
                "owners": sorted(names),
            }
        )
    hospitals.sort(key=lambda h: (h["state"], h["city"], h["name"]))
    return hospitals


def read_csv(path: pathlib.Path) -> list[dict[str, str]]:
    with path.open(encoding="latin-1", newline="") as f:
        return list(csv.DictReader(f))


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--owners", type=pathlib.Path, required=True)
    parser.add_argument("--enrollments", type=pathlib.Path, required=True)
    parser.add_argument("--as-of", type=datetime.date.fromisoformat, required=True)
    parser.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    hospitals = build(read_csv(args.owners), read_csv(args.enrollments))
    if not hospitals:
        print("No hospital matched: has CMS renamed a column?", file=sys.stderr)
        return 1
    args.out.write_text(
        json.dumps({"as_of": args.as_of.isoformat(), "hospitals": hospitals}, indent=1)
        + "\n"
    )
    for hospital in hospitals:
        print(f"{hospital['state']}  {hospital['name']} ({hospital['city']})")
    print(f"{len(hospitals)} hospitals written to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
