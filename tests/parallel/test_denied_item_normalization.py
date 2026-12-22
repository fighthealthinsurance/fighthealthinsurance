"""The denied-item normalization backfill, its actor ref and its command."""

from io import StringIO
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from fighthealthinsurance import denied_item_normalization
from fighthealthinsurance.denied_item_normalization import (
    backfill,
    normalize_denied_text,
)
from fighthealthinsurance.denied_items_normalize_actor_ref import (
    DeniedItemsNormalizeActorRef,
)
from fighthealthinsurance.management.commands.normalize_denied_items import (
    migrations_pending,
)
from fighthealthinsurance.models import Denial, OngoingChat
from fighthealthinsurance.rest_serializers import DenialModelSerializer


class NormalizeDeniedTextTest(SimpleTestCase):
    def test_spellings_of_one_procedure_share_a_key(self):
        for raw in (
            "MRI Scan",
            "  mri   scan. ",
            "MRI scan - not medically necessary",
            "Not medically necessary: MRI scan",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_denied_text(raw), "mri scan")

    def test_text_that_names_nothing_is_none(self):
        for raw in (None, "", " - ", "Unknown", "N/A", "see attached", "ERISA"):
            with self.subTest(raw=raw):
                self.assertIsNone(normalize_denied_text(raw))

    def test_short_abbreviations_are_kept(self):
        for raw in (
            "PT",
            "PT - not medically necessary",
            "Not medically necessary: PT",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_denied_text(raw), "pt")

    def test_boilerplate_inside_a_word_is_left_alone(self):
        self.assertEqual(normalize_denied_text("Cauterisation"), "cauterisation")

    def test_normalizing_twice_changes_nothing(self):
        once = normalize_denied_text("Zepbound (tirzepatide)")
        self.assertEqual(normalize_denied_text(once), once)


class BackfillTest(TestCase):
    def _denial(self, **kwargs):
        return Denial.objects.create(denial_text="text", hashed_email="hash", **kwargs)

    def test_denial_columns_are_filled_and_the_originals_kept(self):
        denial = self._denial(procedure="MRI  Scan.", diagnosis="Back Pain")
        backfill()
        denial.refresh_from_db()
        self.assertEqual(denial.normalized_procedure, "mri scan")
        self.assertEqual(denial.normalized_diagnosis, "back pain")
        self.assertEqual(denial.procedure, "MRI  Scan.")

    def test_chat_denied_item_is_filled(self):
        chat = OngoingChat.objects.create(denied_item="Wegovy.")
        backfill()
        chat.refresh_from_db()
        self.assertEqual(chat.normalized_denied_item, "wegovy")

    def test_every_page_is_read(self):
        for i in range(5):
            self._denial(procedure=f"Procedure {i}")
            OngoingChat.objects.create(denied_item=f"Item {i}")
        self.assertEqual(
            backfill(batch_size=2),
            {
                "Denial": {"scanned": 5, "updated": 5},
                "OngoingChat": {"scanned": 5, "updated": 5},
            },
        )

    def test_a_second_run_writes_nothing(self):
        self._denial(procedure="MRI")
        backfill()
        self.assertEqual(backfill()["Denial"], {"scanned": 1, "updated": 0})

    def test_an_edited_or_emptied_row_is_brought_up_to_date(self):
        denial = self._denial(procedure="MRI", diagnosis="Back pain")
        backfill()
        Denial.objects.filter(pk=denial.pk).update(procedure="CT Scan", diagnosis=None)
        backfill()
        denial.refresh_from_db()
        self.assertEqual(denial.normalized_procedure, "ct scan")
        self.assertIsNone(denial.normalized_diagnosis)

    def test_a_row_edited_while_it_is_processed_is_left_alone(self):
        denial = self._denial(procedure="MRI")

        def edit_then_normalize(raw):
            Denial.objects.filter(pk=denial.pk).update(procedure="CT scan")
            return normalize_denied_text(raw)

        with patch.object(
            denied_item_normalization, "normalize_denied_text", edit_then_normalize
        ):
            backfill()
        denial.refresh_from_db()
        self.assertIsNone(denial.normalized_procedure)

    def test_a_full_save_of_an_older_copy_keeps_the_normalized_values(self):
        denial = self._denial(procedure="MRI", diagnosis="Back pain")
        older_copy = Denial.objects.get(pk=denial.pk)
        backfill()
        older_copy.save()
        denial.refresh_from_db()
        self.assertEqual(denial.normalized_procedure, "mri")
        self.assertEqual(denial.normalized_diagnosis, "back pain")

    def test_the_denial_api_leaves_the_normalized_columns_out(self):
        denial = self._denial(procedure="MRI Scan.", diagnosis="Back Pain")
        backfill()
        denial.refresh_from_db()
        fields = DenialModelSerializer(denial).data
        self.assertEqual([f for f in fields if f.startswith("normalized_")], [])

    def test_a_migrated_database_has_nothing_pending(self):
        self.assertFalse(migrations_pending())

    def test_the_command_runs_inline(self):
        self._denial(procedure="MRI")
        out = StringIO()
        call_command("normalize_denied_items", "--inline", stdout=out)
        self.assertIn("'updated': 1", out.getvalue())


