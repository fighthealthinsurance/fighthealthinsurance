"""The direct fax page: fax a PDF the person already has, with no appeal.

The fax runs through the same pipeline as an appeal fax, so these also cover
the parts of that pipeline that used to assume a denial: precheck, the
stranded-fax backstop, and the follow-up email's wording.
"""

import io
from datetime import timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from pypdf import PdfWriter

from fighthealthinsurance.fax_send_core import fax_followup_subject, precheck_fax
from fighthealthinsurance.fax_status import STATUS_MISSING_DENIAL, STATUS_OK
from fighthealthinsurance.helpers.fax_helpers import (
    DIRECT_FAX_MAX_PAGES,
    DIRECT_FAX_PER_EMAIL,
    DIRECT_FAX_PER_NUMBER,
    FAX_RESEND_WINDOW,
    MAX_RESENDS_PER_NUMBER,
    REQUESTED_SEND_GRACE,
    SendFaxHelper,
)
from fighthealthinsurance.models import Denial, FaxesToSend, KnownNonFaxNumber

EMAIL = "sender@example.com"
NUMBER = "415-555-0100"
DISPATCH = "fighthealthinsurance.helpers.fax_helpers._dispatch_or_ray_fax"


def pdf_bytes(pages: int = 1, password: str = "") -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=612, height=792)
    if password:
        writer.encrypt(password)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def direct_fax_row(**fields) -> FaxesToSend:
    values = dict(
        paid=True,
        direct=True,
        hashed_email=Denial.get_hashed_email(EMAIL),
        email=EMAIL,
        appeal_text="",
        destination=NUMBER,
    )
    values.update(fields)
    return FaxesToSend.objects.create(**values)


