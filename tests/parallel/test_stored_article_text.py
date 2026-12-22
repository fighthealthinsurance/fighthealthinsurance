"""The text stored for a PubMed article, and the PDF an appeal attaches when no
PDF of the article can be fetched (PubMedTools.article_as_pdf)."""

import importlib
import os
from unittest.mock import AsyncMock, patch

from asgiref.sync import async_to_sync
from django.apps import apps as django_apps
from django.db import DatabaseError
from django.test import TestCase
from metapub.pubmedarticle import PubMedArticle

from fighthealthinsurance.models import PubMedArticleSummarized
from fighthealthinsurance.pubmed_tools import PubMedTools
from tests.conftest import skip_if_pandoc_cannot_make_pdf
from tests.nih_fakes import PUBMED_ARTICLE_XML, PUBMED_PMID
from tests.pdf_fixtures import pandoc_stand_in, pdf_text

PAGE = (
    "<html><head><title>Preparing to download ...</title></head>"
    "<body><h1>Preparing to download ...</h1></body></html>"
)
ABSTRACT = "Adults who took the medication had fewer infections."
PMC_TEXT = "Results\n\nInfections fell where BMI was ≥ 35."


class ArticleTextTestCase(TestCase):
    """No link to a PDF is found, and PubMed Central has ``PMC_TEXT``."""

    def setUp(self):
        self.pmc_text = self._patch("_fetch_pmc_text", AsyncMock(return_value=PMC_TEXT))
        self.link = self._patch("_find_article_url", AsyncMock(return_value=None))
        self.link_text = self._patch("_fetch_text_from_url", AsyncMock(return_value=""))
        self._patch("_url_sources", lambda *args: [])
        self.enterContext(
            patch(
                "fighthealthinsurance.utils.pubmed_fetcher.article_by_pmid",
                side_effect=lambda pmid: PubMedArticle(PUBMED_ARTICLE_XML),
            )
        )

    def _patch(self, name, stand_in):
        return self.enterContext(patch.object(PubMedTools, name, stand_in))

    def _article(self, **kwargs) -> PubMedArticleSummarized:
        fields = {
            "pmid": PUBMED_PMID,
            "title": "Preventive medication",
            "abstract": ABSTRACT,
            "basic_summary": "Fewer infections.",
        }
        return PubMedArticleSummarized.objects.create(**{**fields, **kwargs})


class StoredTextTest(ArticleTextTestCase):
    def setUp(self):
        super().setUp()
        self.summarize = self.enterContext(
            patch(
                "fighthealthinsurance.pubmed_tools.ml_router.summarize",
                AsyncMock(return_value="Fewer infections."),
            )
        )

    def _stored(self) -> PubMedArticleSummarized:
        async_to_sync(PubMedTools().do_article_summary)(PUBMED_PMID)
        return PubMedArticleSummarized.objects.get(pmid=PUBMED_PMID)

    def test_the_pubmed_central_text_is_stored_and_summarized(self):
        self.assertEqual(self._stored().text, PMC_TEXT)
        self.assertEqual(self.summarize.call_args.kwargs["text"], PMC_TEXT)

    def test_an_article_not_in_pubmed_central_is_read_from_its_link(self):
        self.pmc_text.return_value = ""
        self.link.return_value = "https://example.com/paper.pdf"
        self.link_text.return_value = "Text of the PDF."
        self.assertEqual(self._stored().text, "Text of the PDF.")

    def test_an_article_with_no_text_anywhere_keeps_its_abstract(self):
        self.pmc_text.return_value = ""
        stored = self._stored()
        self.assertFalse(stored.text)
        self.assertIn("made-up study", stored.abstract)


