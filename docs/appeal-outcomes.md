# Appeal outcomes

Which letters win, not just which ones people pick.

## How a patient reports a result

Every way in leads to the case's follow-up page (`Denial.follow_up_path()`),
which asks first whether the appeal won and which letter they sent:

- the follow-up emails; the 30 and 90 day ones (and the general one) list a
  link per answer
- "Report your result" on the page with their letter, the only way back for
  someone who left no email

An answer link (`?result=won`) only fills in the answer. Nothing is stored
until the person presses Save, because mail scanners open every link in an
email. `Denial.record_outcome` stores it: "still waiting" never erases a win,
and a later win or loss corrects an earlier one.

## The staff page

`/timbit/help/appeal_outcomes` (`appeal_outcomes.py`) counts each case with a
picked letter once, for the last letter picked before its result. A result
about a different letter still counts overall, but not for ours.

It breaks success down by model, prompt version, context level, insurer,
denial reason and plan source. An insurer, denial reason or plan source links
to the page for that kind of case alone, so letters are compared on like
cases. Rates in the breakdowns are pulled toward the overall rate, and groups
with fewer than 5 decided cases are folded together.

The results are self-reported and the letters were not assigned at random, so
a difference is a lead to look into, not proof that one model wins more.

The same page shows the word model (`ml/appeal_word_model.py`), refitted
weekly. What people pick is learned from the newest 15,000 cases
(`MAX_CHOICES`), which keeps the fit inside its memory limit. For letters picked before word counts were kept, run once:

```bash
python manage.py backfill_appeal_word_counts
```

## After a rollout that ran migration 0289

Old pods can store replies after the migration has finished, without an
outcome. Once they are gone, run:

```bash
python manage.py backfill_appeal_outcomes
```
