from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("fighthealthinsurance", "0299_unsent_emails"),
    ]

    operations = [
        migrations.AddField(
            model_name="cmscoveragecache",
            name="generic_matcher_stamp",
            field=models.CharField(
                blank=True, db_default="", default="", max_length=32
            ),
        ),
        migrations.AddField(
            model_name="cmscoveragecache",
            name="medicare_matcher_stamp",
            field=models.CharField(
                blank=True, db_default="", default="", max_length=32
            ),
        ),
    ]
