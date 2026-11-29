from django.db import migrations, models


def mark_appeal_insurers(apps, schema_editor):
    # A copy shared from an appeal only ever got its insurer from the denial.
    # Rows staff ever changed an insurer field on in the admin are left
    # alone: a catalog company or plan set there had no mark of its own.
    PolicyDocument = apps.get_model("fighthealthinsurance", "PolicyDocument")
    LogEntry = apps.get_model("admin", "LogEntry")
    ContentType = apps.get_model("contenttypes", "ContentType")
    kind = ContentType.objects.filter(
        app_label="fighthealthinsurance", model="policydocument"
    ).first()
    staff_edited = (
        set(
            LogEntry.objects.filter(
                content_type=kind, change_message__icontains="insur"
            ).values_list("object_id", flat=True)
        )
        if kind is not None
        else set()
    )
    rows = PolicyDocument.objects.filter(
        source="shared_appeal", insurer_name_source=""
    ).exclude(insurer_name="")
    for pk in rows.values_list("pk", flat=True):
        if str(pk) not in staff_edited:
            PolicyDocument.objects.filter(pk=pk, insurer_name_source="").update(
                insurer_name_source="appeal"
            )


def unmark_appeal_insurers(apps, schema_editor):
    PolicyDocument = apps.get_model("fighthealthinsurance", "PolicyDocument")
    PolicyDocument.objects.filter(
        insurer_name_source__in=("appeal", "appeal_ok")
    ).update(insurer_name_source="")


class Migration(migrations.Migration):
    dependencies = [
        ("admin", "0003_logentry_add_action_flag_choices"),
        ("contenttypes", "0002_remove_content_type_name"),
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