@override_settings(RECAPTCHA_PUBLIC_KEY="", RECAPTCHA_PRIVATE_KEY="")
class DirectFaxViewTest(TestCase):
    url = reverse("direct-fax")

    def post(self, document=None, **fields):
        data = {
            "name": "Pat Example",
            "email": EMAIL,
            "fax_phone": NUMBER,
            "i_may_send_this": "on",
            "fax_pwyw": "0",
            "document": SimpleUploadedFile(
                "letter.pdf",
                pdf_bytes() if document is None else document,
                content_type="application/pdf",
            ),
        }
        data.update(fields)
        return self.client.post(self.url, data)

    def test_page_renders_the_form(self):
        response = self.client.get(self.url)
        self.assertContains(response, 'name="document"')

    @patch(DISPATCH)
    def test_free_fax_is_staged_dispatched_and_redirects(self, dispatch):
        response = self.post()
        self.assertRedirects(
            response, reverse("direct-fax-sent"), fetch_redirect_response=False
        )
        fax = FaxesToSend.objects.get()
        dispatch.assert_called_once_with(fax.hashed_email, str(fax.uuid))
        self.assertEqual(
            (fax.direct, fax.paid, fax.destination, fax.name, fax.denial_id),
            (True, True, NUMBER, "Pat Example", None),
        )

    @patch(DISPATCH)
    def test_staged_fax_keeps_the_uploaded_pdf(self, _dispatch):
        document = pdf_bytes(pages=2)
        self.post(document=document)
        self.assertEqual(FaxesToSend.objects.get().get_fax_document(), document)

    @patch(DISPATCH)
    def test_the_uploaded_pdf_is_not_stored_where_files_expire(self, _dispatch):
        # It is the only copy: nothing could rebuild it once the bucket's
        # lifecycle rule removed it, and the resend link outlives that week.
        from fighthealthinsurance.models import EXPIRING_PREFIX

        self.post()
        name = FaxesToSend.objects.get().combined_document_enc.name
        self.assertFalse(name.startswith(EXPIRING_PREFIX), name)

    @patch(DISPATCH)
    def test_a_file_that_is_not_a_pdf_is_refused(self, dispatch):
        response = self.post(document=b"just some text, not a pdf")
        self.assertContains(response, "We can only fax PDF files")
        dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_a_pdf_over_the_page_limit_is_refused(self, dispatch):
        response = self.post(document=pdf_bytes(pages=DIRECT_FAX_MAX_PAGES + 1))
        self.assertContains(response, f"we can fax up to {DIRECT_FAX_MAX_PAGES}")
        self.assertFalse(FaxesToSend.objects.exists())

    @patch(DISPATCH)
    def test_a_password_protected_pdf_is_refused(self, dispatch):
        response = self.post(document=pdf_bytes(password="secret"))
        self.assertContains(response, "password protected")
        dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_the_permission_box_is_required(self, dispatch):
        response = self.post(i_may_send_this="")
        self.assertEqual(response.status_code, 200)
        dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_one_email_is_limited_per_day(self, dispatch):
        for i in range(DIRECT_FAX_PER_EMAIL):
            direct_fax_row(destination=f"415-555-01{i:02d}")
        response = self.post(fax_phone="415-555-0199")
        self.assertContains(response, "the most we can send for one person")
        dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_one_number_is_limited_per_day_however_it_is_written(self, dispatch):
        for i in range(DIRECT_FAX_PER_NUMBER):
            direct_fax_row(
                email=f"other{i}@example.com",
                hashed_email=Denial.get_hashed_email(f"other{i}@example.com"),
                destination="(415) 555-0100",
            )
        response = self.post(fax_phone="1-415-555-0100")
        self.assertContains(response, "faxes to that number")
        dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_faxes_older_than_a_day_do_not_count_toward_the_limit(self, dispatch):
        for _ in range(DIRECT_FAX_PER_EMAIL):
            old = direct_fax_row()
            FaxesToSend.objects.filter(pk=old.pk).update(
                date=timezone.now() - timedelta(days=2)
            )
        self.post()
        dispatch.assert_called_once()

    @patch(DISPATCH)
    def test_another_requests_reservation_counts_toward_the_limit(self, dispatch):
        # A request racing this one has created its row (paid=False, no
        # document yet) but not finished: it still holds a place.
        for _ in range(DIRECT_FAX_PER_EMAIL - 1):
            direct_fax_row()
        direct_fax_row(paid=False)
        response = self.post()
        self.assertContains(response, "the most we can send for one person")
        dispatch.assert_not_called()

    @patch(DISPATCH)
    def test_a_refused_request_leaves_no_reservation_behind(self, _dispatch):
        for _ in range(DIRECT_FAX_PER_EMAIL):
            direct_fax_row()
        self.post()
        self.assertEqual(FaxesToSend.objects.count(), DIRECT_FAX_PER_EMAIL)

    @patch(
        "fighthealthinsurance.fax_views.fax_checkout_url",
        side_effect=RuntimeError("stripe is down"),
    )
    @patch(DISPATCH)
    def test_a_checkout_failure_still_says_the_fax_is_sending(
        self, dispatch, _checkout
    ):
        response = self.post(fax_pwyw="5")
        self.assertRedirects(
            response,
            reverse("direct-fax-sent") + "?payment=unavailable",
            fetch_redirect_response=False,
        )
        dispatch.assert_called_once()

    def test_sent_page_says_when_payment_could_not_start(self):
        response = self.client.get(
            reverse("direct-fax-sent"), {"payment": "unavailable"}
        )
        self.assertContains(response, "please don't send it again")

    @patch(DISPATCH, side_effect=RuntimeError("no sender reachable"))
    def test_a_failed_dispatch_keeps_nothing_and_says_so(self, _dispatch):
        response = self.post()
        self.assertContains(response, "nothing was sent")
        self.assertFalse(FaxesToSend.objects.exists())

    @patch("fighthealthinsurance.fax_views.fax_checkout_url")
    @patch(DISPATCH)
    def test_a_paid_fax_goes_to_checkout_after_it_starts_sending(
        self, dispatch, checkout
    ):
        checkout.return_value = "https://checkout.example/session"
        response = self.post(fax_pwyw="5")
        self.assertRedirects(
            response,
            "https://checkout.example/session",
            fetch_redirect_response=False,
        )
        dispatch.assert_called_once()

    @patch(DISPATCH)
    def test_an_out_of_range_amount_sends_nothing(self, dispatch):
        response = self.post(fax_pwyw="custom", fax_amount_custom="5000")
        self.assertContains(response, "Fax amount must be between 0 and 1000.")
        dispatch.assert_not_called()

    def test_sent_page_thanks_a_payer(self):
        response = self.client.get(reverse("direct-fax-sent"), {"paid": "1"})
        self.assertContains(response, "Thank you for paying")


