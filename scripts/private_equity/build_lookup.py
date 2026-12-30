"""Build static/private_equity_lookup.json: providers with a private equity signal.

Usage: python -I scripts/private_equity/build_lookup.py --raw-dir DIR
           --reviewed reviewed_owners.csv --hospital-deals deals.csv

Providers with a sign today, and hospitals with a past buyout, are listed; the
page says no sign was found for the rest. A firm is named only when
confirmed_firms.csv (beside this script) has a source for that firm and the
company it owns, and owner_overrides.csv doesn't say this provider belongs to
another of the firm's companies. See README.md.
"""

import argparse
import csv
import datetime
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))  # so `python -I` finds build_bundle beside this file

from build_bundle import PE, SETTINGS, file_date, load_government_text, newest, owner_type, read  # noqa: E402

OUT = HERE.parents[1] / "fighthealthinsurance" / "static" / "private_equity_lookup.json"
CONFIRMED = HERE / "confirmed_firms.csv"
CHECKS = HERE / "deal_checks.csv"
CHAINS = HERE / "chain_names.csv"
LINK_FIXES = HERE / "link_fixes.csv"
OVERRIDES = HERE / "owner_overrides.csv"

# Roles that are ownership, not management, a mortgage or a board seat.
OWNER_ROLES = ("OWNERSHIP", "PARTNERSHIP INTEREST")
# Reviewed fund kinds that count as private equity here.
PE_KINDS = ("buyout", "growth")
# Nursing homes are left out: fund names on their records find almost none.
LOOKUP_SETTINGS = [s for s in SETTINGS if s[0] != "nursing_homes"]
LETTER = {"hospitals": "H", "hospices": "C", "home_health": "A"}
# The research list's deal and exit types, as one letter each in the bundle.
# Exits are tracked for buyouts only; "" is an exit the list doesn't give.
DEAL_TYPES = {"LBO": "L", "Growth Equity": "G", "PIPE": "P"}
EXIT_TYPES = {"Ongoing": "O", "IPO": "I", "PE-to-PE": "P", "M&A": "M", "Bankruptcy": "B", "Closure": "C", "": ""}
YEARS = range(1990, 2100)


def load_confirmed(path: Path) -> dict[tuple[str, str], str]:
    """(firm, company it owns) to the source we read, for current owners only."""
    out: dict[tuple[str, str], str] = {}
    for r in csv.DictReader(path.open(newline="")):
        if r["status"] == "CONFIRMED_CURRENT" and r["read_directly"] == "yes":
            pair, url = (r["firm"].strip(), r["portfolio_company"].strip()), r["source_url"].strip()
            if not all(pair) or not url.startswith("https://") or any(ch.isspace() for ch in url):
                raise SystemExit(f"{path.name}: {pair} needs a firm, a company and an https source")
            if out.setdefault(pair, url) != url:
                raise SystemExit(f"{path.name}: {pair} is listed twice with different sources")
    return out


STAKES = ("majority", "joint", "minority", "public")


def load_stakes(path: Path) -> dict[tuple[str, str], dict]:
    """What the source says about a confirmed firm's share: majority, joint,
    minority or public (a shareholder in a listed company), and who it owns
    the company with. Left out when the source doesn't say."""
    out: dict[tuple[str, str], dict] = {}
    for r in csv.DictReader(path.open(newline="")):
        more = {}
        if r.get("stake", "") in STAKES:
            more["stake"] = r["stake"]
        if r.get("with", "").strip():
            more["with"] = r["with"].strip()
        if more:
            out[(r["firm"].strip(), r["portfolio_company"].strip())] = more
    return out


def confirmed_pairs(row: dict, confirmed: dict, names: str = "") -> list[tuple[str, str]]:
    """The confirmed (firm, company) pairs behind a reviewed owner, or none if
    any company it is tied to is unconfirmed or unknown. A fund tied to several
    companies names one only when the provider's own name carries its name."""
    companies = [c.strip() for c in row.get("portfolio_company", "").split(";") if c.strip()]
    pairs = [(row["firm"], c) for c in companies]
    if not pairs or not all(p in confirmed for p in pairs):
        return []
    if len(pairs) == 1:
        return pairs
    words = set(re.findall(r"[a-z0-9]+", names.lower()))
    return [p for p in pairs if len(key := p[1].split()[0].lower()) >= 5 and key in words]


