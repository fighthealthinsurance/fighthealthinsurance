"""Which words go with the better letter: a Bayesian word model for staff.

Naive Bayes over word counts (ml/appeal_words.py), fitted for each bag (all of
a letter's words, its new words, its matching words) against two targets that
are kept apart because they mean different things:

- outcome: the letter sent on a decided case, won (in whole or in part) or
  lost. What we care about, and scarce.
- choice: the drafts on one page, picked or passed over. Plentiful, but it is
  what people like, not what insurers accept.

Each word gets the log of how much more often it occurs in the better letters.
Every word starts with the same PRIOR_COUNT uses that say "no difference", so
one seen a few times stays near it and one seen often speaks for itself. A
letter scores the average over its words, so a long letter does not win by
length.

Every reported number is held out: people are dealt into FOLDS folds, and each
fold's letters are scored by a model, vocabulary and prior included, that saw
none of those people. Nothing in the patient flow reads any of this.
"""

from __future__ import annotations

import hashlib
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

# The fewest different people whose letters use a word before the model reads
# it or a page shows it: a name or a rare condition stays out.
MIN_PEOPLE = 5
# Uses that say "no difference" given to every word. On made-up letters with
# nothing to find, 20 keeps the words that pass MIN_WORD_Z by chance near x2;
# with a real difference planted, it ranks held-out letters better than less.
PRIOR_COUNT = 20
FOLDS = 5
# Below these a target gets counts only: no scores, no words.
MIN_WINS = 30
MIN_LOSSES = 30
MIN_CHOICES = 100
# The newest pages read, so the weekly fit's memory stops growing
# (k8s/appeal-word-model-cronjob.yaml has the limit).
MAX_CHOICES = 15_000

BAGS = ("all", "new", "matching")
BOOTSTRAPS = 300
WORDS_SHOWN = 15
# How many standard errors from "no difference" a word is before it is shown.
MIN_WORD_Z = 2.0

Bags = Mapping[str, Mapping[str, int]]


@dataclass(frozen=True)
class Letter:
    """One letter's new and matching words, and whether it is the better kind."""

    person: str
    bags: Bags
    better: bool

    @property
    def length(self) -> int:
        return sum(sum(bag.values()) for bag in self.bags.values())

    def words(self, bag: str) -> Mapping[str, int]:
        """The words of one of BAGS. "all" is added up each time, not kept:
        it would double what a fit holds."""
        if bag == "all":
            return Counter(self.bags["new"]) + Counter(self.bags["matching"])
        return self.bags[bag]


@dataclass(frozen=True)
class Choice:
    """The drafts one person saw together, in page order; one is ``better``."""

    person: str
    drafts: Tuple[Letter, ...]


def bags_of(new: Mapping[str, int], matching: Mapping[str, int]) -> Bags:
    """A letter's two stored bags, each word held once however many letters
    use it."""
    return {
        "new": {sys.intern(word): n for word, n in new.items()},
        "matching": {sys.intern(word): n for word, n in matching.items()},
    }


@dataclass(frozen=True)
class WordWeight:
    word: str
    weight: float
    z: float
    people: int


def fit(letters: Iterable[Letter], bag: str) -> Dict[str, WordWeight]:
    """Each word's weight: positive goes with the better letters."""
    counts: Dict[bool, Counter] = {True: Counter(), False: Counter()}
    # How many people used each word, a person at a time.
    people: Counter = Counter()
    by_person = sorted(letters, key=lambda x: x.person)
    for _person, theirs in groupby(by_person, key=lambda x: x.person):
        used: Set[str] = set()
        for letter in theirs:
            words = letter.words(bag)
            counts[letter.better].update(words)
            used.update(words)
        people.update(used)
    vocabulary = sorted(w for w, count in people.items() if count >= MIN_PEOPLE)
    better = np.array([counts[True][w] for w in vocabulary], dtype=float)
    worse = np.array([counts[False][w] for w in vocabulary], dtype=float)
    if not better.sum() or not worse.sum():
        return {}  # Nothing to compare.
    # Split by each side's share of the words, so that a word used equally
    # often on both sides keeps a weight of zero when one side has more letters.
    share = better.sum() / (better.sum() + worse.sum())
    better += PRIOR_COUNT * share
    worse += PRIOR_COUNT * (1 - share)
    weights = np.log(better / better.sum()) - np.log(worse / worse.sum())
    z = weights / np.sqrt(1 / better + 1 / worse)
    return {
        w: WordWeight(w, float(weights[i]), float(z[i]), people[w])
        for i, w in enumerate(vocabulary)
    }


def score(letter: Letter, bag: str, model: Mapping[str, WordWeight]) -> float:
    """The average weight of the letter's words; 0 when the model knows none."""
    total = known = 0.0
    for word, count in letter.words(bag).items():
        weight = model.get(word)
        if weight is not None:
            total += count * weight.weight
            known += count
    return total / known if known else 0.0


