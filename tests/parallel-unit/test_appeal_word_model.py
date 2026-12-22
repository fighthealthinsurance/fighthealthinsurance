"""The staff word model on made-up letters (ml/appeal_word_model.py)."""

import random

import pytest

from fighthealthinsurance.ml import appeal_word_model as awm

FILLER = [f"filler{chr(97 + i)}" for i in range(20)]


def make_letters(signal, count=200):
    """Half better, half worse; with ``signal`` the better ones lean on
    "evidence" and the others on "unfair"."""
    rng = random.Random(1)
    letters = []
    for i in range(count):
        better = i % 2 == 0
        new = {w: rng.randint(1, 3) for w in rng.sample(FILLER, 8)}
        if signal and rng.random() < 0.8:
            new["evidence" if better else "unfair"] = 3
        letters.append(awm.Letter(f"person{i}", awm.bags_of(new, {}), better))
    return letters


def shown(result, bag, side):
    return [w["word"] for w in result["bags"][bag]["words"][side]]


def test_a_planted_signal_is_found_and_beats_the_baselines():
    result = awm.evaluate_outcomes(make_letters(signal=True))
    assert result["bags"]["new"]["accuracy"] > 0.8
    assert result["bags"]["new"]["beats_baselines"]
    assert shown(result, "new", "better")[0] == "evidence"
    assert shown(result, "new", "worse")[0] == "unfair"


def test_an_empty_bag_scores_as_chance():
    result = awm.evaluate_outcomes(make_letters(signal=True))
    assert result["bags"]["matching"]["accuracy"] == 0.5
    assert not result["bags"]["matching"]["beats_baselines"]


def test_when_every_winner_is_shorter_length_is_a_perfect_guess():
    letters = [
        awm.Letter(
            f"person{i}", awm.bags_of({"word": 1 if i % 2 else 9}, {}), i % 2 == 1
        )
        for i in range(200)
    ]
    assert awm.evaluate_outcomes(letters)["baselines"]["length"] == 1


def test_the_length_guess_is_not_fitted_to_the_letters_it_is_scored_on():
    """In one fold the shorter letters won and in the rest the longer ones:
    learned from the other folds, the guess is wrong in every pair there."""
    odd = awm.fold_of("person0")
    letters = []
    for i in range(300):
        better = i % 2 == 0
        shorter_won = awm.fold_of(f"person{i}") == odd
        words = 1 if better == shorter_won else 9
        letters.append(
            awm.Letter(f"person{i}", awm.bags_of({"word": words}, {}), better)
        )
    folds = awm.np.array([awm.fold_of(x.person) for x in letters])
    guess = awm.length_guess(letters, folds)
    better = awm.np.array([x.better for x in letters])
    here = folds == odd
    assert awm.ranking_accuracy(guess[here], better[here], folds[here]) == 0


def test_letters_with_no_signal_do_not_beat_the_baselines():
    result = awm.evaluate_outcomes(make_letters(signal=False))
    assert not any(b["beats_baselines"] for b in result["bags"].values())


def test_a_word_only_a_few_people_used_is_never_read():
    letters = [
        # Many letters, but from one person fewer than the threshold.
        awm.Letter(f"p{i % (awm.MIN_PEOPLE - 1)}", awm.bags_of({"smith": 5}, {}), True)
        for i in range(50)
    ]
    assert awm.fit(letters, "new") == {}


def test_a_persons_letters_are_scored_without_having_been_learned_from():
    """One person's own words would otherwise give their letters away."""
    letters = [
        awm.Letter("same", awm.bags_of({"alpha": 1}, {}), i % 2 == 0)
        for i in range(20)
    ]
    assert not awm.held_out_scores(letters, "all").any()


def test_a_longer_letter_with_the_same_mix_scores_the_same():
    model = {"evidence": awm.WordWeight("evidence", 1.0, 3.0, 9)}
    short, long = (
        awm.Letter("p", awm.bags_of({"evidence": n}, {}), True) for n in (1, 9)
    )
    assert awm.score(short, "all", model) == awm.score(long, "all", model)


def test_wins_and_losses_from_people_in_different_folds_get_counts_only():
    """Nothing held out can be compared, however many letters there are."""
    winner = "person0"
    loser = next(
        p
        for p in (f"person{i}" for i in range(1, 100))
        if awm.fold_of(p) != awm.fold_of(winner)
    )
    letters = [
        awm.Letter(person, awm.bags_of({"alpha": 1}, {}), person == winner)
        for person in (winner, loser)
        for _ in range(30)
    ]
    result = awm.evaluate_outcomes(letters)
    assert (result["wins"], result["losses"], result["enough"]) == (30, 30, False)


@pytest.mark.parametrize("wins, losses", [(29, 200), (200, 29)])
def test_too_few_of_either_result_gives_counts_only(wins, losses):
    letters = [
        awm.Letter(f"p{i}", awm.bags_of({"word": 1}, {}), i < wins)
        for i in range(wins + losses)
    ]
    result = awm.evaluate_outcomes(letters)
    assert not result["enough"]
    assert "bags" not in result


def make_choices(count, picks_evidence):
    rng = random.Random(2)
    choices = []
    for i in range(count):
        at = rng.randrange(3)
        choices.append(
            awm.Choice(
                f"person{i}",
                tuple(
                    awm.Letter(
                        f"person{i}",
                        awm.bags_of(
                            {rng.choice(FILLER): 2}
                            | ({"evidence": 3} if picks_evidence and j == at else {}),
                            {},
                        ),
                        j == at,
                    )
                    for j in range(3)
                ),
            )
        )
    return choices


def test_what_people_pick_is_learned_from_the_drafts_beside_it():
    result = awm.evaluate_choices(make_choices(150, picks_evidence=True))
    assert result["bags"]["new"]["accuracy"] > 0.9
    assert result["baselines"]["chance"] == pytest.approx(1 / 3)


def test_picks_with_no_signal_do_not_beat_the_baselines():
    result = awm.evaluate_choices(make_choices(150, picks_evidence=False))
    assert not result["bags"]["new"]["beats_baselines"]


def test_too_few_pages_gives_counts_only():
    assert "bags" not in awm.evaluate_choices(make_choices(99, True))
