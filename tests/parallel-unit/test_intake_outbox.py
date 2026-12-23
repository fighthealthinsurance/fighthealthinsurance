"""The intake outbox: append-only IntakeJourneyEvent rows, Temporal-first
delivery with Signal-With-Start, a two-phase relay (short locked claim, then
delivery with no lock held). These are the process-death tests at both
handoff boundaries that every external review asked for, plus the
review-7/8 regressions."""

import asyncio
import contextlib
import datetime
import smtplib
import tempfile
import uuid
from unittest.mock import AsyncMock, Mock, patch

import pytest
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.db import transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from loguru import logger

from fighthealthinsurance import common_view_logic, intake_outbox
from fighthealthinsurance.models import Denial, IntakeJourneyEvent, PlanDocuments

_INTAKE_ON = dict(
    TEMPORAL_ENABLED=True,
    TEMPORAL_APPEAL_JOURNEY_ENABLED=True,
    TEMPORAL_INTAKE_JOURNEY_ENABLED=True,
    TEMPORAL_APPEAL_TASK_QUEUE="q-appeal",
    TEMPORAL_INTAKE_TASK_QUEUE="q-intake",
)
_CLIENT = "fighthealthinsurance.temporal_client.get_temporal_client"
_EMAIL = "person@example.com"


def _make_denial(denial_id, raw_email=_EMAIL):
    return Denial.objects.create(
        denial_id=denial_id,
        denial_text="Coverage for the requested MRI was denied as not medically necessary.",
        semi_sekret="sekret",
        hashed_email=Denial.get_hashed_email(raw_email),
        raw_email=raw_email,
        gen_attempts=3,
    )


def _plan_document():
    """A plan document as the step gets one: a file, whose contents it
    fingerprints so each appeal keeps one copy."""
    return ContentFile(b"Summary Plan Description for the plan", name="plan.txt")


@contextlib.contextmanager
def _stored_in_a_temporary_directory():
    """Plan documents stored here are written to a directory that goes with
    the test, rolled-back rows' files included."""
    storage = PlanDocuments._meta.get_field("plan_document_enc").storage
    with tempfile.TemporaryDirectory() as directory:
        with patch.object(storage, "backends", [FileSystemStorage(location=directory)]):
            yield


def _client(start_side_effect=None, describe_side_effect=None, describe_status=None):
    """A Temporal client stand-in recording start_workflow / describe /
    signal calls. ``describe_status`` sets the described execution's status
    (a Mock, i.e. not RUNNING, when omitted)."""
    client = Mock()
    client.start_workflow = AsyncMock(side_effect=start_side_effect)
    handle = Mock()
    description = Mock()
    if describe_status is not None:
        description.status = describe_status
    handle.describe = AsyncMock(
        side_effect=describe_side_effect, return_value=description
    )
    handle.signal = AsyncMock()
    client.get_workflow_handle = Mock(return_value=handle)
    return client


def _pending(denial, event, **extra):
    """An intent row as a committed mutation would have left it."""
    return IntakeJourneyEvent.objects.create(denial=denial, event_type=event, **extra)


def _reuse(kwargs):
    from temporalio.common import WorkflowIDReusePolicy

    return kwargs["id_reuse_policy"], WorkflowIDReusePolicy


def _update_denial_owner():
    """The helper class that owns _update_denial (located by shape so the
    test does not pin a class name)."""
    for value in vars(common_view_logic).values():
        if isinstance(value, type) and "_update_denial" in vars(value):
            return value
    raise AssertionError("no class in common_view_logic defines _update_denial")


@override_settings(**_INTAKE_ON)
class TestIntent(TransactionTestCase):
    def test_intent_commits_with_the_mutation_or_not_at_all(self):
        denial = _make_denial(8101)
        try:
            with transaction.atomic():
                denial.save()
                assert intake_outbox.record_intent(denial, intake_outbox.INTAKE_STARTED)
                raise RuntimeError("simulated failure after the save")
        except RuntimeError:
            pass
        assert not IntakeJourneyEvent.objects.filter(denial=denial).exists()

    def test_failing_intent_insert_rolls_back_plan_documents_too(self):
        """Review 8: plan documents, the denial update, and the intent are
        ONE transaction -- an intent failure rolls the documents back."""
        denial = _make_denial(8102)
        owner = _update_denial_owner()
        with _stored_in_a_temporary_directory():
            with patch(_CLIENT, AsyncMock(return_value=_client())):
                with patch.object(
                    intake_outbox,
                    "record_intent",
                    side_effect=RuntimeError("insert failed"),
                ):
                    with pytest.raises(RuntimeError):
                        owner._update_denial(denial, plan_documents=[_plan_document()])
        assert PlanDocuments.objects.filter(denial=denial).count() == 0
        assert not IntakeJourneyEvent.objects.filter(denial=denial).exists()

    def test_update_denial_commits_documents_denial_and_intent_together(self):
        denial = _make_denial(8103)
        owner = _update_denial_owner()
        with _stored_in_a_temporary_directory():
            with patch(_CLIENT, AsyncMock(return_value=_client())):
                owner._update_denial(
                    denial, plan_documents=[_plan_document()], health_history="history"
                )
        assert PlanDocuments.objects.filter(denial=denial).count() == 1
        denial.refresh_from_db()
        assert denial.health_history == "history"
        row = IntakeJourneyEvent.objects.get(
            denial=denial, event_type=intake_outbox.INTAKE_STARTED
        )
        assert row.acked_at is not None

    def test_stale_denial_save_cannot_clobber_event_state(self):
        """Review-7 regression: outbox state must not live on Denial, where a
        full-row save() from a stale instance overwrites what another request
        set. Load a stale instance, ack via another path, save the stale one:
        the event is untouched."""
        stale = _make_denial(8104)
        stale = Denial.objects.get(pk=stale.pk)
        row = _pending(stale, intake_outbox.INTAKE_STARTED)
        IntakeJourneyEvent.objects.filter(pk=row.pk).update(acked_at=timezone.now())
        stale.denial_text = "edited by a slow request"
        stale.save()
        row.refresh_from_db()
        assert row.acked_at is not None