class ActorLaunchTest(SimpleTestCase):
    def _start(self, ref, ray):
        """``ref.start()`` against ``ray``, a module double."""
        ref_module = "fighthealthinsurance.denied_items_normalize_actor_ref"
        with patch("fighthealthinsurance.base_actor_ref.ray", ray), patch(
            f"{ref_module}.ray", ray
        ), patch("fighthealthinsurance.base_actor_ref.time.sleep"), patch(
            "fighthealthinsurance.base_actor_ref._NAME_RELEASE_WAIT_SECONDS", 0.01
        ):
            return ref.start()

    def test_an_actor_from_an_earlier_launch_is_replaced(self):
        ref = DeniedItemsNormalizeActorRef()
        old, new = MagicMock(), MagicMock()
        ref.actor_class = MagicMock()
        ref.actor_class.options.return_value.remote.return_value = new
        ray = MagicMock()
        # start's lookup, the wait for the name's release, then get's lookup.
        ray.get_actor.side_effect = [old, ValueError(), ValueError()]
        actor, task = self._start(ref, ray)
        ray.kill.assert_called_once_with(old, no_restart=True)
        self.assertIs(actor, new)
        self.assertIs(task, new.backfill.remote.return_value)

    def test_an_earlier_actor_that_cannot_be_killed_is_not_reused(self):
        ref = DeniedItemsNormalizeActorRef()
        old, ray = MagicMock(), MagicMock()
        ray.get_actor.return_value = old
        ray.kill.side_effect = RuntimeError("no")
        with self.assertRaises(RuntimeError):
            self._start(ref, ray)
        old.backfill.remote.assert_not_called()

    def test_a_killed_actor_still_holding_its_name_is_not_reused(self):
        old, ray = MagicMock(), MagicMock()
        ray.get_actor.return_value = old
        with self.assertRaises(RuntimeError):
            self._start(DeniedItemsNormalizeActorRef(), ray)
        old.backfill.remote.assert_not_called()

    def test_a_failed_lookup_of_the_earlier_actor_fails_the_launch(self):
        old, ray = MagicMock(), MagicMock()
        ray.get_actor.side_effect = [ConnectionError("cluster busy"), old]
        with self.assertRaises(ConnectionError):
            self._start(DeniedItemsNormalizeActorRef(), ray)
        old.backfill.remote.assert_not_called()

    def _command(self, pending, **options):
        """Run the command against a cluster double; returns (start, sleep)."""
        module = "fighthealthinsurance.management.commands.normalize_denied_items"
        with patch("ray.is_initialized", return_value=True), patch(
            "ray.wait", return_value=([], [])
        ), patch(f"{module}.migrations_pending", side_effect=pending), patch(
            f"{module}.time.sleep"
        ) as sleep, patch.object(
            DeniedItemsNormalizeActorRef, "start", return_value=(None, None)
        ) as start:
            try:
                call_command("normalize_denied_items", stdout=StringIO(), **options)
            except CommandError as e:
                self.error = e
        return start, sleep

    def test_it_waits_for_the_deploys_migrations(self):
        start, sleep = self._command([True, True, False])
        self.assertEqual(sleep.call_count, 2)
        start.assert_called_once_with()

    def test_migrations_that_never_finish_start_nothing(self):
        start, _sleep = self._command([True], migration_wait=0)
        self.assertIn("still pending", str(self.error))
        start.assert_not_called()

    def test_no_cluster_is_an_error_and_starts_nothing(self):
        with patch("ray.is_initialized", return_value=False), patch(
            "ray.init", side_effect=ConnectionError("no cluster")
        ), patch.object(DeniedItemsNormalizeActorRef, "start") as start:
            with self.assertRaises(CommandError):
                call_command("normalize_denied_items")
        start.assert_not_called()
