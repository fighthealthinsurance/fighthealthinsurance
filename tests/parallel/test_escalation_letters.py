"""Who gets an escalation letter, what it may say, and the approval of it."""

from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.test import TestCase
from django.urls import reverse

from fighthealthinsurance.common_view_logic import EscalationPacketHelper
from fighthealthinsurance.escalation_letters import (
    SHARE_ANSWERS,
    SHARE_CARE,
    SHARE_DENIAL_LETTER,
    SHARE_HEALTH_HISTORY,
    allowed_shares,
    approval_stands,
    medical_details_in,
    plan_letters,
    planned_letter_for,
    save_choices,
)
from fighthealthinsurance.generate_regulator_letter import (
    generate_regulator_letter,
    make_regulator_letter_prompt,
)
from fighthealthinsurance.models import Denial, PlanSource, RegulatorEscalation

EMAIL = "letters@example.com"
EMPLOYER = RegulatorEscalation.RECIPIENT_EMPLOYER
DOCTOR = RegulatorEscalation.RECIPIENT_DOCTOR
MEDICAL_DIRECTOR = RegulatorEscalation.RECIPIENT_MEDICAL_DIRECTOR


class EscalationLettersTestCase(TestCase):
    """A patient's denial from an employer plan, with something to keep
    private in every field."""

    def setUp(self):
        self.denial = Denial.objects.create(
            denial_text="We denied Botox for LETTERSECRET.",
            hashed_email=Denial.get_hashed_email(EMAIL),
            insurance_company="Aetna",
            employer_name="Acme Corp",
            procedure="Botox injections",
            diagnosis="Chronic migraine",
            qa_context="ANSWERSECRET",
            health_history="HISTORYSECRET",
        )
        self.denial.plan_source.add(
            PlanSource.objects.create(name="Employer (Private)", regex="xyz")
        )

    def plan(self, kind):
        self.denial = Denial.objects.get(pk=self.denial.pk)
        return {p.recipient.recipient_type: p for p in plan_letters(self.denial)}.get(
            kind
        )

    def choose(self, *kinds, **shares):
        """Tick these recipients, sharing the given things and no others."""
        save_choices(self.denial, kinds, shares)

    def letter(self, kind=MEDICAL_DIRECTOR, text="Dear reader.", **fields):
        planned = self.plan(kind)
        values = dict(
            for_denial=self.denial,
            hashed_email=self.denial.hashed_email,
            recipient_type=kind,
            recipient_name=planned.recipient.name,
            recipient_address=planned.recipient.address,
            recipient_phone=planned.recipient.phone,
            recipient_url=planned.recipient.url,
            letter_text=text,
            disclosures=list(planned.shares),
            facts_digest=planned.facts_digest,
        )
        return RegulatorEscalation.objects.create(**{**values, **fields})

    def ref(self):
        return {
            "denial_id": str(self.denial.denial_id),
            "email": EMAIL,
            "semi_sekret": self.denial.semi_sekret,
        }

    def stream(self, letter="A letter."):
        """Run the drafting stream; returns the model calls it made."""

        async def run():
            async for _ in EscalationPacketHelper.generate_escalation_letters(
                self.ref()
            ):
                pass

        writer = letter if callable(letter) else (lambda *a, **k: letter)
        with patch(
            "fighthealthinsurance.generate_regulator_letter.generate_regulator_letter",
            new=AsyncMock(side_effect=writer),
        ) as llm:
            async_to_sync(run)()
        return {c.args[1].recipient_type: c.kwargs for c in llm.call_args_list}