@override_settings(**_INTAKE_ON)
class TestFormCompletedRecordedEarly(TransactionTestCase):
    """Review 8 blocker: the FORM_COMPLETED intent must exist the moment the
    authenticated lookup succeeds -- before enrichment, research, RAG, or
    reserve logic can crash and make a completed user look abandoned."""

    def setUp(self):
        super().setUp()
        for target in (
            "fighthealthinsurance.common_view_logic.get_rag_context_for_denial",
            "fighthealthinsurance.common_view_logic.MLCitationsHelper.generate_citations_for_denial",
        ):
            patcher = patch(target, new_callable=AsyncMock, return_value=None)
            patcher.start()
            self.addCleanup(patcher.stop)
        pmt_patcher = patch(
            "fighthealthinsurance.common_view_logic.AppealsBackendHelper.pmt"
        )
        pmt = pmt_patcher.start()
        pmt.find_context_for_denial = AsyncMock(return_value=None)
        self.addCleanup(pmt_patcher.stop)

    @patch("fighthealthinsurance.common_view_logic.appealGenerator")
    def test_intent_exists_after_the_first_post_auth_yield(self, mock_gen):
        from asgiref.sync import async_to_sync

        denial = _make_denial(8105)
        mock_gen.make_appeals.return_value = iter([])

        async def drive():
            agen = common_view_logic.AppealsBackendHelper.generate_appeals(
                {
                    "denial_id": denial.denial_id,
                    "email": _EMAIL,
                    "semi_sekret": denial.semi_sekret,
                }
            )
            try:
                await agen.__anext__()  # init status (now post-auth, post-intent)
                await agen.__anext__()  # keepalive
            finally:
                await agen.aclose()

        with patch(_CLIENT, AsyncMock(return_value=_client())):
            async_to_sync(drive)()
        assert IntakeJourneyEvent.objects.filter(
            denial=denial, event_type=intake_outbox.FORM_COMPLETED
        ).exists()


@override_settings(**_INTAKE_ON)
class TestDelivery(TransactionTestCase):
    def test_failed_delivery_never_raises_and_schedules_backoff(self):
        """Handoff #1 process death: the denial committed, Temporal was
        unreachable. The request must not fail; the row records a retry."""
        denial = _make_denial(8106)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        with patch(_CLIENT, AsyncMock(return_value=_client(ConnectionError("down")))):
            assert intake_outbox.deliver(row) is False
        row.refresh_from_db()
        assert row.acked_at is None
        assert row.attempts == 1
        assert row.last_error == "ConnectionError"
        assert row.last_error_at is not None
        assert row.next_attempt_at > timezone.now() + datetime.timedelta(seconds=20)

    def test_ack_failure_after_temporal_accepts_never_raises(self):
        """Finding 3: the whole post-commit path is one exception boundary.
        Temporal accepted but the ack UPDATE blows up: no exception reaches
        the request; the row stays pending for the relay."""
        denial = _make_denial(8107)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        real_filter = IntakeJourneyEvent.objects.filter

        def exploding_filter(*args, **kwargs):
            if "acked_at__isnull" in kwargs:
                raise RuntimeError("database went away during ack")
            return real_filter(*args, **kwargs)

        with patch(_CLIENT, AsyncMock(return_value=_client())):
            with patch.object(IntakeJourneyEvent.objects, "filter", exploding_filter):
                assert intake_outbox.deliver(row) is False
        row.refresh_from_db()
        assert row.acked_at is None

    def test_form_completed_uses_signal_with_start_allow_duplicate(self):
        denial = _make_denial(8108)
        row = _pending(denial, intake_outbox.FORM_COMPLETED)
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.deliver(row) is True
        kwargs = client.start_workflow.call_args.kwargs
        policy, Policy = _reuse(kwargs)
        assert kwargs["id"] == f"intake-{denial.uuid}"
        assert kwargs["start_signal"] == "form_completed"
        assert policy == Policy.ALLOW_DUPLICATE
        assert kwargs["task_queue"] == "q-intake"
        assert client.start_workflow.call_args.args[1].appeal_task_queue == "q-appeal"
        row.refresh_from_db()
        assert row.acked_at is not None

    def test_form_completed_already_started_is_not_an_ack(self):
        from temporalio.exceptions import WorkflowAlreadyStartedError

        denial = _make_denial(8109)
        row = _pending(denial, intake_outbox.FORM_COMPLETED)
        err = WorkflowAlreadyStartedError(
            f"intake-{denial.uuid}", "IntakeJourneyWorkflow"
        )
        with patch(_CLIENT, AsyncMock(return_value=_client(err))):
            assert intake_outbox.deliver(row) is False
        row.refresh_from_db()
        assert row.acked_at is None and row.attempts == 1

    def test_intake_started_rejection_acks_only_when_execution_exists(self):
        from temporalio.exceptions import WorkflowAlreadyStartedError

        denial = _make_denial(8110)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        err = WorkflowAlreadyStartedError(
            f"intake-{denial.uuid}", "IntakeJourneyWorkflow"
        )
        client = _client(start_side_effect=err)
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.deliver(row) is True
        policy, Policy = _reuse(client.start_workflow.call_args.kwargs)
        assert client.start_workflow.call_args.kwargs["task_queue"] == "q-intake"
        assert policy == Policy.REJECT_DUPLICATE
        client.get_workflow_handle.return_value.describe.assert_awaited_once()
        row.refresh_from_db()
        assert row.acked_at is not None

    def test_intake_started_rejection_without_execution_stays_pending(self):
        from temporalio.exceptions import WorkflowAlreadyStartedError

        denial = _make_denial(8111)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        err = WorkflowAlreadyStartedError(
            f"intake-{denial.uuid}", "IntakeJourneyWorkflow"
        )
        client = _client(start_side_effect=err, describe_side_effect=RuntimeError("no"))
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.deliver(row) is False
        row.refresh_from_db()
        assert row.acked_at is None and row.attempts == 1


