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
   | `Hospital_Owners_*.csv`, `Hospital_Enrollments_*.csv` | Hospital All Owners, Hospital Enrollments | Monthly |
   | `Hospice_All_Owners_*.csv`, `Hospice_Enrollments_*.csv` | Hospice All Owners, Hospice Enrollments | Quarterly |
   | `HHA_All_Owners_*.csv`, `HHA_Enrollments_*.csv` | Home Health Agency All Owners, Home Health Agency Enrollments | Quarterly |

   data.cms.gov keeps only the latest version, so keep the files you used.

2. Build: `python -I scripts/private_equity/build_bundle.py --raw-dir DIR`

3. Reread the page. The Medicare charts, table and state rows come from the
   bundle. The estimates chart and table are written by hand in the template;
   the tests check that each bar matches its table row.

4. Deploy. The view reads the bundle once per process, so running workers keep
   the old numbers until they restart.

## What the counts mean

- One row per Medicare enrollment. Hospital units (psychiatric, rehabilitation,
  swing bed) enroll separately and have a letter in their CCN; they are left out.
- For-profit is `PROPRIETARY NONPROFIT` = `P` in the enrollments file.
- A provider "reports a private equity owner" when any row on its owners record
  has `PRIVATE EQUITY COMPANY - OWNER` = `Y`. The same goes for `REIT - OWNER`.
- A provider "answered" when any row on its owners record has `Y` or `N` for
  the private equity flag. It does not mean every owner answered.
- These flags are self-reported, incomplete and not checked by us. The page
  labels them "Self-reported, low" and never calls them a full count.
- Shares are out of all providers, so `kind_not_given` (no type recorded, or
  CMS's undefined `D`) counts against the for-profit share. The page shows it.
- `us` includes territories; `states_and_dc` and `by_state` do not. An
  enrollment listed twice with different state or type stops the build.
