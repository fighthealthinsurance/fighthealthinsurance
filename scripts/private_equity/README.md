# Private equity page data

`/private-equity-in-health-care` shows published estimates (hand-written in the
template, each with its source) and counts from CMS's public ownership files.
The counts live in `fighthealthinsurance/static/private_equity.json`, which
`build_bundle.py` makes. Nothing here runs in the app.

## Refresh

1. Download the latest CSV of each dataset from data.cms.gov into one directory
   outside the repository, keeping CMS's file names:

   | Files | Dataset pages | Updated |
   |---|---|---|
   | `SNF_All_Owners_*.csv`, `SNF_Enrollments_*.csv` | Skilled Nursing Facility All Owners, Skilled Nursing Facility Enrollments | Monthly |
   | `Hospital_All_Owners_*.csv` (`Hospital_Owners_*.csv` in November 2026), `Hospital_Enrollments_*.csv` | Hospital All Owners, Hospital Enrollments | Monthly |
   | `Hospice_All_Owners_*.csv`, `Hospice_Enrollments_*.csv` | Hospice All Owners, Hospice Enrollments | Quarterly |
   | `HHA_All_Owners_*.csv`, `HHA_Enrollments_*.csv` | Home Health Agency All Owners, Home Health Agency Enrollments | Quarterly |

   Each dataset page offers the latest file. Earlier releases stay listed,
   with download links, in https://data.cms.gov/data.json. Keep the files you
   used anyway: `private_equity.json` records their names and checksums.

2. Build: `python -I scripts/private_equity/build_bundle.py --raw-dir DIR`

3. Reread the page. The Medicare charts, table and state rows come from the
   bundle. The estimates chart and table are written by hand in the template;
   the tests check that each bar matches its table row.

4. Deploy. The view reads the bundle once per process, so running workers keep
   the old numbers until they restart.

## What the counts mean

- One row per Medicare enrollment. Hospital units (psychiatric, rehabilitation,
  swing bed) enroll separately and have a letter in their CCN; they are left out.
- For-profit is `PROPRIETARY NONPROFIT` = `P` in the enrollments file, unless
  the provider is read as government or unclear first (see `owner_type`, below).
- A provider "reports a private equity owner" when any row on its owners record
  has `PRIVATE EQUITY COMPANY - OWNER` = `Y`. The same goes for `REIT - OWNER`.
- A provider "answered" when any row on its owners record has `Y` or `N` for
  the private equity flag. It does not mean every owner answered.
- These flags are self-reported, incomplete and not checked by us. The page
  labels them "Self-reported, low" and never calls them a full count.