class WhoGetsALetterTest(EscalationLettersTestCase):
    def test_the_employer_starts_unticked(self):
        self.assertFalse(self.plan(EMPLOYER).selected)

    def test_the_employer_letter_is_never_written_unless_ticked(self):
        self.assertNotIn(EMPLOYER, self.stream())

    def test_the_employer_letter_is_written_once_ticked(self):
        self.choose(EMPLOYER)
        self.assertEqual(list(self.stream()), [EMPLOYER])

    def test_everyone_else_starts_ticked(self):
        unticked = [
            p.recipient.recipient_type
            for p in plan_letters(self.denial)
            if not p.selected
        ]
        self.assertEqual(unticked, [EMPLOYER])

    def test_a_plan_not_from_a_job_has_no_employer_letter(self):
        self.denial.plan_source.clear()
        self.assertIsNone(self.plan(EMPLOYER))

    def test_a_clinician_is_not_offered_the_patients_employer_or_doctor(self):
        Denial.objects.filter(pk=self.denial.pk).update(professional_to_finish=True)
        self.assertEqual((self.plan(EMPLOYER), self.plan(DOCTOR)), (None, None))

    def test_ticking_one_employer_is_not_ticking_the_next(self):
        self.choose(EMPLOYER)
        Denial.objects.filter(pk=self.denial.pk).update(employer_name="Other Inc")
        self.assertFalse(self.plan(EMPLOYER).selected)

    def test_a_choice_made_while_a_letter_is_being_written_wins(self):
        """The late letter, written under the old choice, is not the one shown."""

        async def untick_then_write(denial, recipient, **kwargs):
            if recipient.recipient_type == DOCTOR:
                newer = RegulatorEscalation(
                    for_denial=self.denial,
                    hashed_email=self.denial.hashed_email,
                    recipient_type=DOCTOR,
                    recipient_name=recipient.name,
                    disclosures=[],
                )
                await newer.asave()
            return "Late letter."

        self.stream(untick_then_write)
        planned = self.plan(DOCTOR)
        self.assertEqual((planned.shares, planned.written), ((), False))


class WhatALetterMayShareTest(EscalationLettersTestCase):
    def prompt(self, kind, shares=None):
        planned = self.plan(kind)
        return make_regulator_letter_prompt(
            self.denial,
            planned.recipient,
            shares=shares,
            health_history=self.denial.health_history,
        )

    def test_nothing_medical_reaches_the_employer_prompt(self):
        prompt = self.prompt(EMPLOYER)
        for private in ("Botox", "migraine", "LETTERSECRET", "ANSWERSECRET", "HISTORY"):
            with self.subTest(private=private):
                self.assertNotIn(private, prompt)

    def test_the_employer_can_be_told_the_treatment_but_nothing_more(self):
        self.assertEqual(
            allowed_shares(
                EMPLOYER,
                [SHARE_CARE, SHARE_DENIAL_LETTER, SHARE_ANSWERS, SHARE_HEALTH_HISTORY],
            ),
            (SHARE_CARE,),
        )

    def test_answers_and_history_are_left_out_unless_ticked(self):
        prompt = self.prompt(MEDICAL_DIRECTOR)
        self.assertIn("LETTERSECRET", prompt)
        self.assertNotIn("ANSWERSECRET", prompt)
        self.assertNotIn("HISTORYSECRET", prompt)

    def test_ticked_answers_and_history_go_in(self):
        prompt = self.prompt(MEDICAL_DIRECTOR, [SHARE_ANSWERS, SHARE_HEALTH_HISTORY])
        self.assertIn("ANSWERSECRET", prompt)
        self.assertIn("HISTORYSECRET", prompt)

    def _prompt_sent(self):
        """The prompt the model is given with the health history ticked."""
        with patch(
            "fighthealthinsurance.generate_regulator_letter."
            "make_regulator_letter_prompt",
            side_effect=RuntimeError,
        ) as make:
            with self.assertRaises(RuntimeError):
                async_to_sync(generate_regulator_letter)(
                    self.denial,
                    self.plan(MEDICAL_DIRECTOR).recipient,
                    shares=[SHARE_HEALTH_HISTORY],
                )
        return make.call_args.kwargs["health_history"]

    def test_a_ticked_history_is_used(self):
        self.assertEqual(self._prompt_sent(), "HISTORYSECRET")

    def test_a_history_refused_for_the_case_stays_out_even_if_ticked(self):
        Denial.objects.filter(pk=self.denial.pk).update(health_history_consent=False)
        self.assertEqual(self._prompt_sent(), "")

    def test_a_letter_is_written_with_the_chosen_shares(self):
        self.choose(DOCTOR, **{DOCTOR: [SHARE_CARE]})
        self.assertEqual(self.stream()[DOCTOR]["shares"], (SHARE_CARE,))

    def test_sharing_less_never_shows_the_old_letter(self):
        self.letter(DOCTOR, text="Tells all.", edited=True)
        self.choose(DOCTOR, **{DOCTOR: [SHARE_CARE]})
        self.assertFalse(self.plan(DOCTOR).written)

    def test_unticking_and_reticking_keeps_the_letter(self):
        self.letter(DOCTOR, text="Mine.", edited=True)
        shares = {DOCTOR: [SHARE_CARE, SHARE_DENIAL_LETTER]}
        self.choose(**shares)
        self.assertFalse(self.plan(DOCTOR).selected)
        self.choose(DOCTOR, **shares)
        self.assertEqual(self.plan(DOCTOR).row.letter_text, "Mine.")

    def test_a_letter_from_before_choices_is_kept_when_the_form_is_sent_back(self):
        Denial.objects.filter(pk=self.denial.pk).update(qa_context="")
        self.letter(DOCTOR, text="Old.", disclosures=None, facts_digest="")
        self.plan(DOCTOR)
        self.choose(DOCTOR, **{DOCTOR: [SHARE_CARE, SHARE_DENIAL_LETTER]})
        self.assertEqual(self.plan(DOCTOR).row.letter_text, "Old.")