def fold_of(person: str) -> int:
    """The same fold for a person on every run."""
    return int(hashlib.sha256(person.encode()).hexdigest()[:8], 16) % FOLDS


def _by_fold(rows: Sequence[Any]) -> Dict[int, List[int]]:
    out: Dict[int, List[int]] = defaultdict(list)
    for i, row in enumerate(rows):
        out[fold_of(row.person)].append(i)
    return out


def held_out_scores(letters: Sequence[Letter], bag: str) -> np.ndarray:
    """Each letter's score from a model that saw nothing by its person."""
    scores = np.zeros(len(letters))
    for fold, indexes in _by_fold(letters).items():
        model = fit((x for x in letters if fold_of(x.person) != fold), bag)
        for i in indexes:
            scores[i] = score(letters[i], bag, model)
    return scores


def ranking_accuracy(
    scores: np.ndarray, better: np.ndarray, folds: np.ndarray
) -> Optional[float]:
    """How often a better letter outscores a worse one (ties half): AUC, over
    pairs from one fold only, since folds are scored by different models."""
    right = pairs = 0.0
    for fold in np.unique(folds):
        here = folds == fold
        wins, losses = scores[here & better], np.sort(scores[here & ~better])
        below = np.searchsorted(losses, wins, side="left")
        ties = np.searchsorted(losses, wins, side="right") - below
        right += float(below.sum() + ties.sum() / 2)
        pairs += len(wins) * len(losses)
    return right / pairs if pairs else None


def _resamples(rows: Sequence[Any]) -> Iterable[np.ndarray]:
    """Row indexes of the same people drawn again with replacement, so one
    person's several letters stand or fall together."""
    of: Dict[str, List[int]] = defaultdict(list)
    for i, row in enumerate(rows):
        of[row.person].append(i)
    groups = [np.array(v) for v in of.values()]
    rng = np.random.default_rng(0)
    for _ in range(BOOTSTRAPS):
        yield np.concatenate(
            [groups[i] for i in rng.integers(len(groups), size=len(groups))]
        )


def _compare(
    rows: Sequence[Any], measure: Any, models: Mapping[str, Any], baselines: Any
) -> Dict[str, Any]:
    """Each model's and baseline's score, and whether each model beats the
    best baseline: the lower end of the 95% interval of the difference is
    above zero. ``measure(name, indexes)`` scores one of them on those rows."""
    everything = np.arange(len(rows))
    base = {name: measure(name, everything) for name in baselines}
    best = max(base, key=lambda name: base[name])
    draws: Dict[str, List[float]] = {name: [] for name in models}
    leads: Dict[str, List[float]] = {name: [] for name in models}
    for indexes in _resamples(rows):
        reference = measure(best, indexes)
        for name in models:
            value = measure(name, indexes)
            if value is not None and reference is not None:
                draws[name].append(value)
                leads[name].append(value - reference)
    out: Dict[str, Any] = {"baselines": base, "best_baseline": best, "bags": {}}
    for name in models:
        low, high = np.quantile(draws[name], (0.025, 0.975))
        out["bags"][name] = {
            "accuracy": measure(name, everything),
            "low": float(low),
            "high": float(high),
            "beats_baselines": bool(np.quantile(leads[name], 0.025) > 0),
        }
    return out


def _top_words(letters: Sequence[Letter], bag: str) -> Dict[str, List[Dict[str, Any]]]:
    clear = [w for w in fit(letters, bag).values() if abs(w.z) >= MIN_WORD_Z]
    clear.sort(key=lambda w: (-abs(w.z), w.word))

    def rows(sign: int) -> List[Dict[str, Any]]:
        return [
            {"word": w.word, "ratio": round(float(np.exp(abs(w.weight))), 2)}
            | {"people": w.people}
            for w in clear
            if w.z * sign > 0
        ][:WORDS_SHOWN]

    return {"better": rows(1), "worse": rows(-1)}


def length_guess(letters: Sequence[Letter], folds: np.ndarray) -> np.ndarray:
    """Each letter scored by its length alone: longer is better, or shorter
    where that is what the other folds' letters say."""
    length = np.array([x.length for x in letters], dtype=float)
    better = np.array([x.better for x in letters], dtype=bool)
    guess = length.copy()
    for fold in np.unique(folds):
        others = folds != fold
        accuracy = ranking_accuracy(length[others], better[others], folds[others])
        if accuracy is not None and accuracy < 0.5:
            guess[folds == fold] *= -1
    return guess


