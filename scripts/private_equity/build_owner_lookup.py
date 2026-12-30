"""Build static/owner_lookup/<STATE>.json: every Medicare nursing home,
hospital, hospice and home health agency in a state with the owner type it
reported, for the lookup on Who owns your care.

Usage: python -I scripts/private_equity/build_owner_lookup.py --raw-dir DIR

A row is [kind, name, city, owner type, sign, enrollments], plus Medicare's
provider number when two records share a name and city but differ in type or
sign, so a reader can tell them apart. Kind is N, H, C or A. Owner type is build_bundle.owner_type's letter. Sign is 1 when the
private equity lookup lists the same enrollment with a sign today. No owner is
named. Run build_lookup.py first: the signs come from it.
"""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_bundle import SETTINGS, STATES, file_date, load_government_text, newest, owner_type, read  # noqa: E402

STATIC = Path(__file__).resolve().parents[2] / "fighthealthinsurance" / "static"
OUT = STATIC / "owner_lookup"
LOOKUP = STATIC / "private_equity_lookup.json"
VERSION = "version.json"
LETTER = {"nursing_homes": "N", "hospitals": "H", "hospices": "C", "home_health": "A"}
# Short words with no vowel that aren't written in capitals. "Mt" for Mount
# always has a word after it, so one that ends a name is Montana's MT.
NOT_CAPITALS = {"St", "Mt", "Ft", "Dr", "Jr", "Sr"}


def tidy(text: str) -> str:
    """Title case for an all-capitals record, keeping "Children's", "St" and "LLC"."""
    words = []
    titled = text.title().split(" ")
    for i, word in enumerate(titled):
        montana = word == "Mt" and 0 < i == len(titled) - 1
        word = re.sub(r"'S\b", "'s", word)
        # No vowel: an abbreviation such as LLC or LP, not a word.
        if (montana or word not in NOT_CAPITALS) and 1 < len(word) <= 4 and word.isalpha() and not re.search(r"[AEIOUYaeiouy]", word):
            word = word.upper()
        words.append(word)
    return " ".join(words)


def shown_name(row: dict) -> str:
    return tidy(row["DOING BUSINESS AS NAME"] or row["ORGANIZATION NAME"])


def merge(counts: Counter) -> list[list]:
    """Rows for one state. Records that share kind, name, city, type and sign
    become one row. Where a name and city carry different answers, each row
    keeps its provider number."""
    groups: dict[tuple, Counter] = {}
    for (kind, name, city, owner, sign, ccn), n in counts.items():
        groups.setdefault((kind, name, city), Counter())[(owner, sign, ccn)] += n
    rows = []
    for (kind, name, city), answers in groups.items():
        if len({(owner, sign) for owner, sign, _ in answers}) == 1:
            owner, sign, _ = next(iter(answers))
            rows.append([kind, name, city, owner, sign, sum(answers.values())])
        else:
            rows += [[kind, name, city, owner, sign, n, ccn] for (owner, sign, ccn), n in answers.items()]
    return rows


def rows_by_state(key: str, enrollments: Path, government_text: dict[str, str], signs: set) -> dict[str, Counter]:
    """State to a count of enrollments for each (kind, name, city, type, sign, provider number)."""
    seen: set[str] = set()
    out: dict[str, Counter] = {}
    for r in read(enrollments):
        # Hospital units (psychiatric, rehabilitation, swing bed) have a letter in their number.
        if key == "hospitals" and not r["CCN"].isdigit():
            continue
        if r["STATE"] not in STATES or r["ENROLLMENT ID"] in seen:
            continue
        seen.add(r["ENROLLMENT ID"])
        kind, name, city = LETTER[key], shown_name(r), tidy(r["CITY"])
        sign = 1 if r["ENROLLMENT ID"] in signs else 0
        out.setdefault(r["STATE"], Counter())[(kind, name, city, owner_type(r, government_text), sign, r["CCN"])] += 1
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
            states[st] += merge(counts)
    args.out.mkdir(exist_ok=True)
    total = 0
    digest = hashlib.sha256()
    for st, rows in states.items():
        rows.sort(key=lambda r: (r[1], r[2], r[0], r[3], r[4], r[6:]))
        total += len(rows)
        text = json.dumps({"as_of": as_of, "providers": rows}, separators=(",", ":"), ensure_ascii=False) + "\n"
        digest.update(st.encode() + text.encode())
        (args.out / f"{st}.json").write_text(text)
    # What the page adds to each file's address, so a changed file is fetched again.
    (args.out / VERSION).write_text(json.dumps({"version": digest.hexdigest()[:12]}) + "\n")
    sizes = [f.stat().st_size for f in args.out.glob("??.json")]
    print(f"{total:,} rows in {len(states)} files, {sum(sizes):,} bytes, largest {max(sizes):,}")


if __name__ == "__main__":
    main()
