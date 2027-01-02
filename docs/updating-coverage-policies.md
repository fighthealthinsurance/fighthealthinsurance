# Updating coverage policies during the year

Appeal letters use three hand-written tables of coverage rules. The law and the
policies behind them change all year, so they need rereading. This page says how
to find what changed, how to change an entry, and how to prepare one before it
takes effect.

| Table | Holds | Entry |
| --- | --- | --- |
| `service_coverage.py` | Federal rules for each kind of care: private, Medicare, Medicaid | `CoverageRule` |
| `medicaid_state_policies.py` | Each state's Medicaid policies | `StatePolicy` |
| `state_service_laws.py` | State laws for insured private plans | `StatePolicy` |

Prior authorization and utilization review laws are in `state_laws.py`, and
surprise-billing rules in `regulatory_citations.py`. What a letter does with all
of them is in [code-based-citations.md](code-based-citations.md).

None of this is in the database, so a change needs no migration. It goes live
with the next deploy.

## Find what changed

```bash
python manage.py check_coverage_sources
```

It takes about a minute, changes nothing, and prints three lists:

- **DATES**: entries that start or end soon, entries that have ended, and state
  entries nobody has read for 180 days (`--max-age` changes that).
- **CHANGED**: a state page no longer has the words we quoted, or a federal
  regulation was amended after `RULES_CHECKED`. Reread each of these.
- **COULD NOT READ**: open these in a browser. Some sites refuse
  scripts or have a broken certificate (Alabama, Colorado, Illinois, Maine,
  Massachusetts, Minnesota, New Hampshire, Rhode Island, Tennessee and
  FindLaw among them), so they are on this list most times.

To check one state or topic, add `--state NC` or `--topic weight_loss_drugs`.
`--offline` prints only the dates.

The check cannot see everything. Read these yourself:

- **A new policy at a new address.** The old page often stays up unchanged,
  above all for dated PDFs such as a preferred drug list. Look for a newer
  version whenever the address has a date in it.
- **Statutes, National Coverage Determinations and agency FAQs.** They have no
  quote to compare. Reread them in the January and July passes below.
- **States and topics we have no entry for.**

## When to look

Run the check monthly, and do a fuller pass at these times:

| When | What tends to change |
| --- | --- |
| January 1 | Most new state insurance laws (often for plans *issued or renewed* from then on), Medicare rules and Part D formularies |
| April 1 and October 1 | State Medicaid drug lists, Medicare coverage code updates; October 1 starts many Medicaid manual years |
| July 1 | Most state budgets, so Medicaid benefits and weight-loss drug coverage above all; a second group of state insurance laws |
| After a state's session ends (spring to early summer) | Newly signed laws, often with a start date months away |
| Any time | A court ruling that stops or restores a rule |

Known dates ahead:

- **First quarter of 2027**: Indiana Medicaid plans to start covering GLP-1
  drugs for weight management. Watch its provider bulletins.
- **August 31, 2027**: the Texas ground ambulance law expires unless renewed.
- **December 31, 2027**: the Medicare GLP-1 Bridge ends. Its rule stops showing
  by itself. Write its replacement before then. Oklahoma's ground ambulance
  payment rates lapse the same day unless renewed.
- **January 1, 2028**: biomarker laws start in Delaware and Nebraska, and the
  Illinois one widens. Their entries are already in place.

## Change an entry

1. Open the source itself, not a news story or a law firm's summary. Prefer the
   state's own site.
2. Edit the entry:
   - `text`: what the source says, in plain words a letter can use. Keep the
     conditions and limits.
   - `quote`: one or two sentences copied word for word from the page at `url`.
     This is what the check looks for.
   - `dated`: the effective or revision date that the source shows.
   - `checked`: the day you read it. Change this even when nothing else
     changed.
   - `excludes=True`: when the state says it does not cover the service. The
     model is told, and the letter does not volunteer it.
3. If you cannot confirm a policy, delete the entry. The prompt then says that we
   have none, which is better than a wrong citation.
4. For a federal rule, edit its `CoverageRule`. `summary` is for the letter, and
   `cite_when` tells the model when it applies. Move `RULES_CHECKED` forward only
   after rereading *every* federal rule.

## Prepare a change before it takes effect

Give the old entry an `ends` date and add the new one with a `starts` date:

```python
WEIGHT_LOSS_DRUGS: (
    StatePolicy(
        ...,  # the policy in force now
        ends=datetime.date(2027, 6, 30),
    ),
    StatePolicy(
        ...,  # the new one
        starts=datetime.date(2027, 7, 1),
    ),
),
```

Each entry shows only on the days it applies, so both can be merged early.
Delete the old one when the check lists it as ended.

- The prompt uses today's date, not the date of service. Keep a policy that
  ended for a few more months by leaving its `ends` unset and saying in `text`
  which dates of service it covers, if many denials will still be about them.
- For a law about plans *issued or renewed* from a date, use that date as
  `starts` and say so in `text`. A plan that has not renewed yet is not bound.
- If a court stops a rule, delete the entry or end it on the day of the ruling.

## Add a policy

- **Another state or topic**: add an entry under the state's code. A new topic
  also needs a constant in the table's file, and the `ServiceCase` it belongs to
  must name it (`state_topic` for Medicaid, `private_topics` for state laws).
- **Another kind of care**: add a `ServiceCase`. Put a narrow kind before a
  broad one, since only the first three that match are shown. Say something for
  every kind of coverage: with no rule, use the note to say what not to claim.

## Test it

```bash
tox -e py313-django52-parallel-unit -- -n 0 -k "coverage or builtin_letter"
```

The tests check each entry's shape and that no source address reaches the
prompt. They cannot tell whether a policy is right, so the pull request should
link each source.
