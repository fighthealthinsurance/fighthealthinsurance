"""
Reading the text of a published article.

:func:`pmc_article_text` reads the XML that NCBI's API gives for a PubMed
Central article. :func:`is_page_source` spots a web page's source, which is
never an article's text: publishers and PubMed Central answer a request for a
PDF with a page of their own often enough (a landing page, a browser check).
:func:`printable` spells out the characters our PDF engines cannot print.
"""

import re
import unicodedata
from functools import lru_cache
from typing import Optional

from lxml import etree

#: Text that opens with a doctype, a comment, an XML declaration or a whole tag
#: that a page or a part of one opens with. An article can open with "<LOD", for
#: below the limit of detection. Migration 0297 has its own copy.
_PAGE_SOURCE = re.compile(
    "^[\\s\ufeff]*<(!doctype|!--|[?]xml|"
    "(html|head|body|title|meta|link|script|style|div)(\\s[^<>]*)?/?>)",
    re.IGNORECASE,
)

_PARAGRAPHS = frozenset(
    ["p", "sec", "title", "list", "list-item", "def-item", "disp-quote", "boxed-text"]
)
_FORMULAS = frozenset(["disp-formula", "disp-formula-group", "inline-formula"])
# A table or formula read cell by cell runs its numbers together. A label is a
# section's or list item's number.
_LEFT_OUT = frozenset(
    [
        "chem-struct-wrap",
        "fig",
        "fig-group",
        "fn",
        "graphic",
        "inline-graphic",
        "label",
        "media",
        "supplementary-material",
        "table",
        "table-wrap",
        "table-wrap-group",
    ]
)


def is_page_source(text: Optional[str]) -> bool:
    """Whether ``text`` is a web page's source rather than prose."""
    return _PAGE_SOURCE.match(text or "") is not None


def _superscript(element: etree._Element, inner: str) -> str:
    """A raised citation as [12] and a raised power as ^9, so that neither
    reads as part of the number or word before it."""
    cites = element.find(".//xref") is not None or any(
        parent.tag == "xref" for parent in element.iterancestors()
    )
    return f"[{inner.strip()}]" if cites else f"^{inner.strip()}"


def _text_of(element: etree._Element) -> str:
    """The text inside ``element``, with a blank line around each paragraph."""
    # Comments, processing instructions and entities have no string tag.
    tag = element.tag if isinstance(element.tag, str) else None
    if tag is None or tag in _LEFT_OUT:
        return ""
    if tag in _FORMULAS:
        return "[formula]"
    parts = [re.sub(r"\s+", " ", element.text or "")]
    for child in element:
        parts.append(_text_of(child))
        parts.append(re.sub(r"\s+", " ", child.tail or ""))
    inner = "".join(parts)
    if tag == "break":
        return " "
    if tag == "sup" and inner.strip():
        return _superscript(element, inner)
    return f"\n\n{inner}\n\n" if tag in _PARAGRAPHS else inner


def pmc_article_text(xml: bytes, max_chars: int) -> str:
    """The body of a PubMed Central article as paragraphs, at most
    ``max_chars`` characters of it. Tables, figures and formulas are left out.

    "" when there is no body: some publishers let the API give only the
    article's details.
    """
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        body = etree.fromstring(xml, parser).find("article/body")
    except etree.XMLSyntaxError:
        return ""
    if body is None:
        return ""
    paragraphs = (
        re.sub(r" +", " ", part).strip() for part in _text_of(body).split("\n\n")
    )
    return "\n\n".join(p for p in paragraphs if p)[:max_chars].rstrip()


# Beyond ASCII and Latin-1, what both pdflatex and xelatex print with pandoc's
# default font. pdflatex stops at any other character. xelatex leaves it out
# and carries on, so "BMI \u2265 35" prints as "BMI 35".
_PRINTS = frozenset(
    "\u2013\u2014\u2018\u2019\u201a\u201c\u201d\u201e\u2020\u2021\u2022\u2030\u20ac\u2122"
    "\u2190\u2191\u2192\u2193"
    "ĄąĆćČčĎďĘęĚěĞğİıŁłŃńŇňŐőŒœŘřŚśŞşŠšŤťŮůŰűŹźŻżŽž"
)
_SPELLED = {
    "\u2010": "-",  # hyphen
    "\u2011": "-",  # non-breaking hyphen
    "\u2012": "-",  # figure dash
    "\u2015": "\u2014",  # horizontal bar
    "\u2032": "'",  # prime
    "\u2033": '"',  # double prime
    "\u2206": "Delta",  # increment
    "\u2211": "sum",
    "\u2212": "-",  # minus
    "\u2215": "/",  # division slash
    "\u2217": "*",  # asterisk operator
    "\u2219": "\u00b7",  # bullet operator
    "\u221a": "square root of ",
    "\u221e": "infinity",
    "\u223c": "~",  # tilde operator
    "\u2243": "~",
    "\u2245": "~",
    "\u2248": "~",  # almost equal to
    "\u2260": "not equal to",
    "\u2264": "<=",
    "\u2265": ">=",
    "\u2266": "<=",
    "\u2267": ">=",
    "\u226a": "<<",
    "\u226b": ">>",
    "\u22c5": "\u00b7",  # dot operator
    "\u2a7d": "<=",
    "\u2a7e": ">=",
    "\u03bc": "\u00b5",  # Greek mu as the micro sign
}
_GREEK = re.compile(r"GREEK (SMALL|CAPITAL) LETTER (?:FINAL )?(\w+)")
# Raised digits and signs, unless all of them are the Latin-1 ones that print.
_RAISED = re.compile(
    "[\u00b9\u00b2\u00b3]*[\u2070\u2074-\u207b][\u00b9\u00b2\u00b3\u2070\u2074-\u207b]*"
)


@lru_cache(maxsize=4096)
def _printable_char(char: str) -> str:
    if " " <= char <= "~" or "\u00a1" <= char <= "\u00ff" or char in _PRINTS:
        return char if char != "\u00ad" else ""  # a soft hyphen is not shown
    if char == "\n":
        return char
    if char in _SPELLED:
        return _SPELLED[char]
    category = unicodedata.category(char)
    if char == "\t" or category in ("Zs", "Zl", "Zp"):
        return " "
    if category in ("Cc", "Cf", "Mn", "Me"):
        return ""
    greek = _GREEK.match(unicodedata.name(char, ""))
    if greek:
        name = greek[2].lower()
        return name.capitalize() if greek[1] == "CAPITAL" else name
    plain = unicodedata.normalize("NFKD", char)
    return "[?]" if plain == char else "".join(map(_printable_char, plain))


def printable(text: Optional[str]) -> str:
    """``text`` in characters that every PDF engine we use prints: \u2265 as >=,
    \u03b1 as alpha, a raised 9 as ^9. One with no spelling here becomes [?]."""
    text = unicodedata.normalize("NFC", text or "")
    text = _RAISED.sub(lambda m: "^" + unicodedata.normalize("NFKC", m[0]), text)
    return "".join(map(_printable_char, text))