def load_exited(path: Path | None) -> set[tuple[str, str]]:
    """(firm, company) pairs a source shows the firm has sold: no sign at all."""
    if path is None:
        return set()
    return {(r["firm"], r["portfolio_company"]) for r in csv.DictReader(path.open(newline="")) if r["status"] == "EXITED"}


def load_reviewed(path: Path) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in csv.DictReader(path.open(newline="")):
        if r["verdict"] != "PE_FIRM_FUND" or r["kind"] not in PE_KINDS:
            continue
        same = lambda a: (a["firm"], a.get("portfolio_company", ""))  # noqa: E731
        if same(out.setdefault(r["associate_id_owner"], r)) != same(r):
            raise SystemExit(f"{path.name}: owner {r['associate_id_owner']} is reviewed twice with different answers")
    return out


def load_overrides(path: Path | None) -> dict[tuple[str, str], dict]:
    """(enrollment, firm) to our correction, for a provider whose fund rows
    don't mean what the reviewed owners file says. "unnamed": the firm is an
    owner, but not through this company, so the company isn't named.
    "no_sign": the firm sold long ago and its rows are leftovers."""
    out: dict[tuple[str, str], dict] = {}
    if path is None:
        return out
    for r in csv.DictReader(path.open(newline="")):
        key = (r["enrollment_id"], r["firm"])
        bad = lambda why: SystemExit(f"{path.name}: {key} {why}")  # noqa: E731
        if any(v != v.strip() for v in r.values()):
            raise bad("has a value with spaces around it")
        if key in out or not all(key):
            raise bad("is repeated, or has no enrollment or firm")
        if r["action"] not in ("unnamed", "no_sign"):
            raise bad("has an unknown action")
        # "no_sign" covers the firm whatever the company, so it names none.
        if (r["action"] == "unnamed") != bool(r["portfolio_company"]):
            raise bad("needs a company for unnamed, and none for no_sign")
        if not r["reason"] or not _link(r["source_url"]):
            raise bad("needs a reason and an https source")
        out[key] = r
    return out


def load_checks(path: Path | None) -> dict[tuple[str, str], dict]:
    """Our own review of the research list: (deal id, CCN or "" for the whole
    deal) to what we checked, or why we leave the row out."""
    out: dict[tuple[str, str], dict] = {}
    if path is None:
        return out
    for r in csv.DictReader(path.open(newline="")):
        key = (r["deal_id"], r["ccn"])
        bad = lambda why: SystemExit(f"{path.name}: {key} {why}")  # noqa: E731
        if any(v != v.strip() for v in r.values()):
            raise bad("has a value with spaces around it")
        if key in out or not re.fullmatch(r"D-\d+", r["deal_id"]) or not re.fullmatch(r"[0-9A-Z]*", r["ccn"]):
            raise bad("is repeated or is not a deal id and a Medicare number")
        if r["deal"] not in ("", "checked", "left_out") or r["next"] not in ("", "checked", "differs") or not (r["deal"] or r["next"]):
            raise bad("has an unknown or empty answer")
        if r["deal"] == "left_out" and (not r["reason"] or r["next"]):
            raise bad("is left out with no reason, or also says what came next")
        if r["deal"] == "checked" and not _link(r["source_url"]):
            raise bad("is checked with no source")
        if r["next"] and not _link(r["next_source_url"]):
            raise bad("says what came next with no source for it")
        out[key] = r
    return out


def load_chains(path: Path | None, checks: dict) -> dict[str, tuple[str, str]]:
    """Deal id to (role, hospital chain's name), for the deals where we name
    the chain: "ran" the hospitals, or was the system "bought". Only a deal
    we checked as a whole can carry a name."""
    out: dict[str, tuple[str, str]] = {}
    if path is None:
        return out
    for r in csv.DictReader(path.open(newline="")):
        deal = r["deal_id"]
        if deal in out or r["role"] not in ("ran", "bought") or not r["name"] or r["name"] != r["name"].strip() or not _link(r["source_url"]):
            raise SystemExit(f"{path.name}: bad or repeated row for {deal!r}")
        if checks.get((deal, ""), {}).get("deal") != "checked":
            raise SystemExit(f"{path.name}: {deal} names a chain but the deal is not checked")
        out[deal] = (r["role"], r["name"])
    return out


