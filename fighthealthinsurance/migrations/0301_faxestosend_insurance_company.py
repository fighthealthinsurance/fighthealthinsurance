from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("fighthealthinsurance", "0300_cms_coverage_matcher_version"),
    ]

    operations = [
        migrations.AddField(
            model_name="faxestosend",
            name="insurance_company",
            field=models.CharField(blank=True, max_length=300, null=True),
        ),
    ]