class DirectFaxFollowUpPageTest(TestCase):
    """The follow-up link's page for a direct fax: a new number is held to
    the direct fax page's daily limits, and nothing calls the fax an
    appeal."""

    OTHER_NUMBER = "415-555-0177"

    def failed_fax(self, days_ago=0, **fields) -> FaxesToSend:
        fax = direct_fax_row(sent=True, fax_success=False, **fields)
        if days_ago:
            FaxesToSend.objects.filter(pk=fax.pk).update(
                date=timezone.now() - timedelta(days=days_ago)
            )
        return fax

    def fill_the_number(self, number):
        for i in range(DIRECT_FAX_PER_NUMBER):
            email = f"other{i}@example.com"
            direct_fax_row(
                email=email,
                hashed_email=Denial.get_hashed_email(email),
                destination=number,
            )

    def open(self, fax):
        return self.client.get(
            reverse(
                "fax-followup",
                kwargs={"uuid": fax.uuid, "hashed_email": fax.hashed_email},
            ),
            follow=True,
        )

    def resend(self, fax, number):
        ref = self.open(fax).context["form"].initial["fax_ref"]
        with patch(DISPATCH) as dispatch:
            response = self.client.post(
                reverse("fax-followup-page"), {"fax_phone": number, "fax_ref": ref}
            )
        return response, dispatch

    def test_a_number_at_its_daily_limit_is_a_form_error(self):
        fax = self.failed_fax()
        self.fill_the_number(self.OTHER_NUMBER)
        response, dispatch = self.resend(fax, "1 (415) 555-0177")
        self.assertContains(response, "faxes to that number")
        dispatch.assert_not_called()
        fax.refresh_from_db()
        self.assertEqual(fax.destination, NUMBER)

    def test_resend_itself_refuses_a_number_at_its_daily_limit(self):
        # As when another fax takes the last place after the page's check.
        fax = self.failed_fax()
        self.fill_the_number(self.OTHER_NUMBER)
        with patch(DISPATCH) as dispatch:
            sent = SendFaxHelper.resend(
                self.OTHER_NUMBER, str(fax.uuid), fax.hashed_email
            )
        self.assertFalse(sent)
        dispatch.assert_not_called()

    def test_losing_the_last_place_to_another_fax_is_a_form_error(self):
        fax = self.failed_fax()

        def another_takes_it(**_kwargs):
            self.fill_the_number(self.OTHER_NUMBER)
            return False

        with patch.object(SendFaxHelper, "resend", side_effect=another_takes_it):
            response, _dispatch = self.resend(fax, self.OTHER_NUMBER)
        self.assertContains(response, "faxes to that number")

    def test_a_new_number_under_the_limit_is_sent_to(self):
        fax = self.failed_fax()
        _response, dispatch = self.resend(fax, self.OTHER_NUMBER)
        dispatch.assert_called_once()

    def test_a_persons_last_fax_of_the_day_can_go_to_a_corrected_number(self):
        # The fax itself is one of the day's, so correcting its number is not
        # one more.
        for i in range(DIRECT_FAX_PER_EMAIL - 1):
            direct_fax_row(destination=f"415-555-01{i:02d}")
        _response, dispatch = self.resend(self.failed_fax(), self.OTHER_NUMBER)
        dispatch.assert_called_once()

    def test_an_older_fax_is_held_to_the_persons_daily_limit(self):
        fax = self.failed_fax(days_ago=2)
        for i in range(DIRECT_FAX_PER_EMAIL):
            direct_fax_row(destination=f"415-555-01{i:02d}")
        response, dispatch = self.resend(fax, self.OTHER_NUMBER)
        self.assertContains(response, "the most we can send for one person")
        dispatch.assert_not_called()

    def test_the_number_on_file_can_be_tried_again_at_its_daily_limit(self):
        fax = self.failed_fax()
        self.fill_the_number(NUMBER)
        _response, dispatch = self.resend(fax, NUMBER)
        dispatch.assert_called_once()

    def test_an_appeal_fax_has_no_daily_limit(self):
        fax = self.failed_fax(direct=False)
        self.fill_the_number(self.OTHER_NUMBER)
        _response, dispatch = self.resend(fax, self.OTHER_NUMBER)
        dispatch.assert_called_once()

    def test_an_older_fax_sent_to_a_new_number_today_counts_toward_its_limit(self):
        for i in range(DIRECT_FAX_PER_NUMBER):
            email = f"other{i}@example.com"
            fax = self.failed_fax(
                days_ago=2, email=email, hashed_email=Denial.get_hashed_email(email)
            )
            self.resend(fax, self.OTHER_NUMBER)
        refusal = SendFaxHelper.direct_fax_refusal(EMAIL, self.OTHER_NUMBER)
        self.assertIn("faxes to that number", refusal or "")

    def test_retrying_older_faxes_takes_none_of_the_persons_places_today(self):
        for i in range(DIRECT_FAX_PER_EMAIL):
            number = f"415-555-01{i:02d}"
            fax = self.failed_fax(days_ago=2, destination=number)
            _response, dispatch = self.resend(fax, number)
            dispatch.assert_called_once()
        self.assertIsNone(SendFaxHelper.direct_fax_refusal(EMAIL, self.OTHER_NUMBER))

    def test_the_form_asks_for_a_fax_number_not_one_for_appeals(self):
        response = self.open(self.failed_fax())
        self.assertContains(response, "is a fax number, not a phone number.")
        self.assertNotContains(response, "fax number for appeals")

    def test_a_known_voice_line_is_turned_back_without_calling_it_an_appeal(self):
        KnownNonFaxNumber.objects.create(number="4155550177")
        response, dispatch = self.resend(self.failed_fax(), self.OTHER_NUMBER)
        dispatch.assert_not_called()
        self.assertContains(response, "this is a fax number</label>")
        self.assertNotContains(response, "fax number for appeals")

    def test_a_used_up_number_does_not_send_them_to_their_insurer(self):
        fax = self.failed_fax(
            resends_by_number={
                SendFaxHelper.resend_number_key(NUMBER): MAX_RESENDS_PER_NUMBER
            }
        )
        response, _dispatch = self.resend(fax, NUMBER)
        self.assertContains(response, "Please check the number and enter")
        self.assertNotContains(response, "with your insurance company")

    def test_a_delivered_one_says_to_call_whoever_it_went_to(self):
        response = self.open(direct_fax_row(sent=True, fax_success=True))
        self.assertContains(response, "calling whoever you sent it to")
        self.assertNotContains(response, "Call your insurance company")

    def test_past_the_window_it_links_to_the_direct_fax_page(self):
        fax = self.failed_fax(days_ago=FAX_RESEND_WINDOW.days + 1)
        response = self.open(fax)
        self.assertContains(
            response,
            f'<a href="{reverse("direct-fax")}">Send a new fax</a>',
            status_code=404,
        )
        self.assertNotContains(response, "Start a new appeal", status_code=404)