def _check(checks: dict, row: dict) -> dict:
    """The review that covers one hospital's row: its own, else the deal's.
    "own" says which, since a deal-wide check never looked at this hospital."""
    own = checks.get((row["deal_id"], row["hospital_cms_id"]))
    return {**(own or checks.get((row["deal_id"], "")) or {}), "own": own is not None}


def held_hospitals(path: Path, checks: dict | None = None) -> dict[str, str]:
    """CCN to deal year, for hospitals the research list marks as still held."""
    out = {}
    for r in csv.DictReader(path.open(newline="")):
        # Left out, or a source differs on "still held": no sign of today's owner.
        review = _check(checks or {}, r)
        if review.get("deal") == "left_out" or review.get("next") == "differs":
            continue
        if r["deal_type"] == "LBO" and r["deal_exit_type"] == "Ongoing":
            if out.setdefault(r["hospital_cms_id"], r["deal_year"]) != r["deal_year"]:
                # Bought twice and still held: show the latest sale.
                out[r["hospital_cms_id"]] = max(out[r["hospital_cms_id"]], r["deal_year"])
    return out


def _year(text: str, what: str, row: dict) -> int:
    if not text.isdigit() or int(text) not in YEARS:
        raise SystemExit(f"hospital deals: {what} {text!r} is not a year ({row['hospital_name']})")
    return int(text)


def _serial_year(text: str, row: dict) -> int | None:
    """The year of a spreadsheet date (days since 1899-12-30), or None if blank."""
    if not text:
        return None
    try:
        day = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(float(text)))
    except (ValueError, OverflowError):
        raise SystemExit(f"hospital deals: exit date {text!r} is not a date ({row['hospital_name']})") from None
    return _year(str(day.year), "exit year", row)


def _link(text: str) -> str:
    """A source link, or "" for anything that is not a plain https address."""
    url = text.strip()
    return url if re.fullmatch(r"https://[^\s/]+\.[^\s/]+(/\S*)?", url) else ""


def load_link_fixes(path: Path | None) -> dict[str, str]:
    """A dead link in the research list to the page we show in its place, or
    to "" when we have none and show no link."""
    out: dict[str, str] = {}
    if path is None:
        return out
    for r in csv.DictReader(path.open(newline="")):
        old, new = r["old_url"], r["new_url"]
        if not old or old in out or _link(old) != old or "#" in old or (new and _link(new) != new) or not r["reason"].strip():
            raise SystemExit(f"{path.name}: bad or repeated row for {old!r}")
        out[old] = new
    return out