- Shares are out of all providers, so `kind_not_given` (no type recorded,
  CMS's undefined `D`, or a public-sounding type we could not settle) counts
  against the for-profit share. The page shows it.
- Every count covers the 50 states and D.C., by where the provider is, with the
  owner type read by `owner_type`: the same providers and types as
  `owner_types.json`, so the two pages agree. `us` is the sum of `by_state`. An
  enrollment listed twice with different state or type stops the build.

## The provider lookup

`build_lookup.py` writes `static/private_equity_lookup.json`: hospitals,
hospices and home health agencies with a private equity sign. The page says
"no sign found, which is not a no" for everything else.

`confirmed_firms.csv` (here) is the list of firms the page names. A row needs
a source we opened that shows the firm owns the company today. `stake` is
majority, joint, minority, public (shares in a listed company) or unknown,
`with` names a co-owner, and `checked` is the day we read the source.

```
python -I scripts/private_equity/build_lookup.py --raw-dir DIR \
    --reviewed reviewed_owners.csv --hospital-deals deals.csv \
    [--exited-from research.csv]
```

- `--reviewed`: our review of owner names that look like private equity funds
  (owner id, verdict, firm, kind, company). It is kept outside this repo,
  because most of its firm names are unconfirmed.
- `confirmed_firms.csv` (here): the firm-and-company pairs we name, each with
  the page we read and a short quote from it. A firm is named on a provider
  only when every company its owner record is tied to is in this file.
  Everything else we matched shows as "estimated", with no firm name.
- `owner_overrides.csv` (here): providers where the reviewed file has the
  wrong company, one row per enrollment and firm. The reviewed file ties a
  fund to a company, but one fund can own several, and a firm's older funds
  own others. `unnamed` keeps the sign and drops the company's name;
  `no_sign` drops the firm's rows altogether, for a stake sold long ago that
  is still on the record. Each row has a reason and a source.
- `--exited-from`: pairs a source shows were sold; their owner records give no
  sign at all.
- `--hospital-deals`: the Kim and others deal list
  (github.com/sungilkim94/Kim-PE-Data) as CSV. Hospitals from buyouts it marks
  `Ongoing` are listed, matched by CCN.
- Only organizations with an ownership or partnership role are read. People
  are never read or written.

Before adding a row to `confirmed_firms.csv`, open the source yourself and look
for a later sale. Recheck the file at each refresh: ownership changes.

After a rebuild, compare the owner records of the providers that share a named
company. They normally list the same holding company, so one that lists a
different one is probably another of the firm's companies: correct the reviewed
file, or add the provider to `owner_overrides.csv`.

## Doctors' offices by state

`build_practices.py` writes `static/private_equity_practices.json` from Brown
University's Private Equity State Tracker data (doi:10.26300/xfj4-s836). The
download sits behind a short form on the tracker's page; save its
"Data (2015-2023)" sheet as CSV.

```
python -I scripts/private_equity/build_practices.py --data data.csv
```

It counts rows by state and kind of care, and leaves out the hospital rows.
Their only stated condition is to cite the tracker, which the page does.

## Hospital deal history, trends, ZIP codes and the state table

`build_lookup.py` also reads every row of the hospital deal list
(`hospital_history`). For a hospital in today's Medicare enrollment file it
stores each buyout the list records: the year, what came next and when. Rows
of other investments (stakes, growth equity) are counted in the summary and
not shown.

`deal_checks.csv` (here) is our own review of the list, one row per deal or
per hospital in a deal (`ccn` blank means every hospital in the deal).
`checked` means we opened a source about the deal (its announcement, approval
or completion) that names the buyer, or for a few a later one that says the
buyer owned the hospital. That the deal closed, and that the buyer was private
equity or owned by it, may come from another source we read. A row with a
`ccn` means the source names that hospital (for D-181, only its town); a
deal-wide row does not vouch for which hospitals were in the deal. `next` is
`checked` when a source (`next_source_url`) supports what the list says came after, and `differs`
when a source contradicts it: then what came next is not shown and a "still
held" row gives no sign of today's owner. `left_out` drops a row a source
did not support, with the reason, from every count.

`chain_names.csv` (here) names the hospital chain in a buyout, for deals
checked as a whole: `ran` when the chain ran the hospitals ("a buyout of
X"), `bought` when it was the system sold ("when X was sold"). The list's
own system names are not used: some are the seller, or an older name. A deal
with no row here is shown as the list has it and labelled unchecked.

`link_fixes.csv` (here) replaces dead links in the list with a page we opened.
A blank `new_url` drops the link. A `#` part on the list's link is ignored
when matching. Source links are kept only when they are plain https
addresses.

The bundle's `hospital_deals` block counts the list by year, less the rows we
leave out, for the chart of buyouts by year. A past deal is never counted as a
sign of today's owner: `signs` in `counts` leaves those hospitals out.

`build_practices.py` also writes `static/private_equity_practice_zips.json`:
for each ZIP code, the rows of Brown's data by kind of care and year. Rows
that repeat are kept as they are. ZIP codes are stored as numbers in the
sheet, so they are padded back to five digits.

The state table on the page is worked out in `views.py` from the bundles:
providers with a sign today, out of all providers of that kind in the same
CMS files. Brown's counts sit beside those shares and are never added in.

## Owner types: government, nonprofit, for-profit

`build_owner_types.py` writes `static/owner_types.json` (run `build_lookup.py`
first). For each kind of provider and each state it counts what the provider
reported to Medicare, read by `build_bundle.owner_type`:

- Government first: the organization type is `GOVERNMENT`, or it is `OTHER`
  and its free text is in `government_text.csv` as `government`. Most public
  hospitals also report themselves as nonprofit, so the nonprofit flag alone
  hides them.
- `government_text.csv` (here) is a hand-reviewed list of exact free-text
  values. `unclear` means the text sounds public but does not settle it
  ("STATE", "PUBLIC"); those providers are counted as unclear. Text that is
  not in the file keeps the provider's proprietary or nonprofit flag.
  California-style "public benefit corporation" is a private nonprofit and
  is left out on purpose.
- This is the owner of record, not who runs the place. In Texas and Indiana
  most nursing homes are enrolled under a public hospital district or county
  hospital while a company operates them.
- `for_profit_with_sign` counts providers recorded as for-profit that also
  show a sign of private equity in the lookup bundle, joined on the same
  enrollment record. Nursing homes have no such count: we assess no signs
  for them.

## The every-provider lookup

`build_owner_lookup.py` writes `static/owner_lookup/<STATE>.json`, one file a
state (run it last). Each row is one provider with its owner type and
whether the same Medicare enrollment shows a sign of private equity in the
lookup bundle. It names no owner. A state's rows add up to its counts in
`owner_types.json`; a test checks every state.
