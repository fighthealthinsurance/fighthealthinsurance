"""Reported appeal outcomes joined to the letters behind them: the staff
Appeal Outcomes page, the "Reported wins" column on ML Model Usage, and the
labels the word model learns from (ml/appeal_word_model.py).

The unit is a case (a denial) with at least one letter picked. It counts once,
under the last letter picked before its outcome was reported: a letter picked
later is for the next appeal. A case whose person says they sent a different
letter, or none, still counts in the overall rate but credits no letter.

These are associations. People who reply may differ from those who do not, and
one model's cases may be easier than another's.
"""

from __future__ import annotations

import datetime
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlencode

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.views import generic

import numpy as np

from fighthealthinsurance.condition_rankings import _excluded_hashed_emails
from fighthealthinsurance.context_utils import (
    CONTEXT_LEVEL_CHOICES,
    CONTEXT_LEVEL_TEMPLATE,
)
from fighthealthinsurance.ml import appeal_word_model
from fighthealthinsurance.ml.model_identity import (
    LEGACY_UNATTRIBUTED_LABEL,
    SHARED_APPEAL_LABEL,
    TEMPLATE_PICK_LABEL,
    UNKNOWN_MODEL_LABEL,
    normalize_model_label,
)
from fighthealthinsurance.models import (
    Appeal,
    AppealOutcome,
    AppealWordModelRun,
    Denial,
    FollowUp,
    FollowUpSched,
    LetterSent,
    PlanSourceRelation,
    ProposedAppeal,
)

# A breakdown group with fewer decided cases than this is folded into one
# row: a rate over three cases says nothing, and reads as if it did.
MIN_GROUP_DECIDED = 5
# How many cases' worth of the overall rate each group starts from, so a small
# group's rate moves off the average only as its own cases build up.
PRIOR_CASES = 10.0
MONTHS_SHOWN = 24

NOT_RECORDED = "(not recorded)"
SMALL_GROUPS = f"Groups with under {MIN_GROUP_DECIDED} decided"

PATIENT = "patient"
PROFESSIONAL = "professional"
SOURCES = (
    ("all", "All cases"),
    (PATIENT, "Reported by patients"),
    (PROFESSIONAL, "Recorded by professionals"),
)


@dataclass(frozen=True)
class Case:
    """One denial and the letter its outcome is credited to."""

    denial_id: int
    person: str
    pick_id: int
    picked_at: Optional[datetime.datetime]
    model: str
    prompt_version: str
    context_level: str
    edited: bool
    insurer: str
    category: str
    plan_source: str
    outcome: Optional[str]
    source: str
    # Filed through a professional's account, whoever reported the outcome.
    professional_case: bool
    # Whether the outcome can be credited to the letter: False when the person
    # sent another one, or the outcome came before any letter was picked.
    credited: bool

    @property
    def won(self) -> Optional[bool]:
        """True or False once decided (a win in part is a win), else None."""
        return AppealOutcome.success_for(self.outcome)


def _model_label(pick: Mapping[str, Any]) -> str:
    """The label ML Model Usage counts this pick under
    (staff_views._pick_counts), so its rows find their reported wins."""
    named = normalize_model_label(pick["model_name"])
    if named is not None:
        return named
    if pick["created_at"] is None:
        return LEGACY_UNATTRIBUTED_LABEL
    if pick["context_level"] == CONTEXT_LEVEL_TEMPLATE:
        return TEMPLATE_PICK_LABEL
    return SHARED_APPEAL_LABEL if pick["editted"] else UNKNOWN_MODEL_LABEL


# A follow-up's (reported outcome, letter sent), either None if not answered.
Reply = Tuple[Optional[str], Optional[str]]


