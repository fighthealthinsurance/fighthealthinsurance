from django.db import migrations, models


def mark_appeal_insurers(apps, schema_editor):
    # A copy shared from an appeal only ever got its insurer from the denial.
    PolicyDocument = apps.get_model("fighthealthinsurance", "PolicyDocument")
    PolicyDocument.objects.filter(
        source="shared_appeal", insurer_name_source=""
    ).exclude(insurer_name="").update(insurer_name_source="appeal")


def unmark_appeal_insurers(apps, schema_editor):
    PolicyDocument = apps.get_model("fighthealthinsurance", "PolicyDocument")
    PolicyDocument.objects.filter(
        insurer_name_source__in=("appeal", "appeal_ok")
    ).update(insurer_name_source="")


class Migration(migrations.Migration):
    dependencies = [
        ("fighthealthinsurance", "0280_humanjudge_arena_verdict_arena"),
    ]

    operations = [
        migrations.AlterField(
            model_name="policydocument",
            name="insurer_name_source",
            field=models.CharField(
                blank=True,
                choices=[
                    ("model", "Our model"),
                    ("staff", "Staff"),
                    ("appeal", "The appeal, not checked against the file"),
                    ("appeal_ok", "The appeal, and the file names it"),
                ],
                db_default="",
                default="",
                max_length=10,
                verbose_name="insurer found by",
            ),
        ),
        migrations.RunPython(mark_appeal_insurers, unmark_appeal_insurers),
    ]
