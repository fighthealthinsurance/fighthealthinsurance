import hashlib

from django.db import migrations, transaction

#: Rows keyed in one transaction: no lock is held for long.
BATCH = 500


def key_first_copies(apps, schema_editor):
    # The oldest copy each address shared of each file from an appeal gets
    # the key; a second copy stored before the rule keeps none. New pods can
    # store keyed copies while this runs, so a key some row holds is left
    # to it: at the start, and again as each batch is written.
    PolicyDocument = apps.get_model("fighthealthinsurance", "PolicyDocument")
    seen = set(
        PolicyDocument.objects.exclude(appeal_copy_key="").values_list(
            "appeal_copy_key", flat=True
        )
    )
    rows = list(
        PolicyDocument.objects.filter(source="shared_appeal", appeal_copy_key="")
        .exclude(fingerprint="")
        .exclude(hashed_email__isnull=True)
        .exclude(hashed_email="")
        .order_by("created_at", "pk")
        .values_list("pk", "hashed_email", "fingerprint")
    )
    keys = []
    for pk, hashed_email, fingerprint in rows:
        key = hashlib.sha256(f"{hashed_email}:{fingerprint}".encode()).hexdigest()
        if key in seen:
            continue
        seen.add(key)
        keys.append((pk, key))
    for at in range(0, len(keys), BATCH):
        batch = keys[at : at + BATCH]
        with transaction.atomic():
            taken = set(
                PolicyDocument.objects.filter(
                    appeal_copy_key__in=[key for _, key in batch]
                ).values_list("appeal_copy_key", flat=True)
            )
            for pk, key in batch:
                if key in taken:
                    continue
                PolicyDocument.objects.filter(pk=pk, appeal_copy_key="").update(
                    appeal_copy_key=key
                )


class Migration(migrations.Migration):
    # Not one transaction: each batch commits on its own (BATCH).
    atomic = False

    dependencies = [
        ("fighthealthinsurance", "0283_policydocument_appeal_copy_key"),
    ]

    operations = [
        migrations.RunPython(key_first_copies, migrations.RunPython.noop),
    ]
