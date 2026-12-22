"""Clear stored article text that is a web page's source.

A request for an article's PDF was often answered with a web page, and the
page's source was stored as the article's text. The text is read again the
next time the article is attached to an appeal
(PubMedTools.article_as_pdf). A summary made with no abstract had only that
source to go on, so it is cleared too.

Not atomic: each batch commits on its own, and a failed run can be run again.
"""

from django.db import migrations
from django.db.models import Q

BATCH = 500

# Frozen copy of article_text._PAGE_SOURCE.
PAGE_SOURCE = (
    "^[\\s\ufeff]*<(!doctype|!--|[?]xml|"
    "(html|head|body|title|meta|link|script|style|div)(\\s[^<>]*)?/?>)"
)


def clear_page_source(apps, schema_editor):
    Article = apps.get_model("fighthealthinsurance", "PubMedArticleSummarized")
    ids = list(
        Article.objects.filter(text__iregex=PAGE_SOURCE)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    for at in range(0, len(ids), BATCH):
        # Asked again here: the text may have been read properly meanwhile.
        batch = Article.objects.filter(
            pk__in=ids[at : at + BATCH], text__iregex=PAGE_SOURCE
        )
        batch.filter(Q(abstract__isnull=True) | Q(abstract__regex=r"^\s*$")).update(
            text="", basic_summary=None
        )
        batch.update(text="")


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("fighthealthinsurance", "0296_insurance_company_name_review"),
    ]

    operations = [
        migrations.RunPython(clear_page_source, migrations.RunPython.noop),
    ]
