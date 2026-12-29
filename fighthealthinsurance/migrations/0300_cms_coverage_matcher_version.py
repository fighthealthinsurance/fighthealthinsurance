from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("fighthealthinsurance", "0299_unsent_emails"),
    ]

    operations = [
        migrations.AddField(
            model_name="cmscoveragecache",
            name="matcher_version",
            field=models.PositiveSmallIntegerField(db_default=0, default=0),
        ),
    ]