class DirectFaxPipelineTest(TestCase):
    def test_precheck_sends_a_direct_fax_with_no_denial(self):
        self.assertEqual(precheck_fax(direct_fax_row()), STATUS_OK)

    def test_precheck_still_stops_an_appeal_fax_with_no_denial(self):
        with patch("fighthealthinsurance.fax_send_core.send_fax_status_notification"):
            status = precheck_fax(direct_fax_row(direct=False))
        self.assertEqual(status, STATUS_MISSING_DENIAL)

    def test_a_stranded_direct_fax_is_sent_again(self):
        fax = direct_fax_row()
        FaxesToSend.objects.filter(pk=fax.pk).update(
            date=timezone.now() - REQUESTED_SEND_GRACE - timedelta(minutes=1)
        )
        self.assertIn(
            (fax.hashed_email, str(fax.uuid)), SendFaxHelper.stranded_faxes()
        )

    def test_a_direct_fax_whose_staging_failed_is_never_sent(self):
        fax = direct_fax_row(paid=False)
        FaxesToSend.objects.filter(pk=fax.pk).update(
            date=timezone.now() - REQUESTED_SEND_GRACE - timedelta(minutes=1)
        )
        self.assertEqual(SendFaxHelper.stranded_faxes(), [])

    def test_follow_up_subject_does_not_call_a_direct_fax_an_appeal(self):
        self.assertNotIn("appeal", fax_followup_subject(True, False, direct=True))