@override_settings(**_INTAKE_ON)
class TestRelay(TransactionTestCase):
    def test_relay_delivers_pending_start_and_re_signals_lost_completion(self):
        d1 = _make_denial(8112)
        d2 = _make_denial(8113)
        _pending(d1, intake_outbox.INTAKE_STARTED)
        _pending(d2, intake_outbox.INTAKE_STARTED, acked_at=timezone.now())
        _pending(d2, intake_outbox.FORM_COMPLETED)
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            first = intake_outbox.sweep()
            second = intake_outbox.sweep()
        assert first["delivered"] == 2 and first["backlog"] == 0
        assert second["attempted"] == 0
        assert client.start_workflow.await_count == 2
        assert not IntakeJourneyEvent.objects.filter(
            acked_at__isnull=True, event_type__in=intake_outbox.DELIVERABLE_EVENTS
        ).exists()

    def test_one_temporal_client_per_batch(self):
        for i in range(3):
            _pending(_make_denial(8114 + i), intake_outbox.INTAKE_STARTED)
        connect = AsyncMock(return_value=_client())
        with patch(_CLIENT, connect):
            counts = intake_outbox.sweep()
        assert counts["delivered"] == 3
        assert connect.await_count == 1

    def test_claim_holds_no_lock_and_request_path_defers_to_a_live_claim(self):
        """Review 8/9: claim first (short transaction, committed), deliver
        with no lock. A request-path delivery of the same event during the
        relay's window is NOT blocked by a lock -- but it respects the live
        claim (skips, returns False) instead of racing the relay, and the
        relay then delivers and acks exactly once."""
        denial = _make_denial(8117)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        claims = intake_outbox.claim_batch()
        assert [pk for pk, _ in claims] == [row.pk]
        row.refresh_from_db()
        assert row.claimed_token is not None and row.claimed_until is not None
        # The request path arrives while the relay "is on the wire".
        inline_client = _client()
        with patch(_CLIENT, AsyncMock(return_value=inline_client)):
            assert intake_outbox.deliver(row) is False
        inline_client.start_workflow.assert_not_awaited()
        row.refresh_from_db()
        assert row.claimed_token == claims[0][1]  # claim untouched
        from asgiref.sync import async_to_sync

        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            counts = async_to_sync(intake_outbox.adeliver_claimed)(claims)
        assert counts["delivered"] == 1 and counts["lost_claim"] == 0
        row.refresh_from_db()
        assert row.acked_at is not None

    def test_conditional_ack_matches_zero_rows_when_claim_was_stolen(self):
        """The token, not the row, authorizes the ack: a claim re-issued to a
        newer run (expiry) means this run's ack must not land."""
        from asgiref.sync import async_to_sync

        denial = _make_denial(8118)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        stale = uuid.uuid4()
        IntakeJourneyEvent.objects.filter(pk=row.pk).update(
            claimed_token=uuid.uuid4(),
            claimed_until=timezone.now() + datetime.timedelta(minutes=2),
        )
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            counts = async_to_sync(intake_outbox.adeliver_claimed)([(row.pk, stale)])
        assert counts["lost_claim"] == 1
        client.start_workflow.assert_not_awaited()
        row.refresh_from_db()
        assert row.acked_at is None

    def test_expired_claim_is_eligible_again(self):
        denial = _make_denial(8119)
        row = _pending(
            denial,
            intake_outbox.INTAKE_STARTED,
            claimed_token=uuid.uuid4(),
            claimed_until=timezone.now() - datetime.timedelta(seconds=1),
        )
        old_token = row.claimed_token
        claims = intake_outbox.claim_batch()
        assert [pk for pk, _ in claims] == [row.pk]
        row.refresh_from_db()
        assert row.claimed_token != old_token
        assert row.claimed_until > timezone.now()

    def test_live_claim_is_skipped(self):
        denial = _make_denial(8120)
        _pending(
            denial,
            intake_outbox.INTAKE_STARTED,
            claimed_token=uuid.uuid4(),
            claimed_until=timezone.now() + datetime.timedelta(minutes=1),
        )
        assert intake_outbox.claim_batch() == []

    def test_backoff_doubles_and_caps(self):
        assert intake_outbox.backoff_seconds(1) == 30
        assert intake_outbox.backoff_seconds(2) == 60
        assert intake_outbox.backoff_seconds(3) == 120
        assert intake_outbox.backoff_seconds(20) == 3600

    def test_row_scheduled_for_later_is_not_retried_early(self):
        denial = _make_denial(8121)
        _pending(
            denial,
            intake_outbox.INTAKE_STARTED,
            attempts=3,
            next_attempt_at=timezone.now() + datetime.timedelta(minutes=5),
        )
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            counts = intake_outbox.sweep()
        client.start_workflow.assert_not_awaited()
        assert counts["attempted"] == 0 and counts["backlog"] == 1
        assert counts["oldest_pending_seconds"] >= 0

    def test_poison_row_does_not_stop_later_rows(self):
        """One row whose delivery explodes (a bug, not a transport error) is
        logged and skipped; the rows behind it deliver."""
        poison = _make_denial(8122)
        healthy = _make_denial(8123)
        _pending(poison, intake_outbox.INTAKE_STARTED)
        _pending(healthy, intake_outbox.INTAKE_STARTED)
        real_call = intake_outbox._acall

        async def call_or_explode(denial, event, client=None):
            if denial.pk == poison.pk:
                raise RuntimeError("bug in delivery")
            return await real_call(denial, event, client=client)

        with patch(_CLIENT, AsyncMock(return_value=_client())):
            with patch.object(intake_outbox, "_acall", call_or_explode):
                counts = intake_outbox.sweep()
        assert counts["delivered"] == 1 and counts["failed"] == 1
        assert counts["systemic"] is False  # a bug is not a transport outage
        assert IntakeJourneyEvent.objects.get(denial=healthy).acked_at is not None

    def test_permanently_failing_row_does_not_starve_newer_rows(self):
        old = _make_denial(8124)
        new = _make_denial(8125)
        _pending(old, intake_outbox.INTAKE_STARTED)
        with patch(_CLIENT, AsyncMock(return_value=_client(ConnectionError("down")))):
            intake_outbox.sweep()
        _pending(new, intake_outbox.INTAKE_STARTED)
        with patch(_CLIENT, AsyncMock(return_value=_client())):
            counts = intake_outbox.sweep()
        assert counts["delivered"] == 1
        assert IntakeJourneyEvent.objects.get(denial=new).acked_at is not None
        old_row = IntakeJourneyEvent.objects.get(denial=old)
        assert old_row.acked_at is None and old_row.attempts == 1
        assert old_row.claimed_token is None  # released with the backoff

    def test_time_budget_defers_unstarted_rows(self):
        for i in range(2):
            _pending(_make_denial(8126 + i), intake_outbox.INTAKE_STARTED)
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            counts = intake_outbox.sweep(time_budget=-1)
        assert counts["deferred"] == 2 and counts["attempted"] == 0
        client.start_workflow.assert_not_awaited()

    def test_per_call_timeout_is_a_transport_failure(self):
        denial = _make_denial(8128)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)

        async def hang(*args, **kwargs):
            await asyncio.sleep(3600)

        client = _client(start_side_effect=hang)
        with patch(_CLIENT, AsyncMock(return_value=client)):
            with patch.object(intake_outbox, "RPC_TIMEOUT_SECONDS", 0.05):
                counts = intake_outbox.sweep()
        assert counts["failed"] == 1 and counts["systemic"] is True
        row.refresh_from_db()
        assert row.last_error == "TimeoutError"

    def test_relay_is_inert_while_intake_is_dark(self):
        denial = _make_denial(8129)
        _pending(denial, intake_outbox.INTAKE_STARTED)
        client = _client()
        with override_settings(TEMPORAL_INTAKE_JOURNEY_ENABLED=False):
            with patch(_CLIENT, AsyncMock(return_value=client)):
                counts = intake_outbox.sweep()
                assert (
                    intake_outbox.record_intent(denial, intake_outbox.FORM_COMPLETED)
                    is None
                )
        assert counts["skipped_disabled"] == 1
        client.start_workflow.assert_not_awaited()
        assert IntakeJourneyEvent.objects.filter(denial=denial).count() == 1