def _letter_sent(replies: List[Reply], outcome: Optional[str]) -> Optional[str]:
    """Which letter a case's replies, oldest first, say its outcome is about:
    the latest answer up to the last reply that reported that outcome. A later
    reply can be about another letter, so one speaks for the outcome only if
    it reported no other and nothing earlier answered. "I haven't sent one"
    from before the insurer decided is out of date by then: they sent one
    since."""
    reported = [i for i, reply in enumerate(replies) if reply[0] == outcome]
    # No reply reported it when a professional recorded it: all count.
    end = reported[-1] + 1 if reported else len(replies)
    before = replies[:end]
    if reported and outcome in AppealOutcome.decided():
        before = [
            reply
            for reply in before
            if reply[0] == outcome or reply[1] != LetterSent.NONE
        ]
    later = [reply for reply in replies[end:] if reply[0] is None]
    for some in (before, later):
        for _, letter in reversed(some):
            if letter:
                return letter
    return None


def cases() -> List[Case]:
    """Every case with a picked letter, test accounts and excluded cases
    aside."""
    replies: Dict[int, List[Reply]] = defaultdict(list)
    for denial_id, reported, letter in FollowUp.objects.order_by(
        "followup_result_id"
    ).values_list("denial_id_id", "appeal_outcome", "letter_sent"):
        replies[denial_id].append((reported, letter))
    # With the outcome: a patient's later answer can replace a professional's.
    by_professional = set(
        Appeal.objects.filter(outcome__in=AppealOutcome.decided()).values_list(
            "for_denial_id", "outcome"
        )
    )
    plans: Dict[int, set] = defaultdict(set)
    for denial_id, plan in PlanSourceRelation.objects.values_list(
        "denial_id", "plan_source__name"
    ):
        plans[denial_id].add(plan)
    levels = dict(CONTEXT_LEVEL_CHOICES)
    out: Dict[int, Case] = {}
    for row in (
        ProposedAppeal.objects.filter(chosen=True, for_denial__isnull=False)
        .filter(
            Q(for_denial__flag_for_exclude=False)
            | Q(for_denial__flag_for_exclude__isnull=True)
        )
        .exclude(for_denial__hashed_email__in=_excluded_hashed_emails())
        .order_by("id")
        .values(
            "id",
            "created_at",
            "model_name",
            "prompt_version",
            "context_level",
            "editted",
            "for_denial_id",
            "for_denial__hashed_email",
            "for_denial__insurance_company",
            "for_denial__insurance_company_obj__name",
            "for_denial__triage_category",
            "for_denial__appeal_outcome",
            "for_denial__appeal_outcome_at",
            "for_denial__creating_professional_id",
            "for_denial__primary_professional_id",
            "for_denial__domain_id",
        )
        .iterator()
    ):
        denial_id = row["for_denial_id"]
        outcome = row["for_denial__appeal_outcome"]
        decided_at = (
            row["for_denial__appeal_outcome_at"]
            if outcome in AppealOutcome.decided()
            else None
        )
        if decided_at and decided_at.time() == datetime.time.min:
            # Migration 0289 knew only the day of an old reply and stored its
            # midnight; a letter picked that day may still have come first.
            decided_at += datetime.timedelta(days=1)
        # A pick with no time is from before times were kept: earlier.
        too_late = bool(
            decided_at and row["created_at"] and row["created_at"] > decided_at
        )
        if too_late and denial_id in out:
            continue
        letter_sent = _letter_sent(replies[denial_id], outcome)
        professional_case = bool(
            row["for_denial__creating_professional_id"]
            or row["for_denial__primary_professional_id"]
            or row["for_denial__domain_id"]
        )
        # Who reported a result or, with none yet, whose it is to report: a
        # professional's case is not a patient who hasn't told us.
        by_professionals = (
            (denial_id, outcome) in by_professional
            if outcome in AppealOutcome.decided()
            else professional_case
        )
        out[denial_id] = Case(
            denial_id=denial_id,
            person=row["for_denial__hashed_email"],
            pick_id=row["id"],
            picked_at=row["created_at"],
            model=_model_label(row),
            prompt_version=row["prompt_version"] or NOT_RECORDED,
            context_level=levels.get(
                row["context_level"] or "", row["context_level"] or NOT_RECORDED
            ),
            edited=row["editted"],
            insurer=(
                row["for_denial__insurance_company_obj__name"]
                or row["for_denial__insurance_company"]
                or ""
            ).strip()
            or NOT_RECORDED,
            category=(row["for_denial__triage_category"] or NOT_RECORDED).replace(
                "_", " "
            ),
            plan_source=" + ".join(sorted(plans[denial_id])) or NOT_RECORDED,
            outcome=outcome,
            source=PROFESSIONAL if by_professionals else PATIENT,
            professional_case=professional_case,
            credited=not too_late and letter_sent not in LetterSent.not_ours(),
        )
    return list(out.values())