class CaseChangedTest(EscalationLettersTestCase):
    def final_denial(self):
        Denial.objects.filter(pk=self.denial.pk).update(
            denial_text="This is our final adverse determination."
        )

    def test_an_untouched_letter_is_written_again(self):
        self.letter()
        self.final_denial()
        self.assertFalse(self.plan(MEDICAL_DIRECTOR).written)

    def test_an_edited_letter_is_kept_and_flagged(self):
        self.letter(edited=True)
        self.final_denial()
        planned = self.plan(MEDICAL_DIRECTOR)
        self.assertEqual((planned.written, planned.facts_changed), (True, True))

    def test_a_letter_is_reused_while_nothing_changes(self):
        self.stream()
        self.assertEqual(self.stream(), {})


class MedicalDetailsInTest(EscalationLettersTestCase):
    def found(self, text, **fields):
        for name, value in fields.items():
            setattr(self.denial, name, value)
        return medical_details_in(text, self.denial)

    def test_finds_the_treatment_and_the_diagnosis(self):
        self.assertEqual(
            self.found("My botox was for migraines."), ["botox", "migraines"]
        )

    def test_a_plain_letter_passes(self):
        text = "Aetna denied a claim for medical care. Please send the plan document."
        self.assertEqual(self.found(text), [])

    def test_a_short_name_matches_only_as_written(self):
        text = "My MRI was denied. Ms. Lee also called."
        self.assertEqual(self.found(text, procedure="MRI", diagnosis="MS"), ["MRI"])


