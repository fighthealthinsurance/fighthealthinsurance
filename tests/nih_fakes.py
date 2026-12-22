"""NIH services, answered from here so that no test depends on them.

The RxNav replies are the ones it gave in December 2026 for "physical therapy",
which is no drug: no exact match, then a weak guess whose record is empty. The
PubMed article has the shape of a real record and made-up contents.
"""

import contextlib
import copy
from unittest.mock import patch

from metapub.pubmedarticle import PubMedArticle

RXNAV_REPLIES = {
    "/rxcui.json?": {"idGroup": {}},
    "/approximateTerm.json?": {
        "approximateGroup": {
            "inputTerm": None,
            "candidate": [
                {
                    "rxcui": "220290",
                    "rxaui": "1913257",
                    "score": "10.64626293182373",
                    "rank": "1",
                    "source": "MMSL",
                }
            ],
        }
    },
    "/properties.json": {},
    "/related.json?": {
        "relatedGroup": {
            "rxcui": None,
            "conceptGroup": [
                {"tty": "BN"},
                {"tty": "IN"},
                {"tty": "PIN"},
                {"tty": "SBD"},
                {"tty": "SCD"},
            ],
        }
    },
}

PUBMED_PMID = "10000001"
PUBMED_ARTICLE_XML = f"""<?xml version="1.0"?>
<PubmedArticleSet>
  <PubmedArticle>
    <MedlineCitation Status="MEDLINE" Owner="NLM">
      <PMID Version="1">{PUBMED_PMID}</PMID>
      <Article PubModel="Print">
        <Journal>
          <JournalIssue CitedMedium="Print">
            <Volume>1</Volume>
            <Issue>2</Issue>
            <PubDate><Year>2025</Year><Month>Mar</Month></PubDate>
          </JournalIssue>
          <Title>Journal of Example Medicine</Title>
          <ISOAbbreviation>J Example Med</ISOAbbreviation>
        </Journal>
        <ArticleTitle>Preventive medication in adults at higher risk of infection.</ArticleTitle>
        <Pagination><MedlinePgn>10-20</MedlinePgn></Pagination>
        <Abstract>
          <AbstractText>In this made-up study, adults at higher risk who took a
          daily preventive medication had fewer infections than those who did
          not.</AbstractText>
        </Abstract>
        <AuthorList CompleteYN="Y">
          <Author ValidYN="Y">
            <LastName>Crumpler</LastName>
            <ForeName>Rebecca</ForeName>
            <Initials>R</Initials>
          </Author>
        </AuthorList>
        <Language>eng</Language>
        <PublicationTypeList>
          <PublicationType UI="D016428">Journal Article</PublicationType>
        </PublicationTypeList>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="pubmed">{PUBMED_PMID}</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>
</PubmedArticleSet>
"""


async def rxnav_reply(self, url, session):
    """Stands in for ``RxNormTools._fetch_json``."""
    for path, reply in RXNAV_REPLIES.items():
        if path in url:
            return copy.deepcopy(reply)
    return None


@contextlib.contextmanager
def pubmed_finds_one_article():
    """Every PubMed search finds the article above, with no free full text.

    Yields the mock that stands in for the search.
    """
    fetcher = "fighthealthinsurance.utils.pubmed_fetcher"
    with (
        patch(f"{fetcher}.pmids_for_query", return_value=[PUBMED_PMID]) as search,
        patch(
            f"{fetcher}.article_by_pmid",
            side_effect=lambda pmid: PubMedArticle(PUBMED_ARTICLE_XML),
        ),
        patch(
            "fighthealthinsurance.pubmed_tools.PubMedTools._find_article_url",
            return_value=None,
        ),
    ):
        yield search