@override_settings(**_INTAKE_ON)
class TestRelayCommand(TransactionTestCase):
    def _run(self):
        from io import StringIO

        from django.core.management import call_command

        out = StringIO()
        call_command("deliver_intake_events", stdout=out)
        return out.getvalue()

    def test_rows_waiting_on_backoff_exit_zero(self):
        denial = _make_denial(8130)
        _pending(denial, intake_outbox.INTAKE_STARTED)
        with patch(_CLIENT, AsyncMock(return_value=_client(ConnectionError("down")))):
            # First run: every attempt fails at the transport level -> systemic.
            from django.core.management.base import CommandError

            with pytest.raises(CommandError):
                self._run()
        # Second run: the row is now waiting on backoff, nothing attempted.
        with patch(_CLIENT, AsyncMock(return_value=_client())):
            out = self._run()
        assert "backlog=1" in out and "attempted=0" in out

    def test_client_connect_failure_exits_non_zero(self):
        from django.core.management.base import CommandError

        denial = _make_denial(8131)
        _pending(denial, intake_outbox.INTAKE_STARTED)
        with patch(_CLIENT, AsyncMock(side_effect=ConnectionError("no temporal"))):
            with pytest.raises(CommandError):
                self._run()
        row = IntakeJourneyEvent.objects.get(denial=denial)
        assert row.acked_at is None  # claim expires; next run re-delivers

    def test_run_logs_backlog_and_counts(self):
        denial = _make_denial(8132)
        _pending(denial, intake_outbox.INTAKE_STARTED)
        with patch(_CLIENT, AsyncMock(return_value=_client())):
            out = self._run()
        assert "delivered=1" in out and "backlog=0" in out
        assert "oldest_pending_seconds=" in out


