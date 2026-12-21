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

1. what staff decided for that name
2. a company's name, ignoring case and punctuation
3. a company's alt name, the same way
4. a company's `regex`, when only one company's pattern fits

Left alone:

- links that are already set, and the text itself
- a company the person cleared on the review page
- plan documents whose insurer staff set, or that was copied from an appeal and
  not yet checked against the file
- rows whose plan belongs to a different company
- "BCBS", "Blue Cross" and the like on their own: many separate companies share
  the brand. The job counts them but does not queue them.

## Names we can't match

These wait at `/timbit/help/insurance_companies` (staff dashboard, "Insurance
Company Names"), most rows first. Staff can match a name to a company, add a
new company, or ignore it. The rows are linked at once, and later rows with the
same name are linked by the next run. Undo is on the same page.

A waiting name is deleted on the next run once no row gives it, for example
after a data removal request.

## Companies staff add

They get ids from 10000 up. Each deploy reloads
`fixtures/insurance_companies.yaml` by id, so a company on a low id could be
overwritten by a later fixture entry. For the same reason a match is stored in
`InsuranceCompanyNameReview`, not as an alt name on the company.

To move a staff-added company into the fixture, keep its id. The same name
under a new id breaks the unique name and fails the deploy's `loaddata`.
