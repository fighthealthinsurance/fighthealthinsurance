from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("fighthealthinsurance", "0280_humanjudge_arena_verdict_arena"),
    ]

    operations = [
        migrations.AddField(
            model_name="policydocument",
            name="document_type_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("rules", "Its first page (plan_coverage_kind)"),
                    ("staff", "Staff"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="document type found by",
            ),
        ),
        migrations.AlterField(
            model_name="policydocument",
            name="document_type",
            field=models.CharField(
                choices=[
                    ("summary_of_benefits", "Summary of Benefits"),
                    ("medical_policy", "Medical Policy"),
                    ("formulary", "Drug List (Formulary)"),
                    ("other", "Other Policy Document"),
                ],
                default="other",
                max_length=50,
            ),
        ),
        migrations.AlterField(
            model_name="policydocument",
            name="plan_category",
            field=models.CharField(
                blank=True,
                choices=[
                    ("employer_erisa", "Employer Plan (ERISA)"),
                    (
                        "employer_non_erisa",
                        "Employer Plan (Non-ERISA, e.g. government/church)",
                    ),
                    ("federal_employee", "Federal Employee Plan (FEHB)"),
                    (
                        "aca_marketplace",
                        "ACA Marketplace (Healthcare.gov / State Exchange)",
                    ),
                    ("medicare_traditional", "Medicare (Traditional/Original)"),
                    ("medicare_advantage", "Medicare Advantage (Part C)"),
                    ("medicaid_chip", "Medicaid / CHIP"),
                    ("tricare", "TRICARE (Military)"),
                    ("va", "VA Health Care"),
                    ("individual_off_exchange", "Individual Plan (Off-Exchange)"),
                    ("short_term", "Short-Term Health Plan"),
                    ("unknown", "I'm Not Sure"),
                ],
                default="unknown",
                max_length=50,
            ),
        ),
        migrations.AlterField(
            model_name="policydocument",
            name="insurer_name_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("model", "Our model"),
                    ("rules", "Its first page (plan_coverage_kind)"),
                    ("staff", "Staff"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="insurer found by",
            ),
        ),
        migrations.AlterField(
            model_name="policydocument",
            name="plan_year_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("model", "Our model"),
                    ("rules", "Its first page (plan_coverage_kind)"),
                    ("staff", "Staff"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="plan year found by",
            ),
        ),
        migrations.AlterField(
            model_name="policydocument",
            name="plan_category_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("model", "Our model"),
                    ("rules", "Its first page (plan_coverage_kind)"),
                    ("staff", "Staff"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="plan type found by",
            ),
        ),
    ]
