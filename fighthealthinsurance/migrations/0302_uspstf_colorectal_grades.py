"""Correct the cached colorectal cancer screening recommendation.

The bundled copy gave grade A to ages 45 to 75. The Task Force grades 50 to 75
A and 45 to 49 B. The bundled data only seeds an empty table, so rows already
there need the change made here. An empty table is left empty for the seeding.
"""

from django.db import migrations

_URL = (
    "https://www.uspreventiveservicestaskforce.org/uspstf/recommendation/"
    "colorectal-cancer-screening"
)


def correct_grades(apps, schema_editor):
    Recommendation = apps.get_model("fighthealthinsurance", "USPSTFRecommendation")
    # Only our own bundled row, not one the live API supplied.
    updated = Recommendation.objects.filter(
        uspstf_id="colorectal-cancer-screening",
        population="Adults aged 45 to 75 years",
    ).update(
        population="Adults aged 50 to 75 years",
        short_description=(
            "The USPSTF recommends screening for colorectal cancer in all adults "
            "aged 50 to 75 years."
        ),
        clinical_considerations=(
            "Screening colonoscopy is recommended every 10 years. A positive "
            "stool-based test needs a follow-up colonoscopy for the benefits of "
            "screening to be achieved."
        ),
    )
    if updated:
        Recommendation.objects.get_or_create(
            uspstf_id="colorectal-cancer-screening-45-49",
            defaults={
                "title": "Colorectal Cancer: Screening (ages 45 to 49)",
                "grade": "B",
                "topic": "Colorectal Cancer",
                "population": "Adults aged 45 to 49 years",
                "short_description": (
                    "The USPSTF recommends screening for colorectal cancer in "
                    "adults aged 45 to 49 years."
                ),
                "url": _URL,
                "date_issued": "2021-05-18",
            },
        )


class Migration(migrations.Migration):

    dependencies = [
        ("fighthealthinsurance", "0301_faxestosend_insurance_company"),
    ]

    operations = [
        migrations.RunPython(correct_grades, migrations.RunPython.noop),
    ]