def decided_without_a_letter() -> int:
    """Decided cases with no letter picked here, which ``cases`` leaves out:
    there is no letter to credit."""
    return (
        Denial.objects.filter(appeal_outcome__in=AppealOutcome.decided())
        .filter(Q(flag_for_exclude=False) | Q(flag_for_exclude__isnull=True))
        .exclude(hashed_email__in=_excluded_hashed_emails())
        .exclude(
            pk__in=ProposedAppeal.objects.filter(
                chosen=True, for_denial__isnull=False
            ).values("for_denial_id")
        )
        .count()
    )


def beta_interval(a: float, b: float) -> Tuple[float, float]:
    """The middle 95% of Beta(a, b), by sampling with a fixed seed so the page
    shows the same numbers on every load."""
    low, high = np.quantile(
        np.random.default_rng(0).beta(a, b, size=20_000), (0.025, 0.975)
    )
    return float(low), float(high)


def _percents(rate: float, interval: Tuple[float, float]) -> Dict[str, float]:
    low, high = interval
    return {
        "rate": rate * 100,
        "low": low * 100,
        "high": high * 100,
        "span": (high - low) * 100,
    }


def tally(selected: Iterable[Case]) -> Dict[str, Any]:
    """Counts, and the success rate among decided cases with its 95% interval
    (Jeffreys prior). The rate is None with nothing decided, never 0%."""
    counts = Counter(c.outcome for c in selected)
    won, partial, lost = (counts[o] for o in AppealOutcome.decided())
    decided = won + partial + lost
    out: Dict[str, Any] = {
        "cases": sum(counts.values()),
        "won": won,
        "partial": partial,
        "lost": lost,
        "wins": won + partial,
        "decided": decided,
        "undecided": sum(counts.values()) - decided,
        "rate": None,
    }
    if decided:
        wins = won + partial
        out.update(
            _percents(wins / decided, beta_interval(wins + 0.5, lost + 0.5)),
        )
    return out


def breakdown(selected: List[Case], key: Callable[[Case], str]) -> List[Dict[str, Any]]:
    """Success rate per group, each pulled toward the overall rate by
    PRIOR_CASES cases, with small groups folded together and last."""
    groups: Dict[str, List[Case]] = defaultdict(list)
    for case in selected:
        groups[key(case)].append(case)
    small: List[Case] = []
    for label in list(groups):
        if sum(c.won is not None for c in groups[label]) < MIN_GROUP_DECIDED:
            small += groups.pop(label)
    overall = tally(selected)
    base = (overall["wins"] + 0.5) / (overall["decided"] + 1)
    rows = []
    for label, members in [*groups.items(), (SMALL_GROUPS, small)]:
        if not members:
            continue
        row = tally(members)
        if row["decided"]:
            a = row["wins"] + PRIOR_CASES * base
            b = row["lost"] + PRIOR_CASES * (1 - base)
            row.update(_percents(a / (a + b), beta_interval(a, b)))
        rows.append({**row, "label": label, "small": label == SMALL_GROUPS})
    rows.sort(key=lambda r: (r["small"], -r["decided"], r["label"]))
    return rows


def by_month(selected: List[Case]) -> List[Dict[str, Any]]:
    """Cases by the month the letter was picked, newest first."""
    months: Dict[datetime.date, List[Case]] = defaultdict(list)
    for case in selected:
        if case.picked_at is not None:
            day = timezone.localtime(case.picked_at).date()
            months[day.replace(day=1)].append(case)
    rows = []
    for month in sorted(months, reverse=True)[:MONTHS_SHOWN]:
        row = tally(months[month])
        row["month"] = month
        row["undecided_share"] = row["undecided"] / row["cases"] * 100
        rows.append(row)
    return rows