@override_settings(**_INTAKE_ON)
class TestNudge(TransactionTestCase):
    def _send(self, denial, side_effect=None):
        from asgiref.sync import async_to_sync

        from fighthealthinsurance import intake_journey_core

        with patch.object(
            intake_journey_core,
            "_asend_message",
            new_callable=AsyncMock,
            side_effect=side_effect,
        ) as send:
            sent = async_to_sync(intake_journey_core.send_abandonment_nudge)(
                denial.hashed_email, str(denial.uuid)
            )
        return sent, send

    def _claim(self, denial):
        return IntakeJourneyEvent.objects.get(
            denial=denial, event_type=intake_outbox.NUDGE_CLAIMED
        )

    def test_nudge_claim_is_single_shot(self):
        denial = _make_denial(8133)
        first, send1 = self._send(denial)
        second, send2 = self._send(denial)
        assert first is True and send1.await_count == 1
        assert second is False and send2.await_count == 0
        claim = self._claim(denial)
        assert claim.outcome == intake_outbox.OUTCOME_SENT
        assert claim.sent_at is not None and claim.attempted_at is not None

    def test_nudge_skipped_when_form_completed(self):
        denial = _make_denial(8134)
        _pending(denial, intake_outbox.FORM_COMPLETED)
        sent, send = self._send(denial)
        assert sent is False
        send.assert_not_awaited()
        claim = self._claim(denial)
        assert claim.outcome == intake_outbox.OUTCOME_SKIPPED_COMPLETED
        assert claim.sent_at is None

    def test_ambiguous_smtp_failure_keeps_the_claim(self):
        """The provider may have accepted the message: never release the
        claim, record the failure, and a retry sends nothing."""
        denial = _make_denial(8135)
        with pytest.raises(RuntimeError):
            self._send(denial, side_effect=RuntimeError("smtp hiccup"))
        claim = self._claim(denial)
        assert claim.outcome == intake_outbox.OUTCOME_SMTP_FAILED
        assert claim.sent_at is None
        again, send = self._send(denial)
        assert again is False
        send.assert_not_awaited()

    def test_a_failed_nudge_logs_why_without_the_persons_mailbox(self):
        from asgiref.sync import async_to_sync
        from temporalio.exceptions import ApplicationError

        from fighthealthinsurance import intake_journey_core
        from fighthealthinsurance.activities import intake_journey

        denial = _make_denial(8136)
        logged = []
        # As in production, where tracebacks don't show variables.
        sink = logger.add(logged.append, level="ERROR", diagnose=False)
        try:
            with (
                patch.object(
                    intake_journey_core,
                    "_asend_message",
                    new_callable=AsyncMock,
                    side_effect=smtplib.SMTPDataError(550, b"no such user person"),
                ),
                pytest.raises(ApplicationError),
            ):
                async_to_sync(intake_journey.send_abandonment_nudge)(
                    denial.hashed_email, str(denial.uuid)
                )
        finally:
            logger.remove(sink)
        (entry,) = logged
        assert "no such user p*****" in entry
        assert "user person" not in entry

    def test_the_nudge_links_back_to_the_case_without_naming_it(self):
        import hashlib

        from django.urls import reverse

        from fighthealthinsurance.models import IntakeResumePoint

        denial = _make_denial(8150)
        sent, send = self._send(denial)
        assert sent is True
        message = send.call_args.args[0]
        body = message.body
        ((html, _),) = message.alternatives
        point = IntakeResumePoint.objects.get(denial=denial)
        prefix = reverse("intake_resume_link", args=["TOKEN"]).replace("TOKEN", "")
        token = body.split(prefix, 1)[1].split()[0]
        assert hashlib.sha256(token.encode("utf-8")).hexdigest() == point.token_digest
        # The HTML button opens the same link, for the person alone: the
        # link opens the case with the address beside it.
        assert f'{prefix}{token}"' in html
        assert message.to == [_EMAIL]
        assert not message.cc and not message.bcc
        for detail in (
            denial.hashed_email,
            str(denial.uuid),
            denial.semi_sekret,
            "fighthealthinsurance.com\n",
        ):
            assert detail not in body, detail
            assert detail not in html, detail

    def test_a_nudge_that_cannot_be_built_says_so_and_sends_nothing(self):
        from fighthealthinsurance import intake_journey_core

        from asgiref.sync import async_to_sync

        denial = _make_denial(8160)
        with (
            patch.object(
                intake_journey_core,
                "build_fallback_email",
                side_effect=RuntimeError("template"),
            ),
            patch.object(
                intake_journey_core, "_asend_message", new_callable=AsyncMock
            ) as send,
        ):
            with pytest.raises(RuntimeError):
                async_to_sync(intake_journey_core.send_abandonment_nudge)(
                    denial.hashed_email, str(denial.uuid)
                )
        send.assert_not_awaited()
        claim = self._claim(denial)
        assert claim.outcome == intake_outbox.OUTCOME_NOT_BUILT
        assert claim.sent_at is None
        # Single-shot: the claim stays, so a later run sends nothing either.
        again, send_again = self._send(denial)
        assert again is False and send_again.await_count == 0

    def test_no_link_is_minted_or_sent_while_the_intake_journey_is_off(self):
        from fighthealthinsurance.models import IntakeResumePoint

        denial = _make_denial(8151)
        with override_settings(TEMPORAL_INTAKE_JOURNEY_ENABLED=False):
            sent, send = self._send(denial)
        assert sent is False
        send.assert_not_awaited()
        assert not IntakeResumePoint.objects.filter(denial=denial).exists()
        assert not IntakeJourneyEvent.objects.filter(denial=denial).exists()

    def test_a_case_a_professional_created_or_was_added_to_gets_no_reminder(self):
        from django.contrib.auth import get_user_model

        from fhi_users.models import ProfessionalUser
        from fighthealthinsurance.models import (
            IntakeResumePoint,
            SecondaryDenialProfessionalRelation,
        )

        professional = ProfessionalUser.objects.create(
            user=get_user_model().objects.create_user(
                username="nudge-pro", email="nudge-pro@clinic.example"
            ),
            active=True,
            npi_number="1234567890",
        )
        for denial_id, held_by in (
            (8158, "creating_professional"),
            (8159, "secondary_professional"),
        ):
            with self.subTest(held_by=held_by):
                denial = _make_denial(denial_id)
                if held_by == "secondary_professional":
                    SecondaryDenialProfessionalRelation.objects.create(
                        denial=denial, professional=professional
                    )
                else:
                    Denial.objects.filter(pk=denial.pk).update(
                        **{held_by: professional}
                    )
                sent, send = self._send(denial)
                assert sent is False
                send.assert_not_awaited()
                assert not IntakeResumePoint.objects.filter(denial=denial).exists()
                assert not IntakeJourneyEvent.objects.filter(denial=denial).exists()

    def test_an_email_withdrawn_while_the_nudge_waits_gets_no_nudge(self):
        """Unticking the box after the claim but before the send stops it."""
        denial = _make_denial(8162)
        claim_nudge = intake_outbox.aclaim_nudge

        async def claim_then_withdraw(d):
            claim = await claim_nudge(d)
            await Denial.objects.filter(pk=d.pk).aupdate(raw_email=None)
            return claim

        with patch.object(intake_outbox, "aclaim_nudge", claim_then_withdraw):
            sent, send = self._send(denial)

        assert sent is False
        send.assert_not_awaited()

    def test_a_nudge_skipped_for_a_finished_form_mints_no_link(self):
        from fighthealthinsurance.models import IntakeResumePoint

        denial = _make_denial(8152)
        _pending(denial, intake_outbox.FORM_COMPLETED)
        self._send(denial)
        assert not IntakeResumePoint.objects.filter(denial=denial).exists()