def hospital_history(path: Path, checks: dict | None = None, chains: dict | None = None, link_fixes: dict | None = None) -> tuple[dict[str, list[dict]], dict]:
    """CCN to every buyout the research list records for that hospital, oldest
    first, and a summary of the whole list (hospitals with no CCN match too).
    Stakes and other investments are counted, not shown."""
    checks, chains, fixes = checks or {}, chains or {}, link_fixes or {}

    def source(text: str) -> str:
        # Some of the list's links end in "#:~:text=...", which marks a passage on the same page.
        url = _link(text)
        return fixes.get(url.split("#")[0], url)

    named = 0
    by_ccn: dict[str, list[dict]] = defaultdict(list)
    rows = list(csv.DictReader(path.open(newline="")))
    buyouts, others, no_link = Counter(), Counter(), 0
    left_out = checked = checked_own = no_next = still_held = differs = 0
    shown_hospitals, checked_deals = set(), set()
    for r in rows:
        if r["deal_type"] not in DEAL_TYPES or r["deal_exit_type"] not in EXIT_TYPES:
            raise SystemExit(f"hospital deals: unknown type {r['deal_type']!r} / {r['deal_exit_type']!r} ({r['hospital_name']})")
        year = _year(r["deal_year"], "deal year", r)
        deal = {"y": year, "t": DEAL_TYPES[r["deal_type"]]}
        review = _check(checks, r)
        if review.get("deal") == "left_out":
            left_out += 1
            continue
        if deal["t"] != "L":
            others[year] += 1
            continue
        buyouts[year] += 1
        shown_hospitals.add(r["hospital_id"])
        if review.get("deal") == "checked":
            # 2: the source names this hospital. 1: it covers the deal as a whole.
            checked += 1
            checked_own += review["own"]
            checked_deals.add(r["deal_id"])
            deal["k"] = 2 if review["own"] else 1
            if r["deal_id"] in chains:
                # cr: "r" the chain ran the hospitals, "b" it was the system bought.
                deal["cr"], deal["cn"] = chains[r["deal_id"]][0][0], chains[r["deal_id"]][1]
                named += 1
            if review["next"] == "checked":
                deal["kx"] = 1
        if review.get("next") == "differs":
            # A source we read differs on what came next: show none of it.
            _serial_year(r["deal_exit_date"], r)
            differs += 1
            deal["xd"] = 1
        else:
            deal["xt"] = EXIT_TYPES[r["deal_exit_type"]]
            exit_year = _serial_year(r["deal_exit_date"], r)
            if exit_year is not None and exit_year < year:
                raise SystemExit(f"hospital deals: exit before the deal ({r['hospital_name']}, {year})")
            if exit_year is not None and deal["xt"] in ("", "O"):
                raise SystemExit(f"hospital deals: an exit date with no exit type ({r['hospital_name']}, {year})")
            if exit_year is not None:
                deal["x"] = exit_year
            if source(r["deal_exit_link"]) and deal["xt"] not in ("", "O"):
                deal["xl"] = source(r["deal_exit_link"])
            still_held += deal["xt"] == "O"
            no_next += deal["xt"] == ""
        bought = source(r["deal_closing_link"]) or source(r["deal_announcement_link"])
        if bought:
            deal["a"] = bought
        else:
            no_link += 1
        if r.get("lbo_ambigious_flag") == "1":
            deal["u"] = 1
        if deal not in by_ccn[r["hospital_cms_id"]]:
            by_ccn[r["hospital_cms_id"]].append(deal)
    for deals in by_ccn.values():
        deals.sort(key=lambda d: (d["y"], d["t"], d.get("x", 0)))
    years = sorted(set(buyouts) | set(others))
    summary = {
        "hospitals": len({r["hospital_id"] for r in rows}),
        "rows": len(rows),
        "buyout_rows": sum(buyouts.values()),
        "other_rows": sum(others.values()),
        "buyout_hospitals": len(shown_hospitals),
        "still_held_rows": still_held,
        "no_next_rows": no_next,
        "left_out_rows": left_out,
        "checked_rows": checked,
        "checked_hospital_rows": checked_own,
        "checked_deals": len(checked_deals),
        "next_differs_rows": differs,
        "chain_named_rows": named,
        "chain_named_deals": len(chains),
        "no_purchase_link": no_link,
        "first_year": years[0],
        "last_year": years[-1],
        "years": [[y, buyouts[y], others[y]] for y in range(years[0], years[-1] + 1)],
    }
    return dict(by_ccn), summary


def name_case(text: str) -> str:
    """Title case for an all-capitals record, keeping "Mary's" as it is."""
    return re.sub(r"'S\b", "'s", text.title())