def reply_funnel(selected: Iterable[Case]) -> List[Dict[str, Any]]:
    """How many people get from a letter to a reported result.

    People, not emails: one follow-up covers all of a person's cases, and the
    ones it stands in for are marked sent too. Professionals' cases are left
    out, since their outcomes do not come from these emails."""
    mine = [c for c in selected if c.source == PATIENT and not c.professional_case]
    picked = {c.person for c in mine}
    emailed = picked & set(
        FollowUpSched.objects.filter(follow_up_sent=True).values_list(
            "denial_id__hashed_email", flat=True
        )
    )
    replied = picked & set(
        FollowUp.objects.values_list("denial_id__hashed_email", flat=True)
    )
    decided = {c.person for c in mine if c.won is not None}
    return [
        {
            "label": label,
            "people": len(people),
            "share": len(people) / len(picked) * 100 if picked else None,
        }
        for label, people in (
            ("Picked a letter", picked),
            ("Were sent a follow-up email", emailed),
            ("Sent the follow-up form", replied),
            ("Reported a win or a loss", decided),
        )
    ]


def wins_by_model(
    selected: Iterable[Case],
    since: Optional[datetime.datetime] = None,
    until: Optional[datetime.datetime] = None,
) -> Dict[str, Tuple[int, int]]:
    """(wins, decided) per model for letters picked in the window; unbounded,
    it includes picks with no recorded time."""
    wins: Counter = Counter()
    decided: Counter = Counter()
    for case in selected:
        if case.won is None or not case.credited:
            continue
        if since is not None or until is not None:
            if (
                case.picked_at is None
                or (since is not None and case.picked_at < since)
                or (until is not None and case.picked_at >= until)
            ):
                continue
        decided[case.model] += 1
        wins[case.model] += case.won
    return {model: (wins[model], n) for model, n in decided.items()}


BREAKDOWNS: Tuple[Tuple[str, Callable[[Case], str]], ...] = (
    ("Model", lambda c: c.model),
    ("Prompt version", lambda c: c.prompt_version),
    ("Context level", lambda c: c.context_level),
    (
        "Edited before it was picked",
        lambda c: "Edited" if c.edited else "As generated",
    ),
    ("Insurer", lambda c: c.insurer),
    ("Denial reason", lambda c: c.category),
    ("Plan source", lambda c: c.plan_source),
)

# The breakdowns by kind of case, whose rows narrow the page to that kind so
# letters are compared on like cases: label -> (query parameter, Case field).
NARROWS: Dict[str, Tuple[str, str]] = {
    "Insurer": ("insurer", "insurer"),
    "Denial reason": ("reason", "category"),
    "Plan source": ("plan", "plan_source"),
}

# How far back the letters go, in days; None is all of them.
PERIODS = ((None, "All time"), (365, "Last year"), (180, "180 days"), (90, "90 days"))


BAG_LABELS = {
    "all": "All words",
    "new": "New words (not in the case)",
    "matching": "Matching words (also in the case)",
}
BASELINE_LABELS = {
    "chance": "Guessing",
    "length": "Length alone",
    "first": "First draft on the page",
}


def _word_target(title: str, measures: str, result: Dict[str, Any]) -> Dict[str, Any]:
    """One target of a word model run, as the page's tables read it."""
    out: Dict[str, Any] = {
        "title": title,
        "measures": measures,
        "result": result,
        "bags": [],
    }
    if result["enough"]:
        out["baselines"] = [
            {"label": BASELINE_LABELS.get(name, name), "percent": value * 100}
            for name, value in result["baselines"].items()
        ]
        out["bags"] = [
            {
                "label": label,
                "percent": bag["accuracy"] * 100,
                "low": bag["low"] * 100,
                "high": bag["high"] * 100,
                "beats": bag["beats_baselines"],
                "words": bag["words"],
            }
            for name, label in BAG_LABELS.items()
            for bag in [result["bags"][name]]
        ]
    return out