@override_settings(**_INTAKE_ON)
class TestClosure(TransactionTestCase):
    def _close(self, denial):
        from asgiref.sync import async_to_sync

        from fighthealthinsurance import intake_journey_core

        return async_to_sync(intake_journey_core.close_incomplete_journey)(
            denial.hashed_email, str(denial.uuid)
        )

    def test_closing_a_journey_deletes_its_resume_link(self):
        from asgiref.sync import async_to_sync

        from fighthealthinsurance import intake_resume
        from fighthealthinsurance.models import IntakeResumePoint

        denial = _make_denial(8153)
        async_to_sync(intake_resume.amint_link)(denial)
        assert self._close(denial) is True
        assert not IntakeResumePoint.objects.filter(denial=denial).exists()

    def _unfinished_case(self, denial_id):
        """A case that reached the health history step and stopped there."""
        import datetime as dt

        from fighthealthinsurance.models import FollowUpSched

        denial = _make_denial(denial_id)
        Denial.objects.filter(pk=denial.pk).update(
            health_history="Diagnosed in 2019; two prior MRIs.",
            generated_questions=[["Which prior treatments?", ""]],
            ml_citation_context=["a citation chosen from the history"],
        )
        _pending(denial, intake_outbox.INTAKE_STARTED, acked_at=timezone.now())
        FollowUpSched.objects.create(
            email=_EMAIL,
            follow_up_date=dt.date.today() + dt.timedelta(days=7),
            denial_id=denial,
        )
        return denial

    def test_closing_a_journey_keeps_the_case_its_email_and_its_check_ins(self):
        from fighthealthinsurance.models import FollowUpSched

        denial = self._unfinished_case(8154)
        self._close(denial)
        denial.refresh_from_db()
        assert denial.denial_text.startswith("Coverage for the requested MRI")
        assert denial.raw_email == _EMAIL
        assert FollowUpSched.objects.filter(denial_id=denial, email=_EMAIL).exists()
        assert IntakeJourneyEvent.objects.filter(
            denial=denial, event_type=intake_outbox.INTAKE_STARTED
        ).exists()

    def test_closing_a_journey_keeps_the_health_history_unless_asked_to_clear_it(
        self,
    ):
        denial = self._unfinished_case(8155)
        self._close(denial)
        denial.refresh_from_db()
        assert denial.health_history == "Diagnosed in 2019; two prior MRIs."

    @override_settings(INTAKE_CLOSED_CASE_CLEARS_HEALTH_HISTORY=True)
    def test_closing_a_journey_clears_the_health_history_when_asked_to(self):
        from fighthealthinsurance.denial_history_consent import (
            DERIVED_FROM_HEALTH_HISTORY,
        )

        denial = self._unfinished_case(8156)
        self._close(denial)
        denial.refresh_from_db()
        assert denial.health_history is None
        for cache in DERIVED_FROM_HEALTH_HISTORY:
            assert getattr(denial, cache) is None, cache
        assert denial.raw_email == _EMAIL
        assert denial.denial_text.startswith("Coverage for the requested MRI")

    @override_settings(INTAKE_CLOSED_CASE_CLEARS_HEALTH_HISTORY=True)
    def test_closing_a_journey_whose_form_was_completed_clears_nothing(self):
        denial = self._unfinished_case(8157)
        _pending(denial, intake_outbox.FORM_COMPLETED)
        self._close(denial)
        denial.refresh_from_db()
        assert denial.health_history == "Diagnosed in 2019; two prior MRIs."

    @override_settings(INTAKE_CLOSED_CASE_CLEARS_HEALTH_HISTORY=True)
    def test_a_completion_recorded_just_before_the_clear_runs_keeps_the_history(
        self,
    ):
        """The form is completed while the journey is closing: the completion
        is recorded after everything else the closure did, right before the
        statement that clears the health history runs."""
        from django.db import connection

        denial = self._unfinished_case(8160)
        landed = []

        def completion_lands_first(execute, sql, params, many, context):
            if (
                not landed
                and sql.lstrip().upper().startswith("UPDATE")
                and "health_history" in sql
            ):
                landed.append(_pending(denial, intake_outbox.FORM_COMPLETED))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(completion_lands_first):
            self._close(denial)
        assert landed, "the clearing statement never ran"
        denial.refresh_from_db()
        assert denial.health_history == "Diagnosed in 2019; two prior MRIs."

    def test_the_closed_case_setting_is_off_in_production_unless_turned_on(self):
        from fighthealthinsurance import settings as settings_module

        assert settings_module.Prod.INTAKE_CLOSED_CASE_CLEARS_HEALTH_HISTORY is False


@override_settings(**_INTAKE_ON)
class TestContactOptIn(TransactionTestCase):
    def test_retry_with_running_execution_signals_current_opt_in_then_acks(self):
        """intake_started rejected because a journey is already RUNNING: it
        was started with an older opt-in, so the current value is signalled
        before the delivery counts as acknowledged."""
        from temporalio.client import WorkflowExecutionStatus
        from temporalio.exceptions import WorkflowAlreadyStartedError

        denial = _make_denial(8136)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        err = WorkflowAlreadyStartedError(
            f"intake-{denial.uuid}", "IntakeJourneyWorkflow"
        )
        client = _client(
            start_side_effect=err, describe_status=WorkflowExecutionStatus.RUNNING
        )
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.deliver(row) is True
        handle = client.get_workflow_handle.return_value
        handle.signal.assert_awaited_once()
        args, kwargs = handle.signal.call_args
        assert args[0] == "contact_opt_in" and args[1] is True
        assert "rpc_timeout" in kwargs
        row.refresh_from_db()
        assert row.acked_at is not None

    def test_retry_with_closed_execution_acks_without_signalling(self):
        from temporalio.client import WorkflowExecutionStatus
        from temporalio.exceptions import WorkflowAlreadyStartedError

        denial = _make_denial(8137)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        err = WorkflowAlreadyStartedError(
            f"intake-{denial.uuid}", "IntakeJourneyWorkflow"
        )
        client = _client(
            start_side_effect=err, describe_status=WorkflowExecutionStatus.COMPLETED
        )
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.deliver(row) is True
        client.get_workflow_handle.return_value.signal.assert_not_awaited()

    def test_opt_in_change_after_ack_signals_best_effort(self):
        denial = _make_denial(8138)
        _pending(denial, intake_outbox.INTAKE_STARTED, acked_at=timezone.now())
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.signal_contact_opt_in(denial) is True
        args, _ = client.get_workflow_handle.return_value.signal.call_args
        assert args[0] == "contact_opt_in" and args[1] is True

    def test_opt_in_change_signal_failure_never_raises(self):
        denial = _make_denial(8139)
        _pending(denial, intake_outbox.INTAKE_STARTED, acked_at=timezone.now())
        client = _client()
        client.get_workflow_handle.return_value.signal = AsyncMock(
            side_effect=ConnectionError("temporal down")
        )
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.signal_contact_opt_in(denial) is False

    def test_opt_in_change_before_any_acked_start_is_a_noop(self):
        denial = _make_denial(8140)
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.signal_contact_opt_in(denial) is False
        client.get_workflow_handle.assert_not_called()

    def test_start_calls_carry_a_bounded_rpc_timeout(self):
        denial = _make_denial(8141)
        row = _pending(denial, intake_outbox.FORM_COMPLETED)
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            assert intake_outbox.deliver(row) is True
        kwargs = client.start_workflow.call_args.kwargs
        assert kwargs["rpc_timeout"].total_seconds() == 15


