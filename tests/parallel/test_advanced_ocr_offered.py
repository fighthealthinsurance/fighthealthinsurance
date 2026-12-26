"""The upload page offers the on-device advanced OCR option only when
ADVANCED_OCR_OFFERED is on; the option is hidden, not disabled, while the
engine is broken."""

from django.test import TestCase, override_settings
from django.urls import reverse


class AdvancedOcrOfferedTest(TestCase):
    @override_settings(ADVANCED_OCR_OFFERED=False)
    def test_the_option_is_absent_when_not_offered(self):
        # Explicit, so an ADVANCED_OCR_OFFERED in the caller's environment
        # cannot fail this; the default itself is pinned in the parallel-unit
        # source test (review).
        response = self.client.get(reverse("scan"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="advanced_ocr_enabled"')
        self.assertNotContains(response, "advanced_ocr_section")

    @override_settings(ADVANCED_OCR_OFFERED=True)
    def test_the_option_appears_unchecked_when_offered(self):
        response = self.client.get(reverse("scan"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="advanced_ocr_enabled"')
        html = response.content.decode()
        tag = html[html.index('<input type="checkbox" id="advanced_ocr_enabled"') :]
        tag = tag[: tag.index(">") + 1]
        self.assertNotIn("checked", tag)
        self.assertContains(response, "Better text recognition for photos and scans")
        # Hugging Face by its plain name, as the place the download comes
        # from; never the host name or anything a reviewer needs.
        self.assertContains(response, "from Hugging Face")
        self.assertNotContains(response, "huggingface.co")
        section = html[html.index('id="advanced_ocr_section"') : html.index("</label>", html.index('id="advanced_ocr_section"'))]
        self.assertNotRegex(section, r"\b[a-z0-9-]+\.(?:co|com|net|org|io|ai)\b", "a host name is in the option's copy")
        # The status line and the remove-model control ship with the option,
        # both hidden until there is something to say or remove.
        self.assertContains(response, 'id="advanced_ocr_status"')
        self.assertContains(response, 'id="advanced_ocr_remove_model"')
        html = response.content.decode()
        # Each element's OWN opening tag, so a `hidden` on the neighbour
        # cannot stand in for a missing one (review).
        for element_id in ("advanced_ocr_status", "advanced_ocr_remove_model"):
            start = html.rindex("<", 0, html.index(f'id="{element_id}"'))
            tag = html[start : html.index(">", start) + 1]
            self.assertRegex(tag, r"\bhidden\b", f"{element_id} is visible before there is anything to say or remove")