class ArticlePdfTest(ArticleTextTestCase):
    def _pdf(self, article: PubMedArticleSummarized) -> str:
        path = async_to_sync(PubMedTools().article_as_pdf)(article)
        assert path is not None
        self.addCleanup(os.unlink, path)
        self.addCleanup(os.unlink, path.removesuffix(".pdf"))
        with open(path, "rb") as f:
            return pdf_text(f.read())

    def _stand_in_for_pandoc(self):
        self.enterContext(
            patch(
                "fighthealthinsurance.pubmed_tools._try_pandoc_engines",
                pandoc_stand_in(),
            )
        )

    def test_a_stored_web_page_is_replaced_by_the_article_text(self):
        self._stand_in_for_pandoc()
        article = self._article(text=PAGE)
        text = self._pdf(article)
        self.assertNotIn("Preparing to download", text)
        self.assertIn(ABSTRACT, text)
        self.assertIn("Infections fell", text)

    def test_the_article_text_is_stored_for_next_time(self):
        self._stand_in_for_pandoc()
        article = self._article(text=PAGE)
        self._pdf(article)
        article.refresh_from_db()
        self.assertEqual(article.text, PMC_TEXT)

    def test_a_summary_of_only_the_web_page_goes_with_it(self):
        self._stand_in_for_pandoc()
        for abstract, summary in (("", None), (ABSTRACT, "Fewer infections.")):
            with self.subTest(abstract=abstract):
                article = self._article(text=PAGE, abstract=abstract)
                self._pdf(article)
                article.refresh_from_db()
                self.assertEqual(article.basic_summary, summary)

    def test_article_text_that_cannot_be_stored_is_still_printed(self):
        self._stand_in_for_pandoc()
        article = self._article(text=PAGE)
        with patch(
            "fighthealthinsurance.pubmed_tools.PubMedArticleSummarized.objects.filter",
            side_effect=DatabaseError("locked"),
        ):
            self.assertIn("Infections fell", self._pdf(article))

    def test_a_stored_web_page_with_no_article_text_leaves_the_abstract(self):
        self._stand_in_for_pandoc()
        self.pmc_text.return_value = ""
        text = self._pdf(self._article(text=PAGE))
        self.assertNotIn("Preparing to download", text)
        self.assertIn(ABSTRACT, text)

    def test_stored_article_text_is_used_without_asking_again(self):
        self._stand_in_for_pandoc()
        self.assertIn("Stored body", self._pdf(self._article(text="Stored body.")))
        self.pmc_text.assert_not_called()

    def test_an_article_with_only_a_web_page_stored_is_not_attached(self):
        self.pmc_text.return_value = ""
        article = self._article(abstract="", text=PAGE)
        self.assertIsNone(async_to_sync(PubMedTools().article_as_pdf)(article))

    @skip_if_pandoc_cannot_make_pdf
    def test_a_comparison_in_an_article_is_printed(self):
        article = self._article(text="Offered where BMI ≥ 35 and TNF-α < 5.")
        self.assertIn("BMI >= 35 and TNF-alpha < 5.", self._pdf(article))


class ClearPageSourceMigrationTest(ArticleTextTestCase):
    def _migrated(self, **kwargs) -> PubMedArticleSummarized:
        article = self._article(**kwargs)
        importlib.import_module(
            "fighthealthinsurance.migrations.0297_clear_page_source_from_articles"
        ).clear_page_source(django_apps, None)
        article.refresh_from_db()
        return article

    def test_a_web_page_is_cleared_and_the_summary_of_the_abstract_kept(self):
        article = self._migrated(text=f"\ufeff\n{PAGE}")
        self.assertEqual(article.text, "")
        self.assertEqual(article.basic_summary, "Fewer infections.")

    def test_a_summary_of_only_a_web_page_is_cleared(self):
        for abstract in ("", None):
            with self.subTest(abstract=abstract):
                self.assertIsNone(
                    self._migrated(text=PAGE, abstract=abstract).basic_summary
                )

    def test_article_text_is_kept(self):
        for text in (
            "Methods: we compared <b>two</b> groups, p < 0.05.",
            "<LOD (below the limit of detection) in both groups.",
        ):
            with self.subTest(text=text):
                self.assertEqual(self._migrated(text=text).text, text)