@override_settings(**_INTAKE_ON)
class TestRelayLimit(TransactionTestCase):
    def test_negative_limit_is_a_command_error(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError

        with pytest.raises(CommandError):
            call_command("deliver_intake_events", "--limit", "-1")

    def test_negative_limit_is_rejected_by_sweep(self):
        with pytest.raises(ValueError):
            intake_outbox.sweep(limit=-1)

    def test_zero_limit_is_an_empty_run(self):
        from io import StringIO

        from django.core.management import call_command

        denial = _make_denial(8142)
        _pending(denial, intake_outbox.INTAKE_STARTED)
        client = _client()
        out = StringIO()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            call_command("deliver_intake_events", "--limit", "0", stdout=out)
        client.start_workflow.assert_not_awaited()
        assert "attempted=0" in out.getvalue() and "backlog=1" in out.getvalue()


class TestFormCompletedBeforeFirstYield(TestFormCompletedRecordedEarly):
    """Review 9 blocker: the init frame used to precede authentication, so a
    disconnect while the generator sat at that first yield lost the
    completion. Now NOTHING is yielded before the durable intent exists."""

    @patch("fighthealthinsurance.common_view_logic.appealGenerator")
    def test_intent_exists_after_exactly_one_yield(self, mock_gen):
        from asgiref.sync import async_to_sync

        denial = _make_denial(8140)
        mock_gen.make_appeals.return_value = iter([])

        async def drive():
            agen = common_view_logic.AppealsBackendHelper.generate_appeals(
                {
                    "denial_id": denial.denial_id,
                    "email": _EMAIL,
                    "semi_sekret": denial.semi_sekret,
                }
            )
            try:
                await agen.__anext__()  # the very first frame
            finally:
                await agen.aclose()

        with patch(_CLIENT, AsyncMock(return_value=_client())):
            async_to_sync(drive)()
        assert IntakeJourneyEvent.objects.filter(
            denial=denial, event_type=intake_outbox.FORM_COMPLETED
        ).exists()


@override_settings(**_INTAKE_ON)
class TestClaimExpiry(TransactionTestCase):
    """Review 9: an expired claim must not deliver or ack, the claim is
    renewed just in time before each RPC, and a reclaim after expiry can
    never produce a duplicate ack."""

    def test_claim_ttl_outlives_the_relay_run(self):
        assert (
            intake_outbox.CLAIM_TTL_SECONDS > intake_outbox.DEFAULT_TIME_BUDGET_SECONDS
        )
        assert (
            intake_outbox.CLAIM_TTL_SECONDS >= 600
        )  # Job activeDeadlineSeconds 300 + margin

    def test_expired_claim_with_the_right_token_neither_delivers_nor_acks(self):
        from asgiref.sync import async_to_sync

        denial = _make_denial(8141)
        token = uuid.uuid4()
        row = _pending(
            denial,
            intake_outbox.INTAKE_STARTED,
            claimed_token=token,
            claimed_until=timezone.now() - datetime.timedelta(seconds=1),
        )
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            counts = async_to_sync(intake_outbox.adeliver_claimed)([(row.pk, token)])
        assert counts["lost_claim"] == 1 and counts["delivered"] == 0
        client.start_workflow.assert_not_awaited()
        row.refresh_from_db()
        assert row.acked_at is None

    def test_claim_is_renewed_before_the_rpc(self):
        from asgiref.sync import async_to_sync

        denial = _make_denial(8142)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        claims = intake_outbox.claim_batch()
        pk, _token = claims[0]
        short = timezone.now() + datetime.timedelta(seconds=30)
        IntakeJourneyEvent.objects.filter(pk=pk).update(claimed_until=short)
        seen = {}

        async def observe(denial_, event, client=None, timeout=None):
            seen["claimed_until"] = (
                await IntakeJourneyEvent.objects.filter(pk=pk)
                .values_list("claimed_until", flat=True)
                .afirst()
            )

        with (
            patch(_CLIENT, AsyncMock(return_value=_client())),
            patch.object(intake_outbox, "_acall", observe),
        ):
            counts = async_to_sync(intake_outbox.adeliver_claimed)(claims)
        assert counts["delivered"] == 1
        assert seen["claimed_until"] > short + datetime.timedelta(seconds=60)

    def test_reclaim_after_expiry_cannot_double_ack(self):
        from asgiref.sync import async_to_sync

        denial = _make_denial(8143)
        stale = uuid.uuid4()
        row = _pending(
            denial,
            intake_outbox.INTAKE_STARTED,
            claimed_token=stale,
            claimed_until=timezone.now() - datetime.timedelta(seconds=1),
        )
        fresh_claims = intake_outbox.claim_batch()  # a second relay re-claims
        assert [pk for pk, _ in fresh_claims] == [row.pk]
        client = _client()
        with patch(_CLIENT, AsyncMock(return_value=client)):
            stale_counts = async_to_sync(intake_outbox.adeliver_claimed)(
                [(row.pk, stale)]
            )
            fresh_counts = async_to_sync(intake_outbox.adeliver_claimed)(fresh_claims)
        assert stale_counts["lost_claim"] == 1 and stale_counts["delivered"] == 0
        assert fresh_counts["delivered"] == 1
        assert client.start_workflow.await_count == 1
        assert (
            IntakeJourneyEvent.objects.filter(pk=row.pk, acked_at__isnull=False).count()
            == 1
        )


@override_settings(**_INTAKE_ON)
class TestInlineDeliveryRespectsClaims(TransactionTestCase):
    def test_inline_bookkeeping_never_clears_a_relay_claim(self):
        from asgiref.sync import async_to_sync

        denial = _make_denial(8144)
        token = uuid.uuid4()
        until = timezone.now() + datetime.timedelta(minutes=5)
        row = _pending(
            denial,
            intake_outbox.INTAKE_STARTED,
            claimed_token=token,
            claimed_until=until,
        )
        async_to_sync(intake_outbox._aschedule_retry)(row, RuntimeError("boom"))
        row.refresh_from_db()
        assert row.claimed_token == token
        assert row.claimed_until == until
        assert row.attempts == 0  # tokenless bookkeeping touches only unclaimed rows

    def test_inline_delivery_uses_the_short_timeout(self):
        from asgiref.sync import async_to_sync

        assert intake_outbox.INLINE_RPC_TIMEOUT_SECONDS == 3.0
        assert intake_outbox.RPC_TIMEOUT_SECONDS == 15.0
        denial = _make_denial(8145)
        row = _pending(denial, intake_outbox.INTAKE_STARTED)
        acall = AsyncMock(return_value=None)
        with patch.object(intake_outbox, "_acall", acall):
            assert async_to_sync(intake_outbox.adeliver)(row) is True
        assert (
            acall.await_args.kwargs["timeout"]
            == intake_outbox.INLINE_RPC_TIMEOUT_SECONDS
        )


class TestRelayDeployment:
    """The relay only helps if it is actually deployed and watched: a stalled
    outbox is invisible in worker and web metrics, because the events simply
    stop moving (external review)."""

    def _repo(self):
        import pathlib

        return pathlib.Path(__file__).resolve().parents[2]

    def test_build_script_applies_the_relay_and_its_alerts(self):
        build = (self._repo() / "scripts" / "build.sh").read_text()
        assert "k8s/temporal/intake-outbox-cronjob.yaml" in build
        assert "k8s/temporal/intake-outbox-alerts.yaml" in build
        # The alerts need the operator CRD; guarded like every other rule.
        # crd_present() replaced the bare `kubectl get crd ... 2>&1` probe so
        # an API error can no longer masquerade as a missing operator.
        alerts_at = build.index("k8s/temporal/intake-outbox-alerts.yaml")
        guard = build.rindex(
            "crd_present prometheusrules.monitoring.coreos.com", 0, alerts_at
        )
        assert alerts_at - guard < 400

    @staticmethod
    def _alert_expr(manifest_text: str, alert_name: str) -> str:
        """The `expr` of one named alert, parsed out of the PrometheusRule.

        Scoped on purpose: asserting against the whole manifest lets the
        surrounding comments satisfy the check.
        """
        import yaml

        doc = yaml.safe_load(manifest_text)
        for group in doc["spec"]["groups"]:
            for rule in group.get("rules", []):
                if rule.get("alert") == alert_name:
                    return rule["expr"]
        raise AssertionError(f"no alert named {alert_name} in the manifest")

    def test_cronjob_cannot_hang_forever(self):
        cronjob = (
            self._repo() / "k8s" / "temporal" / "intake-outbox-cronjob.yaml"
        ).read_text()
        assert "activeDeadlineSeconds" in cronjob
        assert "concurrencyPolicy: Forbid" in cronjob

    def test_alerts_cover_backlog_age_size_and_relay_success(self):
        alerts = (
            self._repo() / "k8s" / "temporal" / "intake-outbox-alerts.yaml"
        ).read_text()
        # The gauges the app actually exports.
        assert "fhi_intake_outbox_oldest_pending_seconds" in alerts
        assert "fhi_intake_outbox_pending_total" in alerts
        # ...and the one signal the app cannot emit about itself: a relay
        # that stopped running produces no series at all.
        assert "kube_cronjob_status_last_successful_time" in alerts
        assert 'cronjob="fhi-intake-outbox-relay"' in alerts
        # This used to require an unresolved VERIFY-LIVE marker, because the
        # kube-state-metrics shape had never been confirmed against a real
        # Prometheus. It has been now, and the check found a hole: KSM emits
        # NO last_successful_time series at all for a CronJob that has never
        # succeeded, so the original single-armed expression evaluated to an
        # empty vector and could not fire for a relay broken from birth --
        # which is exactly what happened, silently, for six hours.
        #
        # So the reminder is discharged and these assert the fix instead.
        # Parsed and scoped to the one alert, NOT grepped against the file:
        # the prose above these rules necessarily discusses absent(), on() and
        # kube_cronjob_created, so a substring check against the whole manifest
        # is satisfied by the commentary and would keep passing with the
        # expression gutted back to its broken single-armed form (verified --
        # two of four such checks did exactly that).
        expr = self._alert_expr(alerts, "FHIIntakeOutboxRelayNotSucceeding")
        # The never-succeeded arm.
        assert "absent(kube_cronjob_status_last_successful_time" in expr
        # The guard that stops it firing for a CronJob that does not exist.
        assert "kube_cronjob_created" in expr
        # Without on() the two vectors share no label set and the arm is
        # silently empty -- the same class of bug as the original expression.
        assert "and on()" in expr
        # Pins the namespace so absent() cannot be satisfied by a same-named
        # CronJob elsewhere in the cluster.
        assert expr.count('namespace="totallylegitco"') >= 2
        # ...and the original arm is still there for the has-succeeded-then-
        # stopped case, so the fix added coverage rather than replacing it.
        assert "time() - kube_cronjob_status_last_successful_time" in expr

    def test_non_positive_time_budget_does_no_relay_work(self):
        """A zero/negative budget defers every claimed row, and each keeps
        its claim for the full TTL, so later runs skip it too -- a mis-set
        CronJob argument would stall the relay silently (review). Raising is
        not enough: the command must fail BEFORE anything claims a row, so
        assert the relay entry points were never reached."""
        from django.core.management import call_command
        from django.core.management.base import CommandError

        for bad in ("0", "-5"):
            with (
                patch.object(intake_outbox, "sweep") as sweep,
                patch.object(intake_outbox, "claim_batch") as claim,
                patch.object(intake_outbox, "adeliver_claimed") as deliver,
            ):
                with pytest.raises(CommandError):
                    call_command("deliver_intake_events", "--time-budget", bad)
                assert not sweep.called, bad
                assert not claim.called, bad
                assert not deliver.called, bad

        # Same for a negative --limit, whose check guards the same rows.
        with (
            patch.object(intake_outbox, "sweep") as sweep,
            patch.object(intake_outbox, "claim_batch") as claim,
        ):
            with pytest.raises(CommandError):
                call_command("deliver_intake_events", "--limit", "-1")
            assert not sweep.called and not claim.called

    def test_form_completed_start_uses_the_running_execution(self):
        """Both id policies are set and they cover different states: reuse
        (ALLOW_DUPLICATE) starts a fresh run after a CLOSED one, conflict
        (USE_EXISTING) delivers into a RUNNING one."""
        from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy

        from fighthealthinsurance import temporal_client

        from asgiref.sync import async_to_sync as _a2s

        client = _client()
        _a2s(temporal_client.signal_with_start_intake)(
            "h", "u", False, "form_completed", client=client
        )
        kwargs = client.start_workflow.call_args.kwargs
        assert kwargs["id_reuse_policy"] is WorkflowIDReusePolicy.ALLOW_DUPLICATE
        assert kwargs["id_conflict_policy"] is WorkflowIDConflictPolicy.USE_EXISTING
        assert kwargs["start_signal"] == "form_completed"