def build(raw: Path, reviewed: dict, confirmed: dict, exited: set, held: dict, history: dict | None = None, stakes: dict | None = None, overrides: dict | None = None) -> dict:
    providers, counts = [], {}
    history, overrides = history or {}, overrides or {}
    deals: list[dict] = []
    order = {pair: i for i, pair in enumerate(sorted(confirmed))}
    government_text = load_government_text()
    for key, label, owners_prefix, enroll_prefix in LOOKUP_SETTINGS:
        owners, enrollments = newest(raw, owners_prefix), newest(raw, enroll_prefix)
        if file_date(owners) != file_date(enrollments):
            raise SystemExit(f"{owners.name} and {enrollments.name} are different releases")
        info = {}
        for r in read(enrollments):
            if key == "hospitals" and not r["CCN"].isdigit():
                continue
            shown = lambda a: (a["ORGANIZATION NAME"], a["DOING BUSINESS AS NAME"], a["CITY"], a["STATE"], a["CCN"])  # noqa: E731
            if shown(info.setdefault(r["ENROLLMENT ID"], r)) != shown(r):
                raise SystemExit(f"{enrollments.name}: enrollment {r['ENROLLMENT ID']} is listed twice with different details")
        firms, unnamed, said_yes = defaultdict(set), set(), set()
        for r in read(owners):
            e = r["ENROLLMENT ID"]
            if e not in info or not any(role in r["ROLE TEXT - OWNER"] for role in OWNER_ROLES):
                continue
            if r[PE] == "Y":
                said_yes.add(e)
            row = reviewed.get(r["ASSOCIATE ID - OWNER"])
            if row is None or (row["firm"], row.get("portfolio_company", "").strip()) in exited:
                continue
            override = overrides.get((e, row["firm"]), {})
            if override.get("action") == "no_sign":
                continue
            pairs = confirmed_pairs(row, confirmed, f"{info[e]['DOING BUSINESS AS NAME']} {info[e]['ORGANIZATION NAME']}")
            if override:
                pairs = [p for p in pairs if p[1] != override["portfolio_company"]]
            if pairs:
                firms[e].update(pairs)
            else:
                unnamed.add(e)
        on_list = {e for e, r in info.items() if key == "hospitals" and r["CCN"] in held}
        past = {e for e, r in info.items() if key == "hospitals" and r["CCN"] in history}
        signs = set(firms) | unnamed | said_yes | on_list
        tally = {"named": 0, "estimated": 0, "said_yes": len(said_yes), "on_list": len(on_list), "signs": len(signs)}
        if key == "hospitals":
            tally.update(history=len(past), history_only=len(past - signs))
        for e in sorted(signs | past, key=lambda e: (info[e]["STATE"], info[e]["DOING BUSINESS AS NAME"] or info[e]["ORGANIZATION NAME"], info[e]["CITY"], e)):
            r = info[e]
            p = {
                "t": LETTER[key],
                "n": name_case(r["DOING BUSINESS AS NAME"] or r["ORGANIZATION NAME"]),
                "c": name_case(r["CITY"]),
                "s": r["STATE"],
            }
            if e in signs:
                # Owner type on the same record, for the "for-profit, with a sign" count.
                p["w"] = owner_type(r, government_text)
                # Medicare's enrollment number, so other bundles can match this exact record.
                p["i"] = e
            if r["DOING BUSINESS AS NAME"] and r["ORGANIZATION NAME"] != r["DOING BUSINESS AS NAME"]:
                p["o"] = name_case(r["ORGANIZATION NAME"])
            if e in firms:
                p["f"] = [order[pair] for pair in sorted(firms[e])]
                tally["named"] += 1
            elif e in unnamed:
                p["e"] = 1
                tally["estimated"] += 1
            if e in said_yes:
                p["y"] = 1
            if e in on_list:
                p["k"] = held[r["CCN"]]
            if e in past:
                p["h"] = []
                for deal in history[r["CCN"]]:
                    if deal not in deals:
                        deals.append(deal)
                    p["h"].append(deals.index(deal))
            providers.append(p)
        counts[key] = {"label": label, "as_of": file_date(owners), "listed": sum(1 for p in providers if p["t"] == LETTER[key]), **tally}
    # Every confirmed pair is listed, so a provider's "f" is an index into it.
    firms_out = [{"firm": f, "company": c, "url": confirmed[(f, c)], **(stakes or {}).get((f, c), {})} for f, c in sorted(confirmed)]
    return {"counts": counts, "deals": deals, "firms": firms_out, "providers": providers}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-dir", type=Path, required=True)
    ap.add_argument("--reviewed", type=Path, required=True)
    ap.add_argument("--hospital-deals", type=Path, required=True)
    ap.add_argument("--confirmed", type=Path, default=CONFIRMED)
    ap.add_argument("--exited-from", type=Path, default=None)
    ap.add_argument("--deal-checks", type=Path, default=CHECKS)
    ap.add_argument("--chain-names", type=Path, default=CHAINS)
    ap.add_argument("--link-fixes", type=Path, default=LINK_FIXES)
    ap.add_argument("--overrides", type=Path, default=OVERRIDES)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    checks = load_checks(args.deal_checks)
    history, summary = hospital_history(args.hospital_deals, checks, load_chains(args.chain_names, checks), load_link_fixes(args.link_fixes))
    exited = load_exited(args.exited_from)
    bundle = build(
        args.raw_dir,
        load_reviewed(args.reviewed),
        load_confirmed(args.confirmed),
        exited,
        held_hospitals(args.hospital_deals, checks),
        history,
        load_stakes(args.confirmed),
        load_overrides(args.overrides),
    )
    bundle["hospital_deals"] = summary
    bundle["exited_pairs"] = len(exited)
    args.out.write_text(json.dumps(bundle, separators=(",", ":"), sort_keys=True) + "\n")
    for key, c in bundle["counts"].items():
        print(key, c)
    print(f"{len(bundle['providers']):,} providers, {len(bundle['firms'])} firms named, wrote {args.out} ({args.out.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
