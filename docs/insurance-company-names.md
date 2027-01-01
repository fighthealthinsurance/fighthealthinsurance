# Insurance company names

Denials and shared plan documents hold the insurer as text, with a link to an
`InsuranceCompany` beside it (`insurance_company_obj`). The link is what finds
the company's policies, prior authorization rules and appeal addresses.

`python manage.py normalize_insurance_companies` fills missing links. It is a
dry run unless you pass `--apply`. A CronJob
(`k8s/normalize-insurance-companies-cronjob.yaml`) applies it daily at 09:37
UTC. It prints counts and our own company names, never what a person typed.

## What gets linked

A name is linked when it means exactly one company, tried in this order:

1. a company's exact name, ignoring case
2. what staff decided for that name
3. a company's name, ignoring punctuation and how "Blue Cross Blue Shield" is
   written
4. a company's alt name, the same way
5. either of those without spaces, "of" and plan types: "United Health Care PPO"
6. a company's `regex`, only when the row's denial letter names that same company
   and no other insurer

Any other name that only fits a `regex` waits for staff, with that company under
"Closest". The patterns are written to find a company in a whole letter, so in a
short name they also fit others: "Medicade" fit Medica's.

Left alone:

- links that are already set, and the text itself
- a company the person cleared on the review page
- plan documents whose insurer staff set, or that was copied from an appeal and
  not yet checked against the file
- rows whose plan belongs to a different company
- names staff ignored, or whose decision they undid

### "BCBS" or "Blue Cross" on its own

Many separate companies share the brand, so the name alone says nothing. For
those rows the job reads the denial letter:

- the letter names one Blue Cross or Blue Shield company on our list: linked
- it names one we don't have, such as "Blue Cross of Idaho": that name waits
  for staff, and the decision links these rows too
- it names none, or several: left alone, and counted in the job's output

Plan documents have no denial letter, so theirs are left alone.

## Names we can't match

These wait at `/timbit/help/insurance_companies` (staff dashboard, "Insurance
Company Names"), most rows first. Staff can match a name to a company, add a
new company, or ignore it. The rows are linked at once, and later rows with the
same name are linked by the next run. Undo is on the same page: the name
then waits until staff decide again. A company added by mistake stays on the
list until it is deleted in Django admin.

A name, waiting or decided, is deleted on the next run once no row gives it, for
example after a data removal request. If someone gives it again, staff are asked
again. The exception is a decided Blue Cross or Blue Shield name of the kind read
from letters, such as "Blue Cross of Idaho": it holds nothing a person typed, and
the rows it came from may say only "BCBS".

## Companies staff add

They get ids from 10000 up. Each deploy reloads
`fixtures/insurance_companies.yaml` by id, so a company on a low id could be
overwritten by a later fixture entry. For the same reason a match is stored in
`InsuranceCompanyNameReview`, not as an alt name on the company.

To move a staff-added company into the fixture, keep its id and add the id to
`PROMOTED_IDS` in `tests/parallel/test_insurance_company_names.py`. The same name
under a new id breaks the unique name and fails the deploy's `loaddata`.

## At intake

When a letter is read (`DenialCreatorHelper._match_insurance_company`), the
company it is from is the one the name a model read from it means, as long as the
letter names no other insurer. Otherwise a model is asked to pick from the
likeliest companies, and can answer none of them: another name in the letter can
be a hospital's, an affiliate's or other coverage's. A `regex` only makes a
company one of those choices. What is stored addresses the appeal and can supply
its fax number, so when it isn't settled the match stays empty.

With no model to ask, the only insurer the letter names is used, a subsidiary
over its parent: "UMR, a UnitedHealthcare Company" is UMR.

The review page then shows the likeliest companies, the matched one first, with
the whole list under "Another company". When the person changes the name or the
company, the other follows it, and the old company's plan and published fax
number go (`FindNextStepsHelper._settle_insurer`).