def evaluate_outcomes(letters: Sequence[Letter]) -> Dict[str, Any]:
    better = np.array([x.better for x in letters], dtype=bool)
    result: Dict[str, Any] = {
        "letters": len(letters),
        "people": len({x.person for x in letters}),
        "wins": int(better.sum()),
        "losses": int((~better).sum()),
    }
    folds = np.array([fold_of(x.person) for x in letters], dtype=int)
    result["enough"] = (
        result["wins"] >= MIN_WINS
        and result["losses"] >= MIN_LOSSES
        # Many letters can come from few people, leaving no fold with both a
        # win and a loss to compare.
        and bool(np.intersect1d(folds[better], folds[~better]).size)
    )
    if not result["enough"]:
        return result
    scores = {bag: held_out_scores(letters, bag) for bag in BAGS}
    scores["length"] = length_guess(letters, folds)
    scores["chance"] = np.zeros(len(letters))

    def measure(name: str, at: np.ndarray) -> Optional[float]:
        return ranking_accuracy(scores[name][at], better[at], folds[at])

    result.update(_compare(letters, measure, dict.fromkeys(BAGS), ("chance", "length")))
    for bag in BAGS:
        result["bags"][bag]["words"] = _top_words(letters, bag)
    return result


def evaluate_choices(choices: Sequence[Choice]) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "choices": len(choices),
        "people": len({c.person for c in choices}),
        "enough": len(choices) >= MIN_CHOICES,
    }
    if not result["enough"]:
        return result
    drafts = [d for c in choices for d in c.drafts]
    starts = np.cumsum([0, *(len(c.drafts) for c in choices)])

    def hits(scores: np.ndarray) -> np.ndarray:
        """Per page, the chance the top-scored draft (a tie split evenly) is
        the one picked."""
        out = np.zeros(len(choices))
        for i, choice in enumerate(choices):
            page = scores[starts[i] : starts[i + 1]]
            top = np.flatnonzero(page == page.max())
            out[i] = sum(choice.drafts[j].better for j in top) / len(top)
        return out

    right = {bag: hits(held_out_scores(drafts, bag)) for bag in BAGS}
    right["chance"] = np.array([1 / len(c.drafts) for c in choices])
    right["first"] = np.array([float(c.drafts[0].better) for c in choices])
    right["length"] = hits(np.array([d.length for d in drafts], dtype=float))

    def measure(name: str, at: np.ndarray) -> float:
        return float(right[name][at].mean())

    result.update(
        _compare(choices, measure, dict.fromkeys(BAGS), ("chance", "first", "length"))
    )
    for bag in BAGS:
        result["bags"][bag]["words"] = _top_words(drafts, bag)
    return result


def outcome_letters() -> List[Letter]:
    """The letter sent on each decided case it can be credited with."""
    from fighthealthinsurance.appeal_outcomes import cases
    from fighthealthinsurance.ml.appeal_words import TOKENIZER_VERSION
    from fighthealthinsurance.models import AppealWordCounts

    decided = {
        c.pick_id: (c.person, c.won)
        for c in cases()
        if c.credited and c.won is not None
    }
    return [
        Letter(decided[pick][0], bags_of(new, matching), bool(decided[pick][1]))
        for pick, new, matching in AppealWordCounts.objects.filter(
            role=AppealWordCounts.Role.SENT, tokenizer_version=TOKENIZER_VERSION
        )
        .order_by("id")
        .values_list("pick_id", "new_words", "matching_words")
        .iterator()
        if pick in decided
    ]


def page_choices() -> List[Choice]:
    """Each case's last pick from a page that reported its drafts: one per
    case, so someone who picked over and over does not outweigh the rest.
    The newest MAX_CHOICES cases with such a pick."""
    from fighthealthinsurance.condition_rankings import eligible_denials
    from fighthealthinsurance.ml.appeal_words import TOKENIZER_VERSION
    from fighthealthinsurance.models import AppealWordCounts

    pages: Dict[int, Tuple[int, str, List[Letter]]] = {}
    for denial_id, pick, person, role, new, matching in (
        AppealWordCounts.objects.exclude(role=AppealWordCounts.Role.SENT)
        # Again here: a case can be excluded after its pick was recorded.
        .filter(
            tokenizer_version=TOKENIZER_VERSION,
            pick__for_denial__in=eligible_denials(),
        )
        .order_by("-pick_id", "position")
        .values_list(
            "pick__for_denial_id",
            "pick_id",
            "pick__for_denial__hashed_email",
            "role",
            "new_words",
            "matching_words",
        )
        .iterator()
    ):
        if denial_id not in pages:
            if len(pages) == MAX_CHOICES:
                break
            pages[denial_id] = (pick, person, [])
        elif pages[denial_id][0] != pick:
            continue  # An older pick on the same case.
        pages[denial_id][2].append(
            Letter(person, bags_of(new, matching), role == AppealWordCounts.Role.PICKED)
        )
    return [
        Choice(person, tuple(drafts))
        for _pick, person, drafts in pages.values()
        if len(drafts) > 1 and sum(d.better for d in drafts) == 1
    ]


def evaluate() -> Dict[str, Any]:
    """Both targets' results, as AppealWordModelRun.results keeps them."""
    return {
        "outcome": evaluate_outcomes(outcome_letters()),
        "choice": evaluate_choices(page_choices()),
    }