class ApprovalTest(EscalationLettersTestCase):
    def post(self, letter, text=None, **extra):
        return self.client.post(
            reverse("choose_escalation_letter"),
            {
                **self.ref(),
                "escalation_uuid": str(letter.uuid),
                "letter_text": letter.letter_text if text is None else text,
                **extra,
            },
        )

    def approve(self, letter, text=None):
        """Open the review page and press its Approve button."""
        page = self.post(letter, text)
        return self.post(
            letter, text, action="approve", destination=page.context["destination"]
        )

    def stands(self, letter):
        letter = RegulatorEscalation.objects.get(pk=letter.pk)
        return approval_stands(letter, planned_letter_for(letter))

    def test_saving_a_letter_does_not_approve_it(self):
        letter = self.letter()
        response = self.post(letter)
        self.assertNotContains(response, "Print this letter")
        self.assertFalse(self.stands(letter))

    def test_an_approved_letter_can_be_printed(self):
        letter = self.letter()
        self.assertContains(self.approve(letter), "Print this letter")
        self.assertTrue(self.stands(letter))

    def test_the_text_on_the_page_is_what_is_approved(self):
        letter = self.letter()
        self.approve(letter, text="Dear reader,\r\nmy edit.")
        letter.refresh_from_db()
        self.assertEqual(letter.letter_text, "Dear reader,\r\nmy edit.")
        self.assertTrue(self.stands(letter))

    def test_approving_one_letter_approves_no_other(self):
        self.approve(self.letter())
        self.assertFalse(self.stands(self.letter(DOCTOR)))

    def test_an_edit_ends_the_approval(self):
        letter = self.letter()
        self.approve(letter)
        self.post(letter, text="Something else.")
        self.assertFalse(self.stands(letter))

    def test_the_edit_button_ends_the_approval(self):
        letter = self.letter()
        self.approve(letter)
        self.assertContains(self.post(letter, action="edit"), "Approve this letter")
        self.assertFalse(self.stands(letter))

    def test_a_new_destination_ends_the_approval(self):
        letter = self.letter()
        self.approve(letter)
        Denial.objects.filter(pk=self.denial.pk).update(insurance_company="Cigna")
        self.assertFalse(self.stands(letter))

    def test_unticking_the_recipient_ends_the_approval(self):
        letter = self.letter()
        self.approve(letter)
        self.choose()
        self.assertFalse(self.stands(letter))

    def test_a_destination_the_person_did_not_see_is_not_approved(self):
        letter = self.letter()
        response = self.post(letter, action="approve", destination="stale")
        self.assertContains(response, "has changed since you opened this page")
        self.assertFalse(self.stands(letter))

    def test_a_letter_written_under_an_old_choice_is_not_approved(self):
        letter = self.letter(DOCTOR)
        self.choose(DOCTOR, **{DOCTOR: [SHARE_CARE]})
        self.assertContains(self.approve(letter), "changed your choices")
        self.assertFalse(self.stands(letter))

    def test_an_employer_letter_naming_the_treatment_is_not_approved(self):
        self.choose(EMPLOYER)
        letter = self.letter(EMPLOYER, text="They denied my Botox.")
        response = self.approve(letter)
        self.assertContains(response, "but this letter says: Botox")
        self.assertFalse(self.stands(letter))

    def test_an_employer_letter_may_name_the_treatment_if_allowed(self):
        self.choose(EMPLOYER, **{EMPLOYER: [SHARE_CARE]})
        letter = self.letter(EMPLOYER, text="They denied my Botox.")
        self.approve(letter)
        self.assertTrue(self.stands(letter))

    def test_approving_after_the_case_changed_settles_the_warning(self):
        letter = self.letter(edited=True)
        Denial.objects.filter(pk=self.denial.pk).update(denial_text="New text.")
        self.assertContains(self.post(letter), 'id="escalation-facts-changed"')
        self.assertNotContains(self.approve(letter), 'id="escalation-facts-changed"')
        self.assertFalse(self.plan(MEDICAL_DIRECTOR).facts_changed)


class ChoicesFormTest(EscalationLettersTestCase):
    def post(self, **extra):
        return self.client.post(
            reverse("escalation_packet"), {**self.ref(), "your_state": "", **extra}
        )

    def recipient(self, response, kind):
        return next(
            r for r in response.context["recipients"] if r["recipient_type"] == kind
        )

    def test_the_form_saves_who_and_what(self):
        response = self.post(
            save_choices="1", recipient=[EMPLOYER], share_employer=[SHARE_CARE]
        )
        self.assertEqual(response.context["letters_count"], 1)
        self.assertEqual(self.plan(EMPLOYER).shares, (SHARE_CARE,))

    def test_opening_the_page_changes_no_choice(self):
        self.post()
        self.assertFalse(RegulatorEscalation.objects.exists())

    def test_the_employers_note_says_they_learn_of_the_denial(self):
        self.assertContains(self.post(), "tells them that you had a claim denied")

    def test_a_refused_history_is_not_offered(self):
        Denial.objects.filter(pk=self.denial.pk).update(health_history_consent=False)
        offered = self.recipient(self.post(), MEDICAL_DIRECTOR)["shares"]
        self.assertNotIn(SHARE_HEALTH_HISTORY, [s["key"] for s in offered])

    def test_the_history_starts_unticked(self):
        offered = self.recipient(self.post(), MEDICAL_DIRECTOR)["shares"]
        ticked = {s["key"]: s["ticked"] for s in offered}
        self.assertIs(ticked[SHARE_HEALTH_HISTORY], False)