def word_model_panel() -> Optional[Dict[str, Any]]:
    """The latest word model run, or None before the first."""
    run = AppealWordModelRun.objects.order_by("-id").first()
    if run is None:
        return None
    return {
        "created_at": run.created_at,
        "min_people": appeal_word_model.MIN_PEOPLE,
        "min_wins": appeal_word_model.MIN_WINS,
        "min_losses": appeal_word_model.MIN_LOSSES,
        "min_choices": appeal_word_model.MIN_CHOICES,
        "targets": [
            _word_target(
                "Which letters win",
                "how often a winning letter outscores a losing one",
                run.results["outcome"],
            ),
            _word_target(
                "Which drafts people pick",
                "how often the draft it scores highest is the one picked",
                run.results["choice"],
            ),
        ],
    }


class AppealOutcomesView(generic.TemplateView):
    """Staff page: how often appeals win, as reported back to us, and what the
    letters behind them have in common. Reads only."""

    template_name = "appeal_outcomes.html"

    def _narrowing(self, every: List[Case]) -> Dict[str, str]:
        """The query parameters this page knows, with values it has."""
        asked = self.request.GET
        known = {
            "source": {s for s, _ in SOURCES if s != "all"},
            "days": {str(d) for d, _ in PERIODS if d},
            **{
                param: {getattr(c, field) for c in every if param in asked}
                for param, field in NARROWS.values()
            },
        }
        return {p: asked[p] for p, values in known.items() if asked.get(p) in values}

    @staticmethod
    def _url(query: Mapping[str, str]) -> str:
        path = reverse("appeal_outcomes")
        return f"{path}?{urlencode(query)}" if query else path

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        every = cases()
        narrowing = self._narrowing(every)
        source = narrowing.get("source", "all")
        days = int(narrowing["days"]) if "days" in narrowing else None
        since = timezone.now() - datetime.timedelta(days=days) if days else None
        alike = [
            c
            for c in every
            if (since is None or (c.picked_at is not None and c.picked_at >= since))
            and all(
                getattr(c, field) == narrowing[param]
                for param, field in NARROWS.values()
                if param in narrowing
            )
        ]
        selected = [c for c in alike if source in ("all", c.source)]
        # A case whose outcome is not about our letter leaves the breakdowns
        # as undecided would: its letter's result is unknown.
        letters = [
            c if c.credited or c.won is None else replace(c, outcome=None)
            for c in selected
        ]
        breakdowns = []
        for label, key in BREAKDOWNS:
            rows = breakdown(letters, key)
            if label in NARROWS:
                param = NARROWS[label][0]
                for row in rows:
                    if not row["small"]:
                        row["href"] = self._url({**narrowing, param: row["label"]})
            breakdowns.append({"label": label, "rows": rows})
        ctx.update(
            title="Appeal Outcomes",
            generated_at=timezone.now(),
            source=source,
            sources=SOURCES,
            overall=tally(selected),
            by_source=[
                {**tally([c for c in alike if c.source == s]), "label": label}
                for s, label in SOURCES
                if s != "all"
            ],
            not_credited=sum(
                1 for c in selected if c.won is not None and not c.credited
            ),
            funnel=reply_funnel(every),
            months=by_month(selected),
            breakdowns=breakdowns,
            days=days,
            periods=PERIODS,
            kinds=[
                {
                    "label": label,
                    "param": param,
                    "value": narrowing[param],
                    "remove": self._url(
                        {p: v for p, v in narrowing.items() if p != param}
                    ),
                }
                for label, (param, _) in NARROWS.items()
                if param in narrowing
            ],
            without_a_letter=decided_without_a_letter(),
            min_group=MIN_GROUP_DECIDED,
            prior_cases=int(PRIOR_CASES),
            word_model=word_model_panel(),
        )
        return ctx
