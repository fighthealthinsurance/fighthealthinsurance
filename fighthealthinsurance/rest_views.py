import asyncio
import datetime
import io
import json
import random
import typing
from typing import Optional

from django.core.exceptions import SuspiciousFileOperation
from django.db import IntegrityError, models, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, StreamingHttpResponse
from django.http.response import HttpResponseBase
from django.views.decorators.csrf import csrf_exempt
from django.shortcuts import get_object_or_404
from django.core.cache import cache
from django.utils import timezone

from asgiref.sync import async_to_sync
from dateutil.relativedelta import relativedelta
from django_encrypted_filefield.crypt import Cryptographer
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from loguru import logger
from rest_framework import status, viewsets
from rest_framework.decorators import (
    action,
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from fhi_users.audit import is_professional_user
from fhi_users.auth import auth_utils
from fhi_users.models import PatientUser, ProfessionalUser, UserDomain
from fighthealthinsurance import (
    common_view_logic,
    context_utils,
    rest_serializers as serializers,
)
from fighthealthinsurance.denial_context import merge_qa
from fighthealthinsurance.helpers.fax_helpers import SendFaxHelper
from fighthealthinsurance.log_redaction import session_key_prefix_for_log
from fighthealthinsurance.ml import llm_usage
from fighthealthinsurance.ml.health_status import health_status
from fighthealthinsurance.ml.ml_models import (
    error_kind_for_log,
    MODEL_TRANSPORT_ERRORS,
    ProviderUnavailable,
    describe_model_error,
)
from fighthealthinsurance.ml.ml_router import ml_router
from fighthealthinsurance import chooser_complexity, chooser_settlement, paid_reviews
from fighthealthinsurance.chooser_practice_areas import normalize_practice_area
from fighthealthinsurance.chooser_review_signals import (
    MAX_POSITIONS,
    clean_review_signals,
)
from fighthealthinsurance.chooser_tokens import candidate_token, resolve_candidate
from fighthealthinsurance.upload_limits import stored_size_limit
from fighthealthinsurance.models import (
    Appeal,
    AppealAttachment,
    AppealOutcome,
    ChooserCandidate,
    ChooserSkip,
    ChooserTask,
    ChooserVote,
    Denial,
    DenialQA,
    InterestedProfessional,
    MailingListSubscriber,
    OngoingChat,
    PriorAuthRequest,
    ProposedPriorAuth,
    PubMedMiniArticle,
    SecondaryAppealProfessionalRelation,
)
from fighthealthinsurance.pro_signups import record_professional_submission
from fighthealthinsurance.pubmed_tools import PubMedTools
from fighthealthinsurance.utils import strip_internal_keys
from fighthealthinsurance.rest_mixins import (
    CreateMixin,
    DeleteMixin,
    DeleteOnlyMixin,
    SerializerMixin,
)
from fighthealthinsurance.type_utils import User
from fighthealthinsurance.websockets import (
    _AppealGenTraceFields,
    StreamWireTracker,
    log_zero_appeal_diagnostics,
    summarize_persisted_appeals,
)

from .common_view_logic import AppealAssemblyHelper
from .utils import is_convertible_to_int, is_valid_denial_id
from fighthealthinsurance.chat.chat_persistence import iter_visible_history

appeal_assembly_helper = AppealAssemblyHelper()
pubmed_tools = PubMedTools()
# A reader that could not be asked or reached, as opposed to one that ran and
# found nothing (see extract_patient_fields).
_UNREACHED_MODEL_ERRORS: typing.Tuple[typing.Type[BaseException], ...] = (
    ProviderUnavailable,
) + MODEL_TRANSPORT_ERRORS


class ChatViewSet(viewsets.ViewSet):
    """
    ViewSet for managing ongoing chats with the LLM assistant.

    Lists all chats for the authenticated professional user, ordered by most recently updated.
    Provides metadata about each chat including the first user message preview.
    """

    # Anonymous requests used to fall through to
    # ProfessionalUser.objects.get(user=AnonymousUser) and 500.
    permission_classes = [IsAuthenticated]

    def list(self, request):
        """List all chats for the current professional user."""
        user: User = request.user  # type: ignore

        try:
            professional_user = ProfessionalUser.objects.get(user=user, active=True)
        except ProfessionalUser.DoesNotExist:
            logger.warning(f"Professional user not found for user {user.id}")
            return Response({"error": "Professional user not found"}, status=404)

        # Bounded: chat_history rows are large JSON blobs, and this endpoint
        # used to serialize EVERY chat the professional ever had.
        try:
            limit = int(request.query_params.get("limit", 100))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 500))

        # Get chats for this professional user, most recently updated first
        chats = OngoingChat.objects.filter(
            professional_user=professional_user
        ).order_by("-updated_at")[:limit]

        # Prepare the response data
        chat_list = []
        for chat in chats:
            # Extract the first user message (if it exists)
            first_message_preview = ""
            if chat.chat_history and len(chat.chat_history) > 0:
                # Skip LLM-context-only notes: they are stored with role=user
                # but were never typed, so they made appeal-linked chats show
                # a preview of internal system text. Lazy iterator: we only
                # need the first visible user message, not a filtered copy of
                # each chat's whole history.
                for message in iter_visible_history(chat.chat_history):
                    if message.get("role") == "user":
                        content = message.get("content", "")
                        first_message_preview = content[:100] + (
                            "..." if len(content) > 100 else ""
                        )
                        break

            # Get timestamps
            created_at = chat.created_at if hasattr(chat, "created_at") else None
            updated_at = chat.updated_at if hasattr(chat, "updated_at") else None

            # Get the date from the most recent message if available
            last_message_date = None
            if chat.chat_history and len(chat.chat_history) > 0:
                for message in reversed(chat.chat_history):
                    if "timestamp" in message:
                        try:
                            last_message_date = message["timestamp"]
                            break
                        except (ValueError, TypeError):
                            pass

            chat_list.append(
                {
                    "id": str(chat.id),
                    "created_at": created_at,
                    "updated_at": updated_at or last_message_date,
                    "message_preview": first_message_preview,
                    "message_count": len(chat.chat_history) if chat.chat_history else 0,
                    "title": self._generate_chat_title(chat),
                }
            )

        return Response(chat_list)

    @action(detail=True, methods=["delete"])
    def delete(self, request, pk=None):
        """Delete a specific chat."""
        user: User = request.user  # type: ignore

        try:
            professional_user = ProfessionalUser.objects.get(user=user, active=True)
        except ProfessionalUser.DoesNotExist:
            logger.warning(f"Professional user not found for user {user.id}")
            return Response({"error": "Professional user not found"}, status=404)

        try:
            chat = OngoingChat.objects.get(id=pk, professional_user=professional_user)
            chat.delete()
            return Response(
                {"status": "success", "message": "Chat deleted successfully"}
            )
        except OngoingChat.DoesNotExist:
            return Response({"error": "Chat not found"}, status=404)

    def _generate_chat_title(self, chat):
        """Generate a title for the chat based on its content."""
        if not chat.chat_history or len(chat.chat_history) == 0:
            return "New conversation"

        # Try to find the first user message (internal LLM-context notes are
        # stored with role=user but were never typed, so they must not become
        # the chat's title).
        for message in iter_visible_history(chat.chat_history):
            if message.get("role") == "user":
                content = message.get("content", "")
                # Extract first line or first few words
                title = ""
                if "\n" in content:
                    title = content.split("\n")[0][:50]
                else:
                    words = content.split()
                    title = " ".join(words[: min(5, len(words))])

                if len(title) > 50:
                    title = title[:47] + "..."

                # Ensure the title is not empty
                if len(title) > 5:
                    return title

        return "Life, the universe and everything? 42"


class HealthHistoryViewSet(viewsets.ViewSet, CreateMixin):
    """
    ViewSet for updating patient health history on a denial.

    Accepts health context information and updates the associated denial record.
    """

    serializer_class = serializers.HealthHistoryFormSerializer

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def create(self, request: Request) -> Response:
        """Create or update health history for a denial."""
        return super().create(request)

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def perform_create(self, request: Request, serializer) -> Response:
        """Update the denial record with provided health history context."""
        logger.debug(f"Updating denial fields {sorted(serializer.validated_data)}")
        common_view_logic.DenialCreatorHelper.update_denial(
            **serializer.validated_data,
        )

        return Response(
            serializers.SuccessSerializer({"message": "Updated health history"}).data,
            status=status.HTTP_201_CREATED,
        )


class NextStepsViewSet(viewsets.ViewSet, CreateMixin):
    """
    ViewSet for determining next steps after denial information is collected.

    Analyzes the denial data and returns recommended actions, appeal options,
    and relevant regulatory information.
    """

    serializer_class = serializers.PostInferedFormSerializer

    @extend_schema(
        responses={
            200: serializers.NextStepInfoSerizableSerializer,
            201: serializers.NextStepInfoSerizableSerializer,
            400: serializers.ErrorSerializer,
        }
    )
    @llm_usage.http_entry()
    def create(self, request: Request) -> Response:
        """Analyze denial data and return recommended next steps."""
        return super().create(request)

    def perform_create(self, request: Request, serializer) -> Response:
        """Process denial info and return appeal options and regulatory guidance."""
        next_step_info = common_view_logic.FindNextStepsHelper.find_next_steps(
            **serializer.validated_data
        )

        return Response(
            serializers.NextStepInfoSerizableSerializer(
                next_step_info.convert_to_serializable(),
            ).data,
            status=status.HTTP_201_CREATED,
        )


class DenialViewSet(viewsets.ViewSet, CreateMixin):
    """
    ViewSet for creating and managing insurance denial records.

    Supports creating new denials, retrieving existing ones, and managing
    associated PubMed articles for evidence. Handles professional-created
    denials with patient associations and mailing list subscriptions.
    """

    serializer_class = serializers.DenialFormSerializer

    def get_serializer_class(self):
        if self.action == "create":
            return serializers.DenialFormSerializer
        elif self.action == "get_candidate_articles":
            return serializers.GetCandidateArticlesSerializer
        elif self.action == "select_articles":
            return serializers.SelectContextArticlesSerializer
        else:
            return None

    @extend_schema(responses=serializers.DenialResponseInfoSerializer)
    def create(self, request: Request) -> Response:
        """Create a new denial record or update an existing one."""
        return super().create(request)

    @extend_schema(responses=serializers.DenialResponseInfoSerializer)
    def retrieve(self, request: Request, pk: int) -> Response:
        """Retrieve detailed information about a specific denial."""
        current_user: User = request.user  # type: ignore
        denial = get_object_or_404(
            Denial.filter_to_allowed_denials(current_user), pk=pk
        )
        denial_response_info = (
            common_view_logic.DenialCreatorHelper.format_denial_response_info(denial)
        )
        response_serializer = serializers.DenialResponseInfoSerializer(
            instance=denial_response_info
        )
        return Response(response_serializer.data)

    @extend_schema(responses=serializers.DenialResponseInfoSerializer)
    def perform_create(self, request: Request, serializer) -> Response:
        """Process denial creation with professional associations and subscriptions."""
        current_user: User = request.user  # type: ignore
        creating_professional = ProfessionalUser.objects.get(user=current_user)
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer_data = serializer.validated_data
        logger.debug(
            f"perform_create payload: keys={sorted(serializer_data.keys())} "
            f"has_denial_id={bool(serializer_data.get('denial_id'))}"
        )
        session_key = request.session.session_key
        if (
            "primary_professional" in serializer_data
            and serializer_data["primary_professional"] is not None
            and is_convertible_to_int(serializer_data["primary_professional"])
        ):
            primary_professional = ProfessionalUser.objects.get(
                id=serializer_data.pop("primary_professional")
            )
            serializer_data["primary_professional"] = primary_professional
        denial: Optional[Denial] = None
        if "denial_id" in serializer_data:
            denial_id = serializer_data.pop("denial_id")
            if denial_id and is_valid_denial_id(denial_id):
                denial_id = int(denial_id)
                denial = Denial.filter_to_allowed_denials(current_user).get(
                    denial_id=denial_id
                )
            elif denial_id and denial_id != "":
                logger.warning(
                    "Invalid denial_id format during denial create/update. "
                    f"user_id={current_user.id} "
                    f"session_key={session_key_prefix_for_log(session_key)} "
                    f"remote_ip={request.META.get('REMOTE_ADDR', 'unknown')} "
                    f"denial_id={denial_id}"
                )
        if denial is not None and "store_raw_email" not in request.data:
            # Consent left out of an update leaves the kept email as it is.
            serializer_data["store_raw_email"] = None
        if "patient_id" in serializer_data and is_convertible_to_int(
            serializer_data["patient_id"]
        ):
            patient_id = serializer_data.pop("patient_id")
            if patient_id:
                serializer_data["patient_user"] = PatientUser.objects.get(id=patient_id)
            if (
                "email" not in serializer_data
                or serializer_data["email"] is None
                or len(serializer_data["email"]) == 0
            ):
                serializer_data["email"] = serializer_data["patient_user"].user.email
        # Handle subscription separately - pop from serializer data before passing
        subscribe = serializer_data.pop("subscribe", False)

        # Extract tracking info for analytics (privacy-aware)
        from fhi_users.audit import extract_tracking_info

        tracking_info = extract_tracking_info(
            request=request, is_professional=(creating_professional is not None)
        )
        if (
            str(serializer_data.get("email", "")).strip().lower()
            == "testing@example.com"
        ):
            from fhi_users.audit import get_client_ip

            tracking_info.ip_address = get_client_ip(request)

        denial_response_info = (
            common_view_logic.DenialCreatorHelper.create_or_update_denial(
                denial=denial,
                creating_professional=creating_professional,
                tracking_info=tracking_info,
                **serializer_data,
            )
        )
        # Handle mailing list subscription if requested
        if subscribe and "email" in serializer_data:
            try:
                email = serializer_data["email"]
                if not MailingListSubscriber.objects.filter(email=email).exists():
                    MailingListSubscriber.objects.create(
                        email=email,
                        comments="Subscribed via denial form",
                    )
            except Exception as e:
                logger.warning(f"Failed to subscribe email to mailing list: {e}")
        denial = Denial.objects.get(uuid=denial_response_info.uuid)
        # Creating a pending appeal if one doesn't exist
        try:
            Appeal.objects.get(for_denial=denial)
        except Appeal.DoesNotExist:
            appeal = Appeal.objects.create(
                for_denial=denial,
                patient_user=denial.patient_user,
                primary_professional=denial.primary_professional,
                creating_professional=denial.creating_professional,
                pending=True,
            )
            denial_response_info.appeal_id = appeal.id
        if not is_valid_denial_id(denial_response_info.denial_id):
            logger.error(
                "Invalid denial_id in denial create response. "
                f"user_id={current_user.id} "
                f"session_key={session_key_prefix_for_log(session_key)} "
                f"denial_uuid={denial_response_info.uuid} "
                f"denial_id={denial_response_info.denial_id}"
            )
            raise ValidationError("Invalid denial_id generated while creating denial")
        return Response(
            serializers.DenialResponseInfoSerializer(
                instance=denial_response_info
            ).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(responses=serializers.PubMedMiniArticleSerializer(many=True))
    @action(detail=False, methods=["post"])
    def get_candidate_articles(self, request: Request) -> Response:
        """Get candidate PubMed articles for a denial based on diagnosis and procedure."""
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)

        current_user: User = request.user  # type: ignore
        denial = get_object_or_404(
            Denial.filter_to_allowed_denials(current_user),
            denial_id=serializer.validated_data["denial_id"],
        )

        articles = async_to_sync(pubmed_tools.find_pubmed_articles_for_denial)(denial)

        return Response(
            serializers.PubMedMiniArticleSerializer(articles, many=True).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(responses=serializers.StatusResponseSerializer)
    @action(detail=False, methods=["post"])
    def select_articles(self, request: Request) -> Response:
        """Select PubMed articles to include in the denial context."""
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)

        current_user: User = request.user  # type: ignore
        denial = get_object_or_404(
            Denial.filter_to_allowed_denials(current_user),
            denial_id=serializer.validated_data["denial_id"],
        )

        pmids = serializer.validated_data["pmids"]
        denial.pubmed_ids_json = pmids
        denial.save()
        return Response(
            serializers.SuccessSerializer(
                {"message": f"Selected {len(pmids)} articles for this context"}
            ).data,
            status=status.HTTP_200_OK,
        )


class QAResponseViewSet(viewsets.ViewSet, CreateMixin):
    """
    ViewSet for storing question-and-answer responses related to a denial.

    Saves user-provided answers to appeal-related questions, which are used
    to provide context for appeal generation.
    """

    serializer_class = serializers.QAResponsesSerializer

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def create(self, request: Request) -> Response:
        """Store Q&A responses for a denial."""
        return super().create(request)

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def perform_create(self, request: Request, serializer) -> Response:
        """Bulk save Q&A responses and update denial context."""
        user: User = request.user  # type: ignore
        denial = Denial.filter_to_allowed_denials(user).get(
            denial_id=serializer.validated_data["denial_id"]
        )
        # Fetch all existing DenialQA objects for this denial in a single query (N+1 fix)
        existing_qa = {
            dqa.question: dqa for dqa in DenialQA.objects.filter(denial=denial)
        }
        to_update = []
        to_create = []
        for key, value in serializer.validated_data["qa"].items():
            if not key or not value or len(value) == 0:
                continue
            if key in existing_qa:
                dqa = existing_qa[key]
                dqa.text_answer = value
                to_update.append(dqa)
            else:
                to_create.append(
                    DenialQA(denial=denial, question=key, text_answer=value)
                )
        # Bulk update and create to minimize database round-trips
        if to_update:
            DenialQA.objects.bulk_update(to_update, ["text_answer"])
        if to_create:
            DenialQA.objects.bulk_create(to_create)
        # Merge the DenialQA rows into qa_context instead of rebuilding it
        # from scratch — rebuilding clobbers keys like "medical_context" or
        # form-derived dates that other writers stored.
        merged_updates = {dqa.question: dqa.text_answer for dqa in existing_qa.values()}
        merged_updates.update({dqa.question: dqa.text_answer for dqa in to_create})
        merge_qa(denial, merged_updates, source="rest_qa_response")
        denial.save(update_fields=["qa_context"])
        return Response(status=status.HTTP_204_NO_CONTENT)


class FollowUpViewSet(viewsets.ViewSet, CreateMixin):
    """
    ViewSet for recording follow-up outcomes on appeals.

    Stores user-reported results of their appeal (success, denial, etc.)
    to track appeal effectiveness and outcomes.
    """

    serializer_class = serializers.FollowUpFormSerializer

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def create(self, request: Request) -> Response:
        """Record follow-up outcome for an appeal."""
        return super().create(request)

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def perform_create(self, request: Request, serializer) -> Response:
        """Store the user-reported appeal result for tracking."""
        common_view_logic.FollowUpHelper.store_follow_up_result(
            **serializer.validated_data
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class ReportClientError(APIView):
    """Endpoint for clients to report appeal-related errors server-side for Sentry visibility."""

    permission_classes = [AllowAny]
    authentication_classes = []  # No auth needed; also avoids CSRF rejection

    def post(self, request: Request) -> Response:
        def _sanitize(val: str, max_len: int) -> str:
            return val[:max_len].replace("\r", " ").replace("\n", " ")

        # Sanitize inputs: truncate and strip CR/LF to prevent log injection
        denial_id = _sanitize(str(request.data.get("denial_id", "unknown")), 200)
        denial_id_raw = _sanitize(str(request.data.get("denial_id_raw", "")), 200)
        error_message = _sanitize(str(request.data.get("error", "unknown error")), 800)
        browser_info = _sanitize(str(request.data.get("browser_info", "")), 500)
        # Delivery diagnostics are client-collected counters (status frames,
        # ws close code/reason, server-reported totals, etc). They share the
        # same sanitization rules but get their own field so a long mobile
        # user-agent string in browser_info doesn't crowd them out. The cap is
        # well above the ~900 chars the client currently emits: truncation
        # silently drops the trailing fields (wait times, gen_id), which are
        # the ones triage joins on, so keep real headroom for new counters.
        diagnostics = _sanitize(str(request.data.get("diagnostics", "")), 2400)
        session_key = request.session.session_key
        denial_id_valid = is_valid_denial_id(denial_id)
        # Annotate with the (estimated) token sizes of the denial text and the
        # context that feeds appeal generation. A client-reported "0 appeals"
        # is frequently a context-window overflow, and seeing the per-field
        # token breakdown server-side makes that diagnosable without a repro.
        #
        # This enrichment reads PHI-bearing denial fields, so it is gated on the
        # same (denial_id, email, semi_sekret) ownership triple that guards the
        # appeal stream -- otherwise any sequential denial_id would load an
        # arbitrary patient's denial (unauthenticated IDOR). Auth failure still
        # records the error report: this endpoint is a fire-and-forget
        # diagnostic sink that must work even in degraded client states, so we
        # log without the token breakdown rather than reject. Never let the
        # enrichment break the report.
        context_tokens = "unauthorized"
        # The question every one of these reports raises -- "did the server
        # actually generate anything, or is this really just a dead
        # connection?" -- is answered by the persisted row counts, not by the
        # client's transport diagnostics. Logging them here means a report
        # claiming 0 appeals is self-contained: rows present => this was a
        # delivery failure and the user's work is recoverable on a retry; no
        # rows => generation genuinely produced nothing.
        persisted_appeals = "unauthorized"
        # Wrap BOTH the ownership lookup and the summarize calls: this
        # endpoint's whole contract is "always 204, never let the diagnostic
        # enrichment break the report", and get_denial_for_action does a DB
        # query that can raise. Keeping it outside the try would let a
        # DB/runtime error there escape and 500 the error reporter.
        try:
            denial = common_view_logic.get_denial_for_action(
                denial_id=request.data.get("denial_id"),
                email=str(request.data.get("email") or ""),
                semi_sekret=str(request.data.get("semi_sekret") or ""),
            )
            if denial is not None:
                context_tokens = context_utils.summarize_denial_context_tokens(denial)
                persisted_appeals = summarize_persisted_appeals(denial)
        except Exception as e:
            context_tokens = "unavailable"
            persisted_appeals = "unavailable"
            logger.opt(exception=True).debug(
                f"Failed to compute context token sizes for denial " f"{denial_id}: {e}"
            )
        # APPEAL_GEN_DIAG prefix so this client-side report and the server-side
        # log_zero_appeal_diagnostics lines share one greppable identity (this
        # module's loguru logger is named "views", which otherwise hides appeal
        # failures under REST views). The client's diagnostics string carries
        # gen_id=... so the two sides join on the same generation trace.
        logger.error(
            f"APPEAL_GEN_DIAG Client-reported appeal error for denial {denial_id}: "
            f"{error_message} | browser: {browser_info} | "
            f"diagnostics: {diagnostics} | "
            f"server_side: {persisted_appeals} | "
            f"context_tokens: {context_tokens} | "
            f"session_key={session_key_prefix_for_log(session_key)} | "
            f"remote_ip={request.META.get('REMOTE_ADDR', 'unknown')} | "
            f"denial_id_valid={denial_id_valid} | denial_id_raw={denial_id_raw}"
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class EnableExternalModels(APIView):
    """Opt a denial into external models so a re-run of appeal generation
    can call out to higher-capability cloud LLMs.

    Patients see a button on the appeals page offering this when the
    initial generation produced few or no appeals from internal models;
    this endpoint flips `Denial.use_external` so the next generation
    request includes the external backends. Auth mirrors the appeal
    stream: the (denial_id, email, semi_sekret) triple is the only
    credential.
    """

    permission_classes = [AllowAny]
    authentication_classes = []  # Magic-key auth via the triple

    @extend_schema(
        description=(
            "Opt a denial into external models. Authenticated by the "
            "(denial_id, email, semi_sekret) triple in the JSON body. "
            "Idempotent — succeeds with 200 if `use_external` is "
            "already True. Returns 404 for any auth failure (uniform "
            "to avoid leaking which field was wrong)."
        ),
        request=OpenApiTypes.OBJECT,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiTypes.OBJECT,
            404: OpenApiTypes.OBJECT,
        },
    )
    def post(self, request: Request) -> Response:
        data = request.data
        # Reject non-mapping bodies (e.g. JSON arrays/strings) up front;
        # without this, request.data.get(...) raises and we'd serve 500
        # on malformed input. Matches streaming_appeals_rest_fallback.
        if not isinstance(data, dict):
            return Response(
                {"error": "Expected a JSON object"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        denial = common_view_logic.get_denial_for_action(
            denial_id=data.get("denial_id"),
            email=data.get("email") or "",
            semi_sekret=data.get("semi_sekret") or "",
        )
        if denial is None:
            return Response({"error": "Not found"}, status=status.HTTP_404_NOT_FOUND)
        if not denial.use_external:
            denial.use_external = True
            denial.save(update_fields=["use_external"])
            logger.info(
                f"Enabled external models for denial {denial.denial_id} on user request"
            )
        return Response({"use_external": True}, status=status.HTTP_200_OK)


@extend_schema(
    description=(
        "REST/HTTP fallback for the WebSocket appeal stream used by "
        "clients that can't hold a WebSocket open long enough (iOS "
        "Safari ITP, corporate proxies blocking WS upgrades, captive "
        "portals). Auth model mirrors the WebSocket: the "
        "(denial_id, email, semi_sekret) triple inside the body is "
        "the only credential. Response body is NDJSON: one JSON "
        "object per line — either a status frame "
        '`{type: "status", phase, message}`, an appeal payload '
        "`{id, content}`, or an error frame "
        '`{type: "error", message}`.'
    ),
    request=OpenApiTypes.OBJECT,
    responses={
        200: OpenApiTypes.STR,
        400: OpenApiTypes.OBJECT,
    },
)
@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
@csrf_exempt
def streaming_appeals_rest_fallback(request: Request):
    """REST/HTTP fallback for the WebSocket appeal stream.

    The view is sync but returns a `StreamingHttpResponse` whose
    `streaming_content` is an async generator. Django 4.2+ on ASGI
    drives the async iterator directly, preserving true streaming
    semantics — the client sees each frame as the underlying
    `AppealsBackendHelper.generate_appeals` async generator yields it.
    """
    try:
        data = request.data
    except Exception as e:
        logger.warning(f"Invalid request body in REST appeals fallback: {e}")
        return Response(
            {"error": "Invalid JSON format"},
            status=status.HTTP_400_BAD_REQUEST,
        )
    if not isinstance(data, dict):
        logger.warning(
            f"REST appeals fallback got non-object JSON: {type(data).__name__}"
        )
        return Response(
            {"error": "Expected a JSON object"},
            status=status.HTTP_400_BAD_REQUEST,
        )

    denial_id = data.get("denial_id")
    # Magic-key auth gate: verify (denial_id, email, semi_sekret)
    # triple resolves to a real Denial BEFORE starting the stream.
    # Without this, malformed/wrong credentials would burn ML
    # generation cycles and return 200 + an in-band error frame,
    # which is harder for clients to handle deterministically.
    # Uniform 404 for any auth failure so we don't leak which field
    # was wrong.
    denial = common_view_logic.get_denial_for_action(
        denial_id=denial_id,
        email=data.get("email") or "",
        semi_sekret=data.get("semi_sekret") or "",
    )
    if denial is None:
        logger.warning(f"REST appeals fallback auth failure for denial {denial_id!r}")
        return Response(
            {"error": "Not found"},
            status=status.HTTP_404_NOT_FOUND,
        )

    # Read now: the stream below runs after this view has returned.
    usage_origin = llm_usage.origin_from_request(request)

    async def stream():
        appeal_count = 0
        status_count = 0
        last_status_phase: Optional[str] = None
        gen_fields = _AppealGenTraceFields()
        # Server-side mirror of the client's rest_idle_ms. When a REST
        # fallback dies mid-stream the client can only report "the connection
        # dropped"; pairing that with how long WE had gone without producing a
        # frame is what distinguishes "an intermediary reaped an idle stream"
        # (long, suspiciously round idle gap) from "the user's network went
        # away" (we were still writing when it died).
        #
        # StreamWireTracker also keeps the LARGEST gap we ever left, not just
        # the final one: a client that reports 60s of silence and dies is only
        # diagnosable against what the server thinks it wrote in that window.
        wire = StreamWireTracker()

        def _timing() -> str:
            return wire.summary()

        # Named so the finally below can aclose() it deterministically: a
        # client hangup used to leave the generator (and its threadpool
        # make_appeals task + keepalive loops) to non-deterministic asyncgen
        # GC finalization -- on the transport chosen by users whose WebSocket
        # already failed.
        # Request payloads never reach the generator with internal-only
        # (underscore-prefixed) keys; those belong to internal dispatchers.
        aitr = llm_usage.iterate_from(
            usage_origin,
            common_view_logic.AppealsBackendHelper.generate_appeals(
                strip_internal_keys(data)
            ),
        )
        try:
            # Flush a leading newline before awaiting generate_appeals
            # so anti-buffering headers and intermediary heuristics
            # engage immediately. Otherwise a slow first ML call can
            # make the fallback look hung even when it's working.
            wire.note_yield("\n", last_status_phase)
            yield "\n"
            async for record in aitr:
                # Stamp BEFORE each yield, never after. A client hangup injects
                # GeneratorExit at whichever `yield` we're suspended on, so a
                # trailing assignment never runs for the frame just sent -- and
                # the disconnect warning would then report the whole preceding
                # generation gap as idle time, right when we were actively
                # writing. That's the exact confusion this metric exists to
                # remove.
                wire.note_yield(record, last_status_phase)
                # Mirror the WebSocket framing: each record is already
                # newline-terminated JSON, but we add an extra "\n"
                # framing newline so intermediaries that buffer per-line
                # still flush early, matching the WS keepalive cadence.
                yield record
                wire.note_yield("\n", last_status_phase)
                yield "\n"
                stripped = record.strip()
                if stripped:
                    try:
                        parsed = json.loads(stripped)
                        if isinstance(parsed, dict):
                            if "content" in parsed:
                                appeal_count += 1
                            elif parsed.get("type") == "status":
                                status_count += 1
                                last_status_phase = parsed.get("phase")
                                gen_fields.update_from_frame(parsed)
                    except (json.JSONDecodeError, TypeError):
                        pass
            if appeal_count == 0:
                await log_zero_appeal_diagnostics(
                    denial_id=denial_id,
                    status_count=status_count,
                    last_status_phase=last_status_phase,
                    transport="rest",
                    wire=wire.summary(),
                    **gen_fields.as_kwargs(),
                )
        except (GeneratorExit, asyncio.CancelledError):
            # The stream went away mid-flight (the async generator is being
            # closed / the request task cancelled). This is a DELIVERY end, NOT
            # a model failure -- but "the client hung up" and "an intermediary
            # reaped a stream we had stopped feeding" arrive here identically,
            # and the browser cannot tell them apart either (Chrome reports
            # both as a bare "network error"). The wire summary is what
            # separates them: a max_gap far above the 15s heartbeat cadence
            # means WE went quiet first and the disconnect is our own fault.
            #
            # Log a concise line WITHOUT the DB lookup -- awaiting an ORM query
            # while the generator is being torn down is unsafe -- and re-raise
            # so close/cancel semantics are preserved. gen_id is included even
            # though it costs nothing: it is the only join key between this
            # line, the generation trace, and the client's ReportClientError,
            # and omitting it left this log unjoinable to either.
            if appeal_count == 0:
                logger.warning(
                    f"APPEAL_GEN_DIAG [rest] stream ended mid-flight (client "
                    f"hangup or intermediary reap) for "
                    f"denial {denial_id}: generation "
                    f"{'not reached' if last_status_phase in (None, 'init', 'research') else 'in progress'} "
                    f"(last_phase={last_status_phase}, status_frames={status_count}, "
                    f"gen_id={gen_fields.generation_id}, {_timing()})"
                )
            raise
        except Exception as e:
            logger.opt(exception=True).error(
                f"Error streaming REST fallback appeals for denial "
                f"{denial_id} after {appeal_count} appeals / "
                f"{status_count} status frames (last phase="
                f"{last_status_phase}, {_timing()}): {error_kind_for_log(e)}"
            )
            if appeal_count == 0:
                await log_zero_appeal_diagnostics(
                    denial_id=denial_id,
                    status_count=status_count,
                    last_status_phase=last_status_phase,
                    transport="rest",
                    stream_error=str(e),
                    # Provably NOT a socket write: a REST client hanging up
                    # closes this async generator, which surfaces as the
                    # GeneratorExit/CancelledError handled above, so anything
                    # landing here came out of generate_appeals. Saying so keeps
                    # the client-disconnect string match from downgrading a real
                    # server failure that merely mentions a reset connection
                    # (e.g. Postgres "could not receive data from server:
                    # Connection reset by peer") from ERROR to WARNING.
                    error_from_send=False,
                    wire=wire.summary(),
                    **gen_fields.as_kwargs(),
                )
            # Inform the client rather than terminating silently
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "message": "Server error while generating appeals.",
                    }
                )
                + "\n"
            )
        finally:
            try:
                # getattr: typed as AsyncIterator, which doesn't declare
                # aclose; the concrete async generator always has it.
                aclose = getattr(aitr, "aclose", None)
                if aclose is not None:
                    await aclose()
            except Exception:
                logger.debug("REST appeals fallback: error closing generator")

    response = StreamingHttpResponse(
        streaming_content=stream(),
        content_type="application/x-ndjson",
    )
    # Disable nginx/proxy response buffering so each chunk reaches the
    # client as it's produced. Without this, intermediaries hold back
    # the body until generation completes, defeating the fallback.
    response["Cache-Control"] = "no-cache, no-store"
    response["X-Accel-Buffering"] = "no"
    return response


class Ping(APIView):
    """Simple health check endpoint that returns 204 No Content."""

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def get(self, request: Request) -> Response:
        return Response(status=status.HTTP_204_NO_CONTENT)


class LiveModelsStatus(APIView):
    """Return cached count of alive models/backends with last check timestamp.

    Shape:
    { "alive_models": int, "last_checked": epoch_seconds, "details": [{"name": str, "ok": bool, "error": Optional[str]}] }
    """

    @extend_schema(responses=serializers.LiveModelsStatusSerializer)
    def get(self, request: Request) -> Response:
        try:
            snapshot = health_status.get_snapshot()
            # Always succeed; return 200 with the current snapshot (even if 0)
            response = Response(snapshot, status=status.HTTP_200_OK)
            # Add cache control headers - cache for 5 minutes
            response["Cache-Control"] = "public, max-age=300"
            return response
        except Exception as e:
            logger.warning(f"LiveModelsStatus failed: {e}")
            # Graceful degradation: return zeros
            return Response(
                {
                    "alive_models": 0,
                    "last_checked": None,
                    "details": [],
                    "message": "status temporarily unavailable",
                },
                status=status.HTTP_200_OK,
            )


class ActorHealthStatus(APIView):
    """Return health status of Ray polling actors.

    Shape:
    { "alive_actors": int, "total_actors": int, "details": [{"name": str, "alive": bool, "error": Optional[str]}] }
    """

    @extend_schema(responses=serializers.ActorHealthStatusSerializer)
    def get(self, request: Request) -> Response:
        try:
            from fighthealthinsurance.actor_health_status import check_actor_health

            result = check_actor_health()
            # Always succeed; return 200 with the current status
            response = Response(result, status=status.HTTP_200_OK)
            # Don't cache this as aggressively - 1 minute max
            response["Cache-Control"] = "public, max-age=60"
            return response
        except Exception as e:
            logger.warning(f"ActorHealthStatus failed: {e}")
            # Graceful degradation: return error state
            return Response(
                {
                    "alive_actors": 0,
                    "total_actors": 3,
                    "details": [],
                    "message": str(e),
                },
                status=status.HTTP_200_OK,
            )


class AppealViewSet(viewsets.ViewSet, SerializerMixin):
    """
    ViewSet for managing appeals and related operations.

    Provides endpoints for listing, retrieving, assembling, and sending appeals.
    Supports fax transmission, patient notifications, provider invitations,
    PubMed article selection, search, and appeal statistics (both relative and absolute).
    """

    # Every action works on the signed-in user's own appeals.
    permission_classes = [IsAuthenticated]

    appeal_assembly_helper = AppealAssemblyHelper()

    def get_serializer_class(self):
        if self.action == "list":
            return serializers.AppealListRequestSerializer
        elif self.action == "send_fax":
            return serializers.SendFax
        elif self.action == "assemble_appeal":
            return serializers.AssembleAppealRequestSerializer
        elif self.action == "notify_patient":
            return serializers.NotifyPatientRequestSerializer
        elif self.action == "invite_provider":
            return serializers.InviteProviderSerializer
        elif self.action == "select_articles":
            return serializers.SelectAppealArticlesSerializer
        elif self.action == "record_outcome":
            return serializers.RecordAppealOutcomeSerializer
        else:
            return None

    @extend_schema(responses=serializers.StatusResponseSerializer)
    @action(detail=False, methods=["post"])
    def select_articles(self, request: Request) -> Response:
        """Select PubMed articles to include in the fax."""
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)

        current_user: User = request.user  # type: ignore
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user),
            id=serializer.validated_data["appeal_id"],
        )

        pmids = serializer.validated_data["pmids"]
        appeal.pubmed_ids_json = pmids
        # Only this field, so a document replaced meanwhile stays.
        appeal.save(update_fields=["pubmed_ids_json", "mod_date"])
        return Response(
            serializers.SuccessSerializer(
                {"message": f"Selected {len(pmids)} articles for this appeal"}
            ).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        request=serializers.RecordAppealOutcomeSerializer,
        responses={
            200: serializers.SuccessSerializer,
            400: serializers.ErrorSerializer,
            403: serializers.ErrorSerializer,
            404: serializers.ErrorSerializer,
        },
    )
    @action(detail=False, methods=["post"])
    def record_outcome(self, request: Request) -> Response:
        """Record the insurer's answer to an appeal: won, won in part, or lost.

        Sets the appeal's outcome, success and response date (what the
        statistics endpoints read), and offers the outcome to the appeal's
        denial, which keeps the most definite one reported
        (Denial.record_outcome). Recording again corrects the outcome.

        Only an active professional may record one, and only on an appeal
        they work on: a patient can see their appeal but does not write the
        professional's record of it (they report outcomes through the
        follow-up form), even if they are a professional elsewhere.
        """
        current_user: User = request.user  # type: ignore
        if not is_professional_user(current_user):
            return Response(
                serializers.ErrorSerializer(
                    {"error": "Only a professional can record an appeal's outcome."}
                ).data,
                status=status.HTTP_403_FORBIDDEN,
            )
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)
        allowed = get_object_or_404(
            Appeal.filter_to_professionals_appeals(current_user),
            id=serializer.validated_data["appeal_id"],
        )
        outcome = serializer.validated_data["outcome"]
        # The appeal and its denial are written together under the appeal's
        # lock, so two corrections landing at once cannot leave the appeal
        # with one's outcome and the denial with the other's. Locked by pk:
        # the access query ORs several filters, which FOR UPDATE refuses.
        # Lock order is appeal, then denial (Denial.record_outcome); the
        # follow-up path locks only the denial, so the two cannot deadlock.
        with transaction.atomic():
            appeal = Appeal.objects.select_for_update().get(pk=allowed.pk)
            appeal.outcome = outcome
            appeal.success = AppealOutcome.success_for(outcome)
            appeal.response_date = (
                serializer.validated_data.get("response_date")
                or appeal.response_date
                or timezone.localdate()
            )
            appeal.save(
                update_fields=["outcome", "success", "response_date", "mod_date"]
            )
            if appeal.for_denial is not None:
                appeal.for_denial.record_outcome(outcome)
        return Response(
            serializers.SuccessSerializer(
                {
                    "message": f"Recorded the appeal as {AppealOutcome(outcome).label.lower()}"
                }
            ).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(responses=serializers.AppealSummarySerializer)
    def list(self, request: Request) -> Response:
        """List all appeals accessible to the current user with optimized queries."""
        current_user: User = request.user  # type: ignore
        appeals = Appeal.filter_to_allowed_appeals(current_user)
        # Optimize queries to avoid N+1: prefetch related objects used in serializer
        appeals = appeals.select_related(
            "for_denial",
            "primary_professional",
            "creating_professional",
            "patient_user",
            "chat",
        ).prefetch_related(
            "for_denial__denial_type",
        )
        # Parse the filters
        input_serializer = self.deserialize(data=request.data)
        # TODO: Handle the filters
        output_serializer = serializers.AppealSummarySerializer(appeals, many=True)
        return Response(output_serializer.data)

    @extend_schema(responses=serializers.AppealDetailSerializer)
    def retrieve(self, request: Request, pk: int) -> Response:
        """Retrieve detailed information for a specific appeal."""
        current_user: User = request.user  # type: ignore
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user), pk=pk
        )
        serializer = serializers.AppealDetailSerializer(appeal)
        return Response(serializer.data)

    @extend_schema(
        responses={200: serializers.SuccessSerializer, 404: serializers.ErrorSerializer}
    )
    @action(detail=False, methods=["post"])
    def notify_patient(self, request: Request) -> Response:
        serializer = self.deserialize(request.data)
        if not serializer.is_valid():
            return Response(
                serializers.ErrorSerializer({"error": serializer.errors}).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        pk = serializer.validated_data["id"]
        include_professional = False
        if "include_professional" in serializer.validated_data:
            include_professional = serializer.validated_data["include_professional"]
        current_user: User = request.user  # type: ignore
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user), pk=pk
        )
        denial = appeal.for_denial
        if denial:
            denial.professional_to_finish = serializer.validated_data[
                "professional_to_finish"
            ]
        # Notifying the patient makes it visible.
        if not appeal.patient_visible:
            appeal.patient_visible = True
            appeal.save(update_fields=["patient_visible", "mod_date"])
        patient_user: Optional[PatientUser] = appeal.patient_user
        if patient_user is None:
            return Response(
                serializers.ErrorSerializer({"error": "Patient not found"}).data,
                status=status.HTTP_404_NOT_FOUND,
            )
        professional_name = None
        if include_professional:
            professional_name = ProfessionalUser.objects.get(
                user=current_user
            ).get_display_name()
        user: User = patient_user.user
        if not user.is_active:
            # Send an invitation to sign up for an account (mention it's free)
            common_view_logic.PatientNotificationHelper.send_signup_invitation(
                email=user.email,
                professional_name=professional_name,
                practice_number=UserDomain.objects.get(
                    id=auth_utils.get_domain_id_from_request(request)
                ).visible_phone_number,
            )
        else:
            # Notify the patient that there's a free draft appeal to fill in
            common_view_logic.PatientNotificationHelper.notify_of_draft_appeal(
                email=user.email,
                professional_name=professional_name,
                practice_number=UserDomain.objects.get(
                    id=auth_utils.get_domain_id_from_request(request)
                ).visible_phone_number,
            )
        return Response(
            serializers.SuccessSerializer({"message": "Notification sent"}).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        responses=serializers.AppealFullSerializer,
        parameters=[OpenApiParameter(name="pk", type=OpenApiTypes.INT)],
    )
    @action(detail=False, methods=["get"])
    def get_full_details(self, request: Request) -> Response:
        pk = request.query_params.get("pk")
        current_user: User = request.user  # type: ignore
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user), pk=pk
        )
        return Response(serializers.AppealFullSerializer(appeal).data)

    @extend_schema(responses=serializers.StatusResponseSerializer)
    @action(detail=False, methods=["post"])
    def send_fax(self, request: Request) -> Response:
        current_user: User = request.user  # type: ignore
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)
        appeal_id = serializer.validated_data["appeal_id"]
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user), pk=appeal_id
        )
        if serializer["fax_number"] is not None:
            # Not a column: nothing to save, and a full save here could write
            # back a document replaced since this row was read.
            appeal.fax_number = serializer["fax_number"]
        patient_user = None
        try:
            patient_user = PatientUser.objects.get(user=current_user)
        except PatientUser.DoesNotExist:
            pass
        if (
            appeal.patient_user == patient_user
            and appeal.for_denial.professional_to_finish
        ):
            appeal.pending_patient = False
            appeal.pending_professional = True
            appeal.pending = True
            # Only these fields, so a document replaced meanwhile stays.
            appeal.save(
                update_fields=[
                    "pending_patient",
                    "pending_professional",
                    "pending",
                    "mod_date",
                ]
            )
            return Response(
                data=serializers.StatusResponseSerializer(
                    {
                        "message": "Pending professional",
                        "status": "pending_professional",
                    }
                ).data,
                status=status.HTTP_200_OK,
            )
        else:
            appeal.pending_patient = False
            appeal.pending_professional = False
            appeal.pending = False
            appeal.save(
                update_fields=[
                    "pending_patient",
                    "pending_professional",
                    "pending",
                    "mod_date",
                ]
            )
            staged = SendFaxHelper.stage_appeal_as_fax(
                appeal, email=current_user.email, professional=True
            )
            SendFaxHelper.remote_send_fax(
                uuid=staged.uuid, hashed_email=staged.hashed_email
            )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(responses=serializers.AssembleAppealResponseSerializer)
    @action(detail=False, methods=["post"])
    def assemble_appeal(self, request) -> Response:
        current_user: User = request.user  # type: ignore
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Make sure the user has permission to this denial
        denial_uuid: Optional[str] = None
        denial_opt: Optional[Denial] = None
        if "denial_uuid" in serializer.validated_data:
            denial_uuid = serializer.validated_data["denial_uuid"]
        if denial_uuid:
            denial_opt = Denial.filter_to_allowed_denials(current_user).get(
                denial_uuid=denial_uuid
            )
        else:
            denial_id = serializer.validated_data["denial_id"]
            denial_opt = Denial.filter_to_allowed_denials(current_user).get(
                denial_id=denial_id
            )
        if denial_opt is None:
            raise Exception("Denial not found")
        denial: Denial = denial_opt  # type: ignore
        appeal = None
        try:
            appeal = Appeal.filter_to_allowed_appeals(current_user).get(
                for_denial=denial, pending=True
            )
        except Appeal.DoesNotExist:
            pass
        patient_user = denial.patient_user
        if patient_user is None:
            raise Exception("Patient user not found on denial")
        user_domain = UserDomain.objects.get(
            id=auth_utils.get_domain_id_from_request(request)
        )
        completed_appeal_text = serializer.validated_data["completed_appeal_text"]
        insurance_company = serializer.validated_data["insurance_company"] or ""
        fax_phone = ""
        if "fax_phone" in serializer.validated_data:
            fax_phone = serializer.validated_data["fax_phone"]
        if fax_phone is None:
            fax_phone = denial.fax_phone
        pubmed_articles_to_include = []
        if "pubmed_articles_to_include" in serializer.validated_data:
            pubmed_articles_to_include = serializer.validated_data[
                "pubmed_articles_to_include"
            ]
        include_cover = True
        if "include_cover" in serializer.validated_data:
            include_cover = serializer.validated_data["include_cover"]
        # Note: we can also set this on the denial when we connect the health history if either
        # is true its included.
        include_provided_health_history = False
        if "include_provided_health_history" in serializer.validated_data:
            include_provided_health_history = serializer.validated_data[
                "include_provided_health_history"
            ]
        patient_user = denial.patient_user
        patient_name: str = "unkown"
        if patient_user is not None:
            patient_name = patient_user.get_combined_name()
        logger.debug("Creating or updating appeal")
        appeal = self.appeal_assembly_helper.create_or_update_appeal(
            appeal=appeal,
            name=patient_name,
            insurance_company=insurance_company,
            fax_phone=fax_phone,
            completed_appeal_text=completed_appeal_text,
            pubmed_ids_parsed=pubmed_articles_to_include,
            company_name="Fight Paperwork",
            email=current_user.email,
            denial=denial,
            primary_professional=denial.primary_professional,
            creating_professional=denial.creating_professional,
            domain=user_domain,
            cover_template_path="faxes/fpw_cover.html",
            cover_template_string=user_domain.cover_template_string or None,
            company_phone_number="202-938-3266",
            company_fax_number="415-840-7591",
            patient_user=patient_user,
            include_provided_health_history=include_provided_health_history,
            include_cover=include_cover,  # for now -- make this a flag on appeal
        )
        # Saved by the helper. A second full save here could write this
        # request's document back over one a later assembly stored.
        # The professional's pick, for the model-usage reporting the consumer
        # flow feeds through ChooseAppealHelper: without this no professional
        # pick ever reached ProposedAppeal.chosen=True.
        common_view_logic.record_professional_pick(
            denial,
            completed_appeal_text,
            proposed_appeal_id=serializer.validated_data.get("proposed_appeal_id"),
        )
        return Response(
            serializers.AssembleAppealResponseSerializer({"appeal_id": appeal.id}).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(responses=serializers.StatusResponseSerializer)
    @action(detail=False, methods=["post"])
    def invite_provider(self, request: Request) -> Response:
        current_user: User = request.user  # type: ignore
        serializer = serializers.InviteProviderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pk = serializer.validated_data["appeal_id"]
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user), pk=pk
        )
        professional_id = serializer.validated_data.get("professional_id")
        email = serializer.validated_data.get("email")

        # Anyone who can see the appeal may invite a professional to it, its
        # patient included, but not themselves: that would give the patient a
        # professional's rights over it (record_outcome).
        works_on_appeal = (
            Appeal.filter_to_professionals_appeals(current_user).filter(pk=pk).exists()
        )

        def refuse_self_invite(professional: ProfessionalUser) -> None:
            if professional.user_id == current_user.pk and not works_on_appeal:
                raise PermissionDenied("You cannot add yourself to this appeal.")

        if professional_id:
            professional = get_object_or_404(ProfessionalUser, id=professional_id)
            refuse_self_invite(professional)
            SecondaryAppealProfessionalRelation.objects.create(
                appeal=appeal, professional=professional
            )
        else:
            try:
                professional_user = ProfessionalUser.objects.get(user__email=email)
                refuse_self_invite(professional_user)
                SecondaryAppealProfessionalRelation.objects.create(
                    appeal=appeal, professional=professional_user
                )
            except ProfessionalUser.DoesNotExist:
                inviting_professional = ProfessionalUser.objects.get(user=current_user)
                domain = UserDomain.objects.get(
                    id=auth_utils.get_domain_id_from_request(request)
                )
                common_view_logic.ProfessionalNotificationHelper.send_signup_invitation(
                    email=email,
                    professional_name=inviting_professional.get_display_name(),
                    practice_number=domain.visible_phone_number,
                    practice_name=domain.name,
                )

        return Response(
            serializers.SuccessSerializer(
                {"message": "Provider invited successfully"}
            ).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(responses=serializers.StatisticsSerializer)
    @action(detail=False, methods=["get"])
    def stats(self, request: Request) -> Response:
        """Get relative statistics with comparison to previous period"""
        now = timezone.now()
        user: User = request.user  # type: ignore
        delta = request.GET.get("delta", "MoM")  # Default to Month over Month

        current_period_start = now
        current_period_end = now

        # Define previous period based on delta parameter
        if delta == "YoY":  # Year over Year
            current_period_start = current_period_start - relativedelta(years=1)
            previous_period_start = current_period_start - relativedelta(years=1)
        elif delta == "QoQ":  # Quarter over Quarter
            current_period_start = current_period_start - relativedelta(months=3)
            previous_period_start = current_period_start - relativedelta(months=3)
        else:  # MoM
            # Default to Month over Month if invalid delta
            current_period_start = current_period_start - relativedelta(months=1)
            previous_period_start = current_period_start - relativedelta(months=1)
        # Regardless end the previous period one microsend before the start of the current
        previous_period_end = current_period_start - relativedelta(microseconds=1)

        # Get user domain to calculate patients
        domain_id = auth_utils.get_domain_id_from_request(request)
        user_domain = None
        if domain_id:
            try:
                user_domain = UserDomain.objects.get(id=domain_id)
            except UserDomain.DoesNotExist:
                pass

        # Get current period statistics
        current_appeals = Appeal.filter_to_allowed_appeals(user).filter(
            creation_date__range=(
                current_period_start.date(),
                current_period_end.date(),
            )
        )
        current_total = current_appeals.count()
        current_pending = current_appeals.filter(pending=True).count()
        current_sent = current_appeals.filter(sent=True).count()

        # Use success field instead of response_date
        current_successful = current_appeals.filter(success=True).count()
        current_with_response = current_appeals.exclude(response_date=None).count()

        # Since we're looking for patients in the current range we can't use the UserDomain
        current_patients = (
            PatientUser.objects.filter(appeal__in=current_appeals).distinct().count()
        )

        # Get previous period statistics
        previous_appeals = Appeal.filter_to_allowed_appeals(user).filter(
            creation_date__range=(
                previous_period_start.date(),
                previous_period_end.date(),
            )
        )
        previous_total = previous_appeals.count()
        previous_pending = previous_appeals.filter(pending=True).count()
        previous_sent = previous_appeals.filter(sent=True).count()

        # Use success field instead of response_date
        previous_successful = previous_appeals.filter(success=True).count()
        previous_with_response = previous_appeals.exclude(response_date=None).count()

        # Get previous period patient count
        # Get the patients with appeals in previous period
        previous_patients = (
            PatientUser.objects.filter(appeal__in=previous_appeals).distinct().count()
        )

        # Set estimated payment value to None for now
        current_estimated_payment_value = None
        previous_estimated_payment_value = None

        statistics = {
            "current_total_appeals": current_total,
            "current_pending_appeals": current_pending,
            "current_sent_appeals": current_sent,
            "current_success_rate": (
                (current_successful / current_with_response * 100)
                if current_with_response > 0
                else 0
            ),
            "current_estimated_payment_value": current_estimated_payment_value,
            "current_total_patients": current_patients,
            "previous_total_appeals": previous_total,
            "previous_pending_appeals": previous_pending,
            "previous_sent_appeals": previous_sent,
            "previous_success_rate": (
                (previous_successful / previous_with_response * 100)
                if previous_with_response > 0
                else 0
            ),
            "previous_estimated_payment_value": previous_estimated_payment_value,
            "previous_total_patients": previous_patients,
            "period_start": current_period_start,
            "period_end": current_period_end,
        }

        return Response(serializers.StatisticsSerializer(statistics).data)

    @extend_schema(responses=serializers.AbsoluteStatisticsSerializer)
    @action(detail=False, methods=["get"])
    def absolute_stats(self, request: Request) -> Response:
        """Get absolute statistics without time windowing"""
        user: User = request.user  # type: ignore

        # Get user domain to calculate patients
        domain_id = auth_utils.get_domain_id_from_request(request)
        user_domain = None
        if domain_id:
            try:
                user_domain = UserDomain.objects.get(id=domain_id)
            except UserDomain.DoesNotExist:
                pass

        # Get all appeals the user has access to
        all_appeals = Appeal.filter_to_allowed_appeals(user)
        total_appeals = all_appeals.count()
        pending_appeals = all_appeals.filter(pending=True).count()
        sent_appeals = all_appeals.filter(sent=True).count()

        # Use success field instead of response_date
        successful_appeals = all_appeals.filter(success=True).count()
        with_response = all_appeals.exclude(response_date=None).count()
        success_rate = (
            (successful_appeals / with_response * 100) if with_response > 0 else 0.0
        )

        # Set estimated payment value to None for now
        estimated_payment_value = None

        # Get total patient count based on domain
        total_patients = 0
        if user_domain:
            # Get all patients related to this domain
            total_patients = (
                PatientUser.objects.filter(patientdomainrelation__domain=user_domain)
                .distinct()
                .count()
            )
        else:
            # Fallback to patients with appeals if domain not available
            total_patients = (
                PatientUser.objects.filter(appeal__in=all_appeals).distinct().count()
            )

        statistics = {
            "total_appeals": total_appeals,
            "pending_appeals": pending_appeals,
            "sent_appeals": sent_appeals,
            "success_rate": success_rate,
            "estimated_payment_value": estimated_payment_value,
            "total_patients": total_patients,
        }

        return Response(serializers.AbsoluteStatisticsSerializer(statistics).data)

    @extend_schema(
        responses={
            200: serializers.SearchResultSerializer,
            400: serializers.ErrorSerializer,
        }
    )
    @action(detail=False, methods=["get"])
    def search(self, request):
        query = request.GET.get("q", "")
        if not query:
            return Response(
                serializers.ErrorSerializer(
                    {"error": 'Please provide a search query parameter "q"'}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Search in Appeals with user permissions
        appeals = Appeal.filter_to_allowed_appeals(request.user).filter(
            Q(uuid__icontains=query)
            | Q(appeal_text__icontains=query)
            | Q(response_text__icontains=query)
        )

        # Convert appeals to search results
        search_results = []
        for appeal in appeals:
            search_results.append(
                {
                    "id": appeal.id,
                    "uuid": appeal.uuid,
                    "appeal_text": (
                        appeal.appeal_text[:200] if appeal.appeal_text else ""
                    ),
                    "pending": appeal.pending,
                    "sent": appeal.sent,
                    "mod_date": appeal.mod_date,
                    "has_response": appeal.response_date is not None,
                }
            )

        # Sort results by modification date (newest first)
        search_results.sort(key=lambda x: x["mod_date"], reverse=True)

        # Paginate results
        page_size = int(request.GET.get("page_size", 10))
        page = int(request.GET.get("page", 1))
        start_idx = (page - 1) * page_size
        end_idx = start_idx + page_size

        paginated_results = search_results[start_idx:end_idx]

        return Response(
            {
                "count": len(search_results),
                "next": page < len(search_results) // page_size + 1,
                "previous": page > 1,
                "results": paginated_results,
            }
        )


class InterestedProfessionalViewSet(viewsets.ViewSet, CreateMixin):
    """
    ViewSet for professional-interest leads submitted via the Fight Paperwork
    REST API.

    Public counterpart to the web /pro_version interest form: it records an
    InterestedProfessional lead and notifies the professional-signup inboxes
    (default to support42@fighthealthinsurance.com and
    professional@fighthealthinsurance.com, extendable via
    settings.PROFESSIONAL_SIGNUP_NOTIFICATION_EMAILS). Create-only: this is a
    public, unauthenticated endpoint, so lead removal is intentionally not
    exposed here (an email-only delete would let anyone erase a lead); data
    removal is handled out of band.
    """

    serializer_class = serializers.InterestedProfessionalSerializer

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def create(self, request: Request) -> Response:
        """Submit a new professional-interest lead."""
        return super().create(request)

    def perform_create(self, request: Request, serializer) -> Response:
        """Record the lead through the shared web-form helper.

        Same log, spam filter, repeat handling and cap as the web form. This
        endpoint never emailed the submitter, so it still doesn't. Every
        outcome gets the same success response.
        """
        record_professional_submission(
            InterestedProfessional(**serializer.validated_data),
            source="the Fight Paperwork REST API",
            subject_prefix="New pro REST signup",
            email_submitter=False,
        )
        return Response(
            serializers.StatusResponseSerializer({"status": "subscribed"}).data,
            status=status.HTTP_201_CREATED,
        )


class SendToUserViewSet(viewsets.ViewSet, SerializerMixin):
    """Send a draft appeal to a user to fill in."""

    serializer_class = serializers.SendToUserSerializer

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def post(self, request):
        current_user: User = request.user  # type: ignore
        serializer = self.deserialize(request.data)
        serializer.is_valid(raise_exception=True)
        # TODO: Send an e-mail to the patient
        appeal = Appeal.filter_to_allowed_appeals(current_user).get(
            id=serializer.validated_data["appeal_id"]
        )


def attachment_read_limit() -> int:
    """The most stored bytes a download reads: the upload limit, plus encryption's growth of about a third."""
    return stored_size_limit(serializers.MAX_ATTACHMENT_BYTES)


class AppealAttachmentViewSet(viewsets.ViewSet):
    """
    ViewSet for managing file attachments on appeals.

    Supports listing, uploading, downloading (with decryption), and deleting
    attachments. Files are encrypted at rest and decrypted on retrieval.
    """

    permission_classes = [IsAuthenticated]
    serializer_class = serializers.AppealAttachmentSerializer

    @extend_schema(
        responses={
            200: serializers.AppealAttachmentSerializer,
            400: serializers.ErrorSerializer,
        }
    )
    def list(self, request: Request) -> Response:
        """List attachments for a given appeal"""
        appeal_id = request.query_params.get("appeal_id")
        if not appeal_id:
            return Response(
                serializers.ErrorSerializer({"error": "appeal_id required"}).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        appeal_id_number: Optional[int] = (
            int(appeal_id) if appeal_id.isdigit() else None
        )
        if not appeal_id_number:
            return Response(
                serializers.ErrorSerializer({"error": "Invalid appeal_id"}).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        current_user: User = request.user  # type: ignore
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user), id=appeal_id_number
        )
        attachments = AppealAttachment.objects.filter(appeal=appeal)
        serializer = serializers.AppealAttachmentSerializer(attachments, many=True)
        return Response(serializer.data)

    @extend_schema(responses=serializers.AppealAttachmentSerializer)
    def create(self, request: Request) -> Response:
        """Upload a new attachment"""
        # Refuse an upload that says it's too large before parsing it; the form's own fields take far less than 1 MB.
        try:
            declared = int(request.META.get("CONTENT_LENGTH") or 0)
        except ValueError:
            declared = 0
        if declared > serializers.MAX_ATTACHMENT_BYTES + 1024 * 1024:
            return Response(
                {"error": "Attachment is too large"},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        from fighthealthinsurance import upload_rate_limit

        uploads = len(request.FILES.getlist("file"))
        if not upload_rate_limit.take(request, uploads):
            return Response(
                {"error": upload_rate_limit.refusal_message(uploads)},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )
        serializer = serializers.AppealAttachmentUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        current_user: User = request.user  # type: ignore
        appeal = get_object_or_404(
            Appeal.filter_to_allowed_appeals(current_user),
            id=serializer.validated_data["appeal_id"],
        )

        file = serializer.validated_data["file"]
        attachment = None
        try:
            attachment = AppealAttachment.objects.create(
                appeal=appeal,
                file=file,
                filename=file.name,
                mime_type=file.content_type,
            )
        except SuspiciousFileOperation:
            # Try with random filename, same extension
            from fighthealthinsurance.utils import (
                generate_random_filename_with_extension,
                generate_random_unsupported_filename,
            )

            random_filename = generate_random_filename_with_extension(file.name)
            try:
                attachment = AppealAttachment.objects.create(
                    appeal=appeal,
                    file=file,
                    filename=random_filename,
                    mime_type=file.content_type,
                )
            except SuspiciousFileOperation:
                # Try with .unsupported extension
                fallback_filename = generate_random_unsupported_filename()
                attachment = AppealAttachment.objects.create(
                    appeal=appeal,
                    file=file,
                    filename=fallback_filename,
                    mime_type=file.content_type,
                )
        return Response(
            serializers.AppealAttachmentSerializer(attachment).data,
            status=status.HTTP_201_CREATED,
        )

    @extend_schema(responses=serializers.AppealAttachmentSerializer)
    def retrieve(self, request: Request, pk: int) -> HttpResponseBase:
        """Download an attachment"""
        current_user: User = request.user  # type: ignore
        attachment = get_object_or_404(
            AppealAttachment.filter_to_allowed_attachments(current_user), id=pk
        )
        if not attachment.file:
            raise Http404("Attachment has no file")
        limit = attachment_read_limit()
        with attachment.file.open("rb") as file:
            raw = file.read(limit + 1)
        if len(raw) > limit:
            return Response(
                {"error": "Attachment is too large to download"},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )
        content = Cryptographer.decrypted(raw)
        # FileResponse needs a file-like object; raw bytes stream as digits.
        # The type comes from the name, not from what the uploader's browser
        # said, and the browser is told not to guess another.
        import mimetypes

        from fighthealthinsurance import upload_limits

        filename = upload_limits.safe_filename(attachment.filename)
        response = FileResponse(
            io.BytesIO(content),
            content_type=mimetypes.guess_type(filename)[0]
            or "application/octet-stream",
            as_attachment=True,
            filename=filename,
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response

    @extend_schema(responses=serializers.StatusResponseSerializer)
    def destroy(self, request: Request, pk=None) -> Response:
        """Delete an attachment"""
        current_user: User = request.user  # type: ignore
        attachment = get_object_or_404(
            AppealAttachment.filter_to_allowed_attachments(current_user), id=pk
        )
        attachment.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PriorAuthViewSet(viewsets.ViewSet, SerializerMixin):
    """ViewSet for managing prior authorization requests."""

    permission_classes = [IsAuthenticated]

    def get_serializer_class(self):
        if self.action == "create":
            return serializers.PriorAuthCreateSerializer
        elif self.action == "submit_answers":
            return serializers.PriorAuthAnswersSerializer
        elif self.action == "select_proposal":
            return serializers.PriorAuthSelectSerializer
        elif self.action == "retrieve":
            return serializers.PriorAuthDetailSerializer
        elif self.action == "extract_patient_fields":
            return serializers.ExtractPatientFieldsSerializer
        return serializers.PriorAuthRequestSerializer

    @extend_schema(
        request=serializers.ExtractPatientFieldsSerializer,
        responses={200: serializers.ExtractPatientFieldsResponseSerializer},
    )
    # Answers a signed-out caller itself, with a 401.
    @action(detail=False, methods=["post"], permission_classes=[AllowAny])
    @llm_usage.http_entry(llm_usage.PRO)
    def extract_patient_fields(self, request: Request) -> Response:
        """
        Extract patient fields from uploaded PDF text content using ML entity extraction.

        Accepts raw text extracted from a PDF and returns structured field values that can
        be used to prefill a prior auth form.
        """
        # Ensure user is authenticated
        if not request.user.is_authenticated:
            return Response(
                {"error": "Authentication required"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Deserialize and validate the request data
        serializer = serializers.ExtractPatientFieldsSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        # Get the raw text from the request
        text = serializer.validated_data["text"]

        # Get entity extraction backends
        entity_backends = ml_router.entity_extract_backends(use_external=False)

        if not entity_backends:
            return Response(
                {"error": "No entity extraction models available"},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        # Call entity extraction asynchronously for each field
        async def extract_fields() -> tuple[dict, bool]:
            """Extract all required fields from the text asynchronously.

            Returns the fields read and whether any model answered at all.
            Each field goes to the backends in the router's order: one that
            cannot be reached (down, 5xx, timeout) is skipped for the rest
            of this request and its fields go to the next. Asking only the
            first backend let one failing model empty the form, with an
            ERROR per field and nothing telling the person the read failed.
            """
            # Backend index -> why it could not read, for the one log line.
            failed: dict[int, str] = {}
            answered = False

            async def read_field(entity_type: str) -> Optional[str]:
                nonlocal answered
                for idx, model in enumerate(entity_backends):
                    if idx in failed:
                        continue
                    try:
                        value: Optional[str] = await model.get_entity(text, entity_type)
                    except _UNREACHED_MODEL_ERRORS as e:
                        failed.setdefault(idx, f"{model}: {describe_model_error(e)}")
                        continue
                    # Reached: None now means "not in the text".
                    answered = True
                    return value
                return None

            # Create tasks for parallel execution
            tasks = [
                read_field("patient_name"),
                read_field("member_id"),
                read_field("date_of_birth"),
                read_field("plan_id"),
                read_field("insurance_company"),
                # Remove diagnosis as it's not available from patient biographics
            ]

            # Field names corresponding to the tasks
            fields = [
                "patient_name",
                "member_id",
                "dob",
                "plan_id",
                "insurance_company",
            ]

            # Run all extraction tasks in parallel
            results = {}
            with llm_usage.llm_task("entity_extraction"):
                extracted_values = await asyncio.gather(*tasks, return_exceptions=True)

            from fighthealthinsurance.generate_appeal import is_plausible_identifier

            for i, value in enumerate(extracted_values):
                if i < len(fields):  # Safety check
                    field = fields[i]
                    if not isinstance(value, Exception) and value:
                        # Validate identifier-type fields
                        if (
                            field
                            in (
                                "plan_id",
                                "member_id",
                            )
                            and isinstance(value, str)
                            and not is_plausible_identifier(value)
                        ):
                            logger.debug(f"Rejected implausible {field}: {value}")
                            continue
                        results[field] = value
                    elif isinstance(value, Exception):
                        # Not a model that could not be reached (read_field
                        # moves on from those): likely a code bug.
                        logger.error(f"Error extracting {field}: {value}")

            if failed:
                reasons = "; ".join(failed.values())
                if answered:
                    logger.debug(f"PA prefill: skipped failing models -- {reasons}")
                else:
                    logger.warning(
                        f"PA prefill: no entity model could read the document "
                        f"({len(entity_backends)} tried) -- {reasons}"
                    )
            return results, answered

        # Run the extraction and get the results
        try:
            extracted_fields, answered = async_to_sync(extract_fields)()
            if not answered:
                # Every model failed, so an empty form would say the
                # document holds none of these fields. Say the read failed,
                # as for no model at all.
                return Response(
                    {
                        "error": "Could not read the document right now; "
                        "please fill in the fields by hand or try again"
                    },
                    status=status.HTTP_503_SERVICE_UNAVAILABLE,
                )

            # Compute confidence notes BEFORE parsing the DOB so the raw
            # string the LLM emitted can be checked against the source text.
            # Always emit a note per expected field (defaulting to "low" when
            # the extractor returned nothing) so callers never have to
            # special-case missing keys.
            from fighthealthinsurance.field_confidence import score_extracted_field

            expected_fields = (
                "patient_name",
                "member_id",
                "dob",
                "plan_id",
                "insurance_company",
            )
            confidence_notes = {
                field: score_extracted_field(field, extracted_fields.get(field), text)
                for field in expected_fields
            }

            # Process date of birth if present
            if "dob" in extracted_fields:
                try:
                    # Try to parse the date from various formats
                    from dateutil import parser

                    dob_str = extracted_fields["dob"]
                    # If parsing fails, the field will remain as string
                    extracted_fields["dob"] = parser.parse(dob_str).date()
                except Exception as e:
                    logger.error(f"Error parsing date of birth: {e}")
                    # Keep the original string if date parsing fails

            extracted_fields["confidence_notes"] = confidence_notes

            # Create a response serializer to validate the data
            response_serializer = serializers.ExtractPatientFieldsResponseSerializer(
                extracted_fields
            )

            # Return the response with the extracted fields
            return Response(response_serializer.data, status=status.HTTP_200_OK)
        except Exception as e:
            logger.error(f"Error in extract_patient_fields: {e}")
            return Response(
                {"error": "Failed to extract patient information"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    @extend_schema(responses=serializers.PriorAuthRequestSerializer)
    @llm_usage.http_entry(llm_usage.PRO)
    def create(self, request: Request) -> Response:
        """Create a new prior authorization request and generate initial questions."""
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)

        current_user: User = request.user  # type: ignore
        professional_user = get_object_or_404(ProfessionalUser, user=current_user)

        created_for_professional_user_id = serializer.validated_data.get(
            "created_for_professional_user_id"
        )
        logger.debug(
            "Looking up created_for_professional_user_id {}".format(
                created_for_professional_user_id
            )
        )
        created_for_professional_user = None
        if created_for_professional_user_id:
            created_for_professional_user = get_object_or_404(
                ProfessionalUser, id=created_for_professional_user_id
            )

        # Extract domain from session
        domain_id = request.session.get("domain_id")
        domain = None
        if domain_id:
            domain = get_object_or_404(UserDomain, id=domain_id)

        patient_name = None
        if "patient_name" in serializer.validated_data:
            patient_name = serializer.validated_data["patient_name"]

        # Create the prior auth request
        prior_auth = PriorAuthRequest.objects.create(
            creator_professional_user=professional_user,
            created_for_professional_user=created_for_professional_user,
            diagnosis=serializer.validated_data["diagnosis"],
            treatment=serializer.validated_data["treatment"],
            insurance_company=serializer.validated_data["insurance_company"],
            patient_name=patient_name,
            patient_health_history=serializer.validated_data.get(
                "patient_health_history", ""
            ),
            domain=domain,
            mode=serializer.validated_data.get("mode", "guided"),
            status="initial",
            urgent=serializer.validated_data.get("urgent", False),
            member_id=serializer.validated_data.get("member_id", ""),
            patient_dob=serializer.validated_data.get("patient_dob", None),
            proposal_type=serializer.validated_data.get("proposal_type", "letter"),
        )

        prior_auth.save()

        prior_auth = async_to_sync(self._generate_questions)(prior_auth)

        # Return the response immediately with status questions_asked

        response_data = serializers.PriorAuthRequestSerializer(prior_auth).data
        return Response(response_data, status=status.HTTP_201_CREATED)

    async def _generate_questions(
        self, prior_auth: PriorAuthRequest
    ) -> PriorAuthRequest:
        """
        Generate questions for the prior authorization request using MLAppealQuestionsHelper.
        This runs asynchronously after the initial response is sent.

        For 'raw' mode: generates a single question asking for patient health history
        For 'guided' mode: generates multiple structured questions based on diagnosis and treatment
        """
        try:
            from fighthealthinsurance.ml.ml_appeal_questions_helper import (
                MLAppealQuestionsHelper,
            )

            # Handle based on the selected mode
            if prior_auth.mode == "raw":
                # For raw mode, just provide a single generic question for patient history
                questions = [
                    (
                        "Please provide the patient's complete health history relevant to this prior authorization request:",
                        prior_auth.patient_health_history or "",
                    )
                ]
            else:
                # For guided mode, generate structured questions
                # None means nobody answered; here that is a shorter list.
                questions = (
                    await MLAppealQuestionsHelper.generate_generic_questions(
                        procedure=prior_auth.treatment,
                        diagnosis=prior_auth.diagnosis,
                        timeout=90,
                    )
                    or []
                )
                questions.append(
                    (
                        "Please provide any additional health history relevant to this prior authorization request:",
                        prior_auth.patient_health_history or "",
                    ),
                )

                # Also generate specific questions if health history is provided
                if prior_auth.patient_health_history:
                    specific_questions = (
                        await MLAppealQuestionsHelper.generate_specific_questions(
                            denial_text=None,
                            patient_context=prior_auth.patient_health_history,
                            procedure=prior_auth.treatment,
                            diagnosis=prior_auth.diagnosis,
                            timeout=90,
                            use_external=False,
                        )
                    )

                    # Combine questions, removing duplicates
                    existing_questions = {q[0] for q in questions}
                    for q in specific_questions or []:
                        if q[0] not in existing_questions:
                            questions.append(q)

            # Update the prior auth with the generated questions
            prior_auth.questions = questions
            prior_auth.status = "questions_asked"
            await prior_auth.asave()
            logger.info(
                f"Generated {len(questions)} questions for prior auth {prior_auth.id}"
            )
            return prior_auth
        except Exception as e:
            logger.opt(exception=True).error(
                f"Error generating questions for prior auth {prior_auth.id}: {e}"
            )
            return prior_auth

    @extend_schema(responses=serializers.PriorAuthRequestSerializer)
    @action(detail=True, methods=["post"])
    def submit_answers(self, request: Request, pk=None) -> Response:
        """Submit answers to the questions for a prior authorization request."""
        current_user: User = request.user  # type: ignore
        prior_auth = get_object_or_404(
            PriorAuthRequest.filter_to_allowed_requests(current_user), id=pk
        )
        serializer = self.deserialize(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except ValidationError as e:
            logger.error(f"Validation error: {e}")
            return Response(
                {"error": "Invalid data", "details": str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        answers = None
        if "answers" in serializer.validated_data:
            answers = serializer.validated_data["answers"]

        # Verify token
        token = serializer.validated_data["token"]
        if str(prior_auth.token) != str(token):
            return Response(
                {"error": "Invalid token"}, status=status.HTTP_403_FORBIDDEN
            )

        # Save answers and update status
        prior_auth.answers = serializer.validated_data["answers"]
        prior_auth.status = "questions_answered"
        prior_auth.save()

        return Response(
            serializers.PriorAuthRequestSerializer(prior_auth).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(responses=serializers.SuccessSerializer)
    @action(detail=True, methods=["post"])
    def select_proposal(self, request: Request, pk=None) -> Response:
        """Select a proposed prior authorization as the final version."""
        current_user: User = request.user  # type: ignore
        prior_auth = get_object_or_404(
            PriorAuthRequest.filter_to_allowed_requests(current_user), id=pk
        )
        serializer = self.deserialize(data=request.data)
        serializer.is_valid(raise_exception=True)

        user_text = None
        if "user_text" in serializer.validated_data:
            user_text = serializer.validated_data["user_text"]

        # Verify token
        token = serializer.validated_data["token"]
        if str(prior_auth.token) != str(token):
            return Response(
                {"error": "Invalid token"}, status=status.HTTP_403_FORBIDDEN
            )

        # Find the proposal
        proposed_id = serializer.validated_data["proposed_id"]
        proposal = get_object_or_404(
            ProposedPriorAuth, proposed_id=proposed_id, prior_auth_request=prior_auth
        )

        # Mark as selected and update status
        ProposedPriorAuth.objects.filter(prior_auth_request=prior_auth).update(
            selected=False
        )
        proposal.selected = True
        proposal.save()

        # Determine which text to use (user-edited or original proposal)
        text_to_use = user_text or proposal.text

        # Substitute patient and provider information into the text
        from fighthealthinsurance.prior_auth_utils import PriorAuthTextSubstituter

        substituted_text = (
            PriorAuthTextSubstituter.substitute_patient_and_provider_info(
                prior_auth, text_to_use
            )
        )

        # Save the substituted text
        prior_auth.text = substituted_text
        prior_auth.status = "completed"
        prior_auth.save()

        return Response(
            serializers.SuccessSerializer(
                {"message": "Prior authorization proposal selected successfully"}
            ).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(responses=serializers.PriorAuthDetailSerializer)
    def retrieve(self, request: Request, pk=None) -> Response:
        """Retrieve a detailed view of a specific prior authorization request."""
        current_user: User = request.user  # type: ignore
        prior_auth = get_object_or_404(
            PriorAuthRequest.filter_to_allowed_requests(current_user), id=pk
        )

        return Response(
            serializers.PriorAuthDetailSerializer(prior_auth).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(responses=serializers.PriorAuthRequestSerializer(many=True))
    def list(self, request: Request) -> Response:
        """List all prior authorization requests accessible to the current user."""
        current_user: User = request.user  # type: ignore
        prior_auths = PriorAuthRequest.filter_to_allowed_requests(current_user)

        # Basic filtering options
        status_filter = request.query_params.get("status")
        if status_filter:
            prior_auths = prior_auths.filter(status=status_filter)

        # Sorting
        sort_by = request.query_params.get("sort_by", "-created_at")
        prior_auths = prior_auths.order_by(sort_by)

        return Response(
            serializers.PriorAuthRequestSerializer(prior_auths, many=True).data,
            status=status.HTTP_200_OK,
        )


class ProposedPriorAuthViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for viewing proposed prior authorizations."""

    permission_classes = [IsAuthenticated]
    serializer_class = serializers.ProposedPriorAuthSerializer

    def get_queryset(self):
        current_user: User = self.request.user  # type: ignore

        # Get the prior auth ID from the URL
        prior_auth_id = self.kwargs.get("prior_auth_id")
        if not prior_auth_id:
            return ProposedPriorAuth.objects.none()

        # Check if the user has access to the related prior auth
        prior_auth = get_object_or_404(
            PriorAuthRequest.filter_to_allowed_requests(current_user), id=prior_auth_id
        )

        # Return proposals for this prior auth
        return ProposedPriorAuth.objects.filter(prior_auth_request=prior_auth)


class ChooserViewSet(viewsets.ViewSet):
    """
    ViewSet for the Chooser (Best-Of Selection) system.

    Provides endpoints for:
    - GET /api/chooser/next/appeal - Get next appeal chooser task
    - GET /api/chooser/next/chat - Get next chat chooser task
    - POST /api/chooser/vote - Submit a vote for a task
    """

    # Allow unauthenticated access and disable CSRF checks
    # This allows both logged-in and anonymous users to vote
    permission_classes = [AllowAny]
    authentication_classes = []

    # The "I'm not a robot" check at the start of the Arena. The page sends
    # the tick's token in this header with its first next-task request; a
    # good one marks the session, so the box is ticked once per session,
    # not once per round. Votes and skips then need the mark too.
    CAPTCHA_HEADER = "X-Recaptcha-Response"
    CAPTCHA_SESSION_KEY = "chooser_captcha_passed"
    CAPTCHA_ERROR = "captcha_required"
    # Every token sent is a call to Google from a worker, on an endpoint
    # anyone can reach, so an address gets this many checks per window
    # (counted in the shared cache) before it is told to wait. A person
    # ticks once; a flood of junk tokens stops at the cap.
    CAPTCHA_MAX_CHECKS = 20
    CAPTCHA_CHECK_WINDOW_SECONDS = 10 * 60

    @staticmethod
    def _client_address(request: Request) -> str:
        """The address a captcha check is charged to: what Cloudflare saw
        (CF-Connecting-IP, which it overwrites on every request, so the
        requester cannot pick it; see client_network), else the peer, for
        local runs and in-cluster calls that never passed Cloudflare."""
        from fighthealthinsurance import client_network

        address = client_network.cf_ip_from_meta(request.META)
        if address and address != client_network.NO_ADDRESS:
            return address
        return str(request.META.get("REMOTE_ADDR", ""))

    def _captcha_check_allowed(self, request: Request) -> bool:
        """Count this check against the address; False once the window's
        cap is spent. A cache that cannot answer allows the check: the
        cap is a guard, not the gate."""
        key = f"chooser_captcha_checks:{self._client_address(request)}"
        try:
            if cache.add(key, 1, self.CAPTCHA_CHECK_WINDOW_SECONDS):
                return True
            return int(cache.incr(key)) <= self.CAPTCHA_MAX_CHECKS
        except Exception as e:
            logger.debug(f"Captcha check cap unavailable: {e}")
            return True

    def _captcha_gate(self, request: Request) -> Optional[Response]:
        """None when the captcha is off (see ReCaptchaOptionalMixin) or this
        session has passed it, else the 403 to answer with. The token is
        checked with Google through ChooserCaptchaForm, the same field the
        site's other forms use, so its reasons (an unticked box, an expired
        or reused tick, Google out of reach, a refused answer) come back as
        that field's codes in ``code`` with its message in ``message``."""
        from fighthealthinsurance.forms import (
            ChooserCaptchaForm,
            ReCaptchaOptionalMixin,
        )

        if not ReCaptchaOptionalMixin._is_recaptcha_enabled():
            return None
        if request.session.get(self.CAPTCHA_SESSION_KEY):
            return None
        token = request.headers.get(self.CAPTCHA_HEADER, "")
        if token and not self._captcha_check_allowed(request):
            return Response(
                {
                    "error": self.CAPTCHA_ERROR,
                    "code": "captcha_rate_limited",
                    "message": "Too many tries. Please wait a few minutes, then tick the box again.",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        form = ChooserCaptchaForm(data={"g-recaptcha-response": token} if token else {})
        if form.is_valid():
            request.session[self.CAPTCHA_SESSION_KEY] = True
            request.session.save()
            return None
        errors = form.errors.as_data().get("captcha", [])
        code = next((str(e.code) for e in errors if e.code), "required")
        message = next(
            (m for e in errors for m in e.messages),
            'Please tick the "I\'m not a robot" box first.',
        )
        return Response(
            {"error": self.CAPTCHA_ERROR, "code": code, "message": message},
            status=status.HTTP_403_FORBIDDEN,
        )

    def _get_session_key(self, request: Request) -> str:
        """Get or create a session key for the request."""
        if not request.session.session_key:
            request.session.create()
        session_key = request.session.session_key
        if not session_key:
            # Check if we already have a fallback session key stored
            fallback_key = request.session.get("_fallback_session_key")
            if fallback_key:
                return str(fallback_key)
            # Generate a new fallback session key and persist it
            import uuid

            fallback_key = f"fallback-{uuid.uuid4().hex}"
            request.session["_fallback_session_key"] = fallback_key
            request.session.save()
            session_key = fallback_key
        return session_key

    # The sub-key a client address is digested under for ChooserVote and
    # ChooserSkip.client_key. One fixed period: the digest has to match the
    # same address next week too, or a cookieless judge sees old cases again.
    VOTER_KEY_LABEL = b"chooser-voter"
    VOTER_KEY_PERIOD = "all"

    def _voter(self, request: Request) -> dict:
        """Who is judging, as the fields a vote or skip is stored with:
        ``session_key``, the signed-in ``user`` (or None), and
        ``client_key``, a keyed digest of the client address (blank when
        there is none). Not the raw address, which is personal data the
        Arena has no use for beyond telling one judge from another."""
        from django.contrib.auth import get_user

        # The view takes no DRF authenticators, so DRF's user is anonymous
        # (unless a test forced one), and DRF writes that anonymous user over
        # the Django request's too. The person signed in to the site is read
        # from the session itself.
        user = getattr(request, "user", None)
        if not getattr(user, "is_authenticated", False):
            user = get_user(request._request)
        if not getattr(user, "is_authenticated", False):
            user = None
        # The view takes no DRF authenticators, so DRF's CSRF check (part of
        # its session authentication) never runs. A vote or skip only counts
        # for the signed-in user when the request passes it, or a page on
        # another site could post a skip that hides a case from the user in
        # all their sessions. Failing it, the request still counts for its
        # session, as it did before users were recorded.
        if user is not None and not self._passes_csrf(request):
            user = None
        return {
            "session_key": self._get_session_key(request),
            "user": user,
            "client_key": self.client_key_for(self._client_address(request)),
        }

    @classmethod
    def client_key_for(cls, address: str) -> str:
        """The stored digest of a client address, or blank for none."""
        from fighthealthinsurance import client_network

        if not address:
            return ""
        return client_network.period_key(
            cls.VOTER_KEY_LABEL, cls.VOTER_KEY_PERIOD, address
        )

    @staticmethod
    def _passes_csrf(request: Request) -> bool:
        """Whether the request passes Django's CSRF check, the way DRF's
        SessionAuthentication enforces it. Safe methods always pass."""
        from rest_framework.authentication import CSRFCheck

        def no_view(_request: typing.Any) -> HttpResponseBase:
            return HttpResponseBase()

        check = CSRFCheck(no_view)
        check.process_request(request._request)
        return check.process_view(request._request, no_view, (), {}) is None

    @staticmethod
    def _has_session(request: Request) -> bool:
        """Whether the request came in an established session: it brought a
        session cookie naming the session it is in (not one that expired or
        was deleted, which gets a new session under the same cookie name),
        and the session has a real key (not the fallback, which only lasts as
        long as a session the client keeps)."""
        from django.conf import settings

        cookie = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
        if not cookie or cookie != request.session.session_key:
            return False
        return not request.session.get("_fallback_session_key")

    # A session that began without one inherits what its address had judged
    # by then: the address digest and the moment, kept in the session, so a
    # judge does not get those cases back on their second request (when the
    # new cookie makes the session, not the address, say who they are), and
    # a later vote by another session at a shared address still does not
    # hide anything from them.
    SESSION_ADDRESS_KEY = "chooser_address_key"
    SESSION_ADDRESS_UNTIL = "chooser_address_until"

    # When each task was served to this session, so a vote can be timed by
    # the server (ChooserVote.served_at) and not only by the client's word.
    # Kept for the most recent few tasks: a judge has one case open at a
    # time, and the session should not grow with every round.
    SESSION_SERVED_KEY = "chooser_served_at"
    SESSION_SERVED_LIMIT = 10
    # The cap on a client's active_ms: a page left visible for a day is
    # recorded as a day.
    ACTIVE_MS_CAP = 24 * 60 * 60 * 1000
    USER_AGENT_CHARS = 400

    @classmethod
    def _clamp_active_ms(cls, value: typing.Any) -> Optional[int]:
        """A client's active_ms as stored: a number clamped to between zero
        and ACTIVE_MS_CAP, or None for anything that is not a number."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if value != value:  # NaN
            return None
        return int(max(0, min(value, cls.ACTIVE_MS_CAP)))

    def _network_details(self, request: Request) -> dict:
        """Improve review insights with the judge's network, as the
        ChooserVote fields network_class, asn_name and country: classed and
        named, never the address itself. Blank when there is no address
        Cloudflare vouched for (local runs, in-cluster calls)."""
        from fhi_users.audit import get_asn_info
        from fighthealthinsurance import client_network

        cf_country = client_network.cf_country_from_meta(request.META)
        address = client_network.cf_ip_from_meta(request.META)
        if not address or address == client_network.NO_ADDRESS:
            # Cloudflare sets both headers, so a country alone came from
            # somewhere else.
            return {"network_class": "", "asn_name": "", "country": ""}
        _asn_number, asn_name = get_asn_info(address)
        return {
            "network_class": client_network.classify(address, asn_name, cf_country),
            "asn_name": asn_name[:200],
            "country": cf_country,
        }

    def _remember_served(self, request: Request, task_id: int) -> None:
        """Note that ``task_id`` was just served to this session."""
        served = dict(request.session.get(self.SESSION_SERVED_KEY) or {})
        served.pop(str(task_id), None)
        served[str(task_id)] = timezone.now().isoformat()
        # Dicts keep insertion order, so the oldest serves go first.
        while len(served) > self.SESSION_SERVED_LIMIT:
            served.pop(next(iter(served)))
        request.session[self.SESSION_SERVED_KEY] = served

    def _served_at(self, request: Request, task_id: int) -> Optional[datetime.datetime]:
        """When ``task_id`` was last served to this session, or None."""
        served = request.session.get(self.SESSION_SERVED_KEY) or {}
        value = served.get(str(task_id)) if isinstance(served, dict) else None
        if not value:
            return None
        try:
            return datetime.datetime.fromisoformat(value)
        except (TypeError, ValueError):
            return None

    def _judged_by(self, request: Request, voter: dict) -> Q:
        """The votes or skips this judge already made: the session's, the
        signed-in user's from any session, and the ones made from the same
        address up to when this session began, if it began without one."""
        judged = Q(session_key=voter["session_key"])
        if voter["user"] is not None:
            judged |= Q(user=voter["user"])
        if voter["client_key"] and not self._has_session(request):
            judged |= Q(client_key=voter["client_key"])
            if self.SESSION_ADDRESS_KEY not in request.session:
                request.session[self.SESSION_ADDRESS_KEY] = voter["client_key"]
                request.session[self.SESSION_ADDRESS_UNTIL] = timezone.now().isoformat()
            return judged
        inherited = request.session.get(self.SESSION_ADDRESS_KEY)
        until = request.session.get(self.SESSION_ADDRESS_UNTIL)
        if inherited and until:
            try:
                judged |= Q(
                    client_key=inherited,
                    created_at__lte=datetime.datetime.fromisoformat(until),
                )
            except ValueError:
                pass
        return judged

    def _settle(self, task_id: int) -> None:
        """Stop serving the task if its votes and skips now show a clear
        winner or that it is clearly undecided (chooser_settlement). Best
        effort: the vote or skip that led here is already recorded."""
        try:
            chooser_settlement.settle_task(task_id)
        except Exception as e:
            logger.warning(f"Chooser task {task_id}: could not check settlement: {e}")

    def _get_next_task(self, request: Request, task_type: str) -> Response:
        """
        Get the next available chooser task for the given type.

        Selection logic (chooser_complexity.ordered_for_judge), over READY
        tasks only: one whose votes already show a clear winner, or show it
        is clearly undecided, has been settled to EXHAUSTED
        (chooser_settlement) and is not served again.
        1. Exclude tasks this judge has already voted on or skipped: in this
           session, as the signed-in user from any session, or, when the
           request brought no session, from the same address (_judged_by)
        2. While the session is warming up (its first votes on this type),
           or when it asks for straightforward or complex cases (the
           ``difficulty`` query parameter), prefer appeal cases with
           evidence attached, then the cases whose complexity is nearest to
           what it is ready for or asked for; an unscored task counts as
           the hardest
        3. Prefer tasks built by the newest case pipeline
           (ChooserTask.case_version: the appeal cases with article
           summaries and a simulated interview), so their votes come first
        4. Among those, prefer tasks with zero votes
        5. If none, select tasks with the fewest total votes
        """
        denied = self._captcha_gate(request)
        if denied is not None:
            return denied
        voter = self._voter(request)
        judged = self._judged_by(request, voter)

        # Get tasks that this judge has already voted on or skipped. The
        # votes on this type are the rounds the judge has done, which set
        # how complex a case they are ready for; skips are not rounds.
        # Both stay in the database as subqueries: a judge matched by a
        # shared address can have a long history, and this endpoint is polled.
        rounds = (
            ChooserVote.objects.filter(judged, task__task_type=task_type)
            .values("task_id")
            .distinct()
            .count()
        )

        # Find READY tasks of the requested type that haven't been voted on or skipped.
        available_tasks = (
            ChooserTask.objects.filter(task_type=task_type, status="READY")
            .exclude(id__in=ChooserVote.objects.filter(judged).values("task_id"))
            .exclude(id__in=ChooserSkip.objects.filter(judged).values("task_id"))
            .annotate(vote_count=Count("votes"))
        )
        difficulty = chooser_complexity.preference_from(
            request.query_params.get("difficulty")
        )
        practice_area = normalize_practice_area(
            request.query_params.get("practice_area")
        )

        # A requested specialty never holds up the general pool. Prefer a
        # matching case already on file; otherwise ask for one in the
        # background and serve the usual next case while it is being written.
        task = None
        if practice_area:
            task = chooser_complexity.ordered_for_judge(
                available_tasks.filter(
                    context_json__practice_area=practice_area,
                    id__in=ChooserCandidate.objects.filter(is_active=True).values(
                        "task_id"
                    ),
                ),
                task_type,
                rounds,
                difficulty,
            ).first()
            if not task:
                from fighthealthinsurance.chooser_tasks import (
                    trigger_practice_area_prefill_async,
                )

                try:
                    trigger_practice_area_prefill_async(
                        task_type, practice_area, judged=judged
                    )
                except Exception as e:
                    logger.warning(f"Could not trigger practice-area prefill: {e}")
        if not task:
            task = chooser_complexity.ordered_for_judge(
                available_tasks, task_type, rounds, difficulty
            ).first()

        if not task:
            # Nothing for this session. Generation used to run right here,
            # synchronously, on an anonymous and unthrottled endpoint: one
            # scenario call plus up to a dozen candidate calls, two of them to
            # paid providers, holding a worker for minutes, on demand. Hand
            # the pool to the throttled background prefill instead and tell
            # the client to come back; the refill actor tops the pool up too.
            # The pool may not be short at all, only used up by this session,
            # so say which type ran out.
            from fighthealthinsurance.chooser_tasks import (
                CHOOSER_PENDING_RETRY_SECONDS,
                generation_underway,
                trigger_prefill_async,
            )

            started = False
            try:
                started = bool(trigger_prefill_async(exhausted=task_type))
            except Exception as e:
                logger.warning(f"Could not trigger chooser prefill: {e}")
            # A task of this type is being written: by the prefill just set
            # off, or by the process holding the type's generation claim (an
            # earlier prefill, the refill actor, a backfill). That is not an
            # empty pool but a task minutes away, so 202 with when to ask
            # again, and the client waits for it. 404 only when nothing is
            # underway: there the client has nothing to wait for. (A 4xx
            # here was also a django.request WARNING on every poll.)
            if started or generation_underway(task_type):
                return Response(
                    serializers.ChooserNoTaskSerializer(
                        {
                            "message": "A new case is being written",
                            "task_type": task_type,
                            "generating": True,
                            "retry_after": CHOOSER_PENDING_RETRY_SECONDS,
                        }
                    ).data,
                    status=status.HTTP_202_ACCEPTED,
                )
            return Response(
                serializers.ChooserNoTaskSerializer(
                    {
                        "message": "No tasks available",
                        "task_type": task_type,
                        "generating": False,
                    }
                ).data,
                status=status.HTTP_404_NOT_FOUND,
            )

        # Get candidates for this task
        candidates = ChooserCandidate.objects.filter(
            task=task, is_active=True
        ).order_by("candidate_index")

        if not candidates.exists():
            return Response(
                serializers.ChooserNoTaskSerializer(
                    {
                        "message": "Task has no candidates",
                        "task_type": task_type,
                        "generating": False,
                    }
                ).data,
                status=status.HTTP_404_NOT_FOUND,
            )

        # Build context from the task
        context = {}
        if task.context_json:
            context = task.context_json
        if task.task_type == "appeal":
            # Jev's verdict on each article of the evidence, read from the
            # stored judgments as the case is served (so an older case gets
            # them too) and never written back: the stored case stays what
            # the drafts were given. A referee aid; a case it could not be
            # read for is served without it.
            from fighthealthinsurance.chooser_tasks import annotate_evidence_verdicts

            try:
                context = annotate_evidence_verdicts(context)
            except Exception as e:
                logger.warning(
                    f"Chooser task {task.id}: could not attach evidence verdicts: {e}"
                )

        # Serialize candidates. Blind: no model name, synthesized flag or
        # metadata leaves the server (see ChooserCandidateSerializer); the
        # old payload carried all three, so a voter who opened the network
        # tab could vote for a brand. Nor the row id or candidate_index:
        # both run in generation order (internal first, synthesized last),
        # so each candidate goes out as an opaque token instead.
        from fighthealthinsurance.chooser_tasks import served_tool_calls

        candidate_data = [
            {
                "id": candidate_token(c.id),
                "kind": c.kind,
                "content": c.content,
                # Only the lookups from the metadata, never the rest of it,
                # and without the mark the combined draft's lookups carry.
                "tool_calls": served_tool_calls(c),
            }
            for c in candidates
        ]
        # Served in random order, so the voter is blind to model class: the
        # stored order (internal model first, synthesized last) is otherwise
        # perfectly correlated with the position on the page, and a vote for
        # "Option A" cannot be told from a vote for the internal model. The
        # client sends presented_candidate_ids in the order it rendered, so
        # the display order is persisted per vote for later analysis.
        random.shuffle(candidate_data)
        response_data = {
            "task_id": task.id,
            "task_type": task.task_type,
            "task_context": context,
            "candidates": candidate_data,
        }
        if voter["user"] is not None:
            response_data["review_count"] = ChooserVote.objects.filter(
                user=voter["user"]
            ).count()
        paid_run = paid_reviews.session_for(request)
        if paid_run is not None:
            response_data["paid_review"] = paid_reviews.progress(paid_run)
        self._remember_served(request, task.id)

        return Response(
            serializers.ChooserTaskSerializer(response_data).data,
            status=status.HTTP_200_OK,
        )

    # 202: no task for this session yet, but one is being written; the body
    # says when to ask again. 404: none, and nothing underway.
    _NEXT_TASK_RESPONSES = {
        200: serializers.ChooserTaskSerializer,
        202: serializers.ChooserNoTaskSerializer,
        404: serializers.ChooserNoTaskSerializer,
    }
    # The kind of case the judge asked for after their first round; without
    # it (or with a value not listed) the warm-up decides.
    _DIFFICULTY_PARAMETER = OpenApiParameter(
        name="difficulty",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        enum=list(chooser_complexity.PREFERENCES),
        description=(
            "Serve the simplest cases first (straightforward) or the most "
            "complex first (complex). Omit it for the usual warm-up."
        ),
    )

    _PRACTICE_AREA_PARAMETER = OpenApiParameter(
        name="practice_area",
        type=OpenApiTypes.STR,
        location=OpenApiParameter.QUERY,
        required=False,
        description=(
            "Prefer cases in this supported practice area. Matching cases are "
            "generated in the background; general cases remain available meanwhile."
        ),
    )
    _NEXT_TASK_PARAMETERS = [_DIFFICULTY_PARAMETER, _PRACTICE_AREA_PARAMETER]

    @extend_schema(responses=_NEXT_TASK_RESPONSES, parameters=_NEXT_TASK_PARAMETERS)
    @action(detail=False, methods=["get"], url_path="next/appeal")
    def next_appeal(self, request: Request) -> Response:
        """Get the next appeal letter chooser task."""
        return self._get_next_task(request, "appeal")

    @extend_schema(responses=_NEXT_TASK_RESPONSES, parameters=_NEXT_TASK_PARAMETERS)
    @action(detail=False, methods=["get"], url_path="next/chat")
    def next_chat(self, request: Request) -> Response:
        """Get the next chat response chooser task."""
        return self._get_next_task(request, "chat")

    @extend_schema(
        request=serializers.ChooserVoteRequestSerializer,
        responses={
            200: serializers.ChooserVoteResponseSerializer,
            400: serializers.ErrorSerializer,
            404: serializers.ErrorSerializer,
        },
    )
    @action(detail=False, methods=["post"])
    def vote(self, request: Request) -> Response:
        """Record one review: a winner, a tie, or no usable candidates.

        Candidate references and outcomes are validated before creating the
        vote. Signed-in judges also receive their account-wide review count.
        """
        serializer = serializers.ChooserVoteRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                serializers.ErrorSerializer({"error": str(serializer.errors)}).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        denied = self._captcha_gate(request)
        if denied is not None:
            return denied

        voter = self._voter(request)
        judged = self._judged_by(request, voter)
        task_id = serializer.validated_data["task_id"]
        all_bad = serializer.validated_data["all_bad"]
        chosen_token = serializer.validated_data.get("chosen_candidate_id")
        if all_bad and (
            chosen_token is not None or serializer.validated_data["tied_candidate_ids"]
        ):
            return Response(
                serializers.ErrorSerializer(
                    {"error": "An all-bad review cannot name a winner or a tie"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not all_bad and chosen_token is None:
            return Response(
                serializers.ErrorSerializer(
                    {"error": "A review needs a chosen candidate or all_bad=true"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        # The references come back as the tokens the next-task endpoint
        # served; anything that resolves to no candidate is a bad request,
        # not a candidate that happens not to match.
        chosen_candidate_id = (
            resolve_candidate(chosen_token) if chosen_token is not None else None
        )
        presented_resolved = [
            resolve_candidate(v)
            for v in serializer.validated_data["presented_candidate_ids"]
        ]
        flagged_resolved = [
            resolve_candidate(v)
            for v in serializer.validated_data.get("flagged_candidate_ids") or []
        ]
        tied_resolved = [
            resolve_candidate(v)
            for v in serializer.validated_data.get("tied_candidate_ids") or []
        ]
        # Review insights: a list of up to MAX_POSITIONS references, or
        # nothing; any other shape is noted as dropped below, not refused.
        expanded_raw = serializer.validated_data.get("expanded_candidate_ids")
        expanded_usable = (
            isinstance(expanded_raw, list) and len(expanded_raw) <= MAX_POSITIONS
        )
        expanded_resolved = (
            [resolve_candidate(v) for v in expanded_raw] if expanded_usable else []
        )
        if (
            not all_bad and chosen_candidate_id is None
        ) or None in presented_resolved + flagged_resolved + tied_resolved:
            return Response(
                serializers.ErrorSerializer(
                    {"error": "Invalid candidate reference"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        # Deduplicate (order-preserving): a candidate was shown once per vote
        # event, and repeated ids would inflate presented counts downstream.
        presented_candidate_ids = list(
            dict.fromkeys(cid for cid in presented_resolved if cid is not None)
        )
        flagged_candidate_ids = list(
            dict.fromkeys(cid for cid in flagged_resolved if cid is not None)
        )
        tied_candidate_ids = list(
            dict.fromkeys(cid for cid in tied_resolved if cid is not None)
        )
        # Review insights, never a reason to refuse the vote: a reference
        # that names no presented draft is left out, and noted under the
        # review signals' "dropped" below.
        expanded_candidate_ids = list(
            dict.fromkeys(
                cid
                for cid in expanded_resolved
                if cid is not None and cid in presented_candidate_ids
            )
        )
        expanded_dropped = (expanded_raw is not None and not expanded_usable) or len(
            expanded_candidate_ids
        ) < len(set(expanded_resolved))

        # Validate task exists and is in valid state
        try:
            task = ChooserTask.objects.get(id=task_id)
        except ChooserTask.DoesNotExist:
            return Response(
                serializers.ErrorSerializer({"error": "Task not found"}).data,
                status=status.HTTP_404_NOT_FOUND,
            )

        # A settled task (chooser_settlement) is no longer served, but a
        # judge it was served to before it settled may still be reading it;
        # their vote is taken like any other.
        settled = task.status == "EXHAUSTED" and bool(task.settled_reason)
        if task.status not in ["READY", "IN_USE"] and not settled:
            return Response(
                serializers.ErrorSerializer(
                    {"error": "Task is not available for voting"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # An all-bad review has no pick to validate; every other review's
        # chosen candidate must belong to this task.
        chosen_candidate: Optional[ChooserCandidate] = None
        if chosen_candidate_id is not None:
            try:
                chosen_candidate = ChooserCandidate.objects.get(
                    id=chosen_candidate_id, task=task
                )
            except ChooserCandidate.DoesNotExist:
                return Response(
                    serializers.ErrorSerializer(
                        {"error": "Invalid candidate for this task"}
                    ).data,
                    status=status.HTTP_400_BAD_REQUEST,
                )

        # Check if this judge has already voted on this task, in this
        # session or (signed in, or with no session) another
        if ChooserVote.objects.filter(judged, task=task).exists():
            return Response(
                serializers.ErrorSerializer(
                    {"error": "You have already voted on this task"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        if (
            chosen_candidate_id is not None
            and chosen_candidate_id not in presented_candidate_ids
        ):
            return Response(
                serializers.ErrorSerializer(
                    {"error": "Chosen candidate was not in the presented candidates"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # One draft on screen is no comparison: the page never offers a vote
        # then, so a request that claims one came from somewhere else.
        if len(presented_candidate_ids) < 2:
            return Response(
                serializers.ErrorSerializer(
                    {"error": "A vote needs at least two presented candidates"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # A flag says "this one made things up"; it cannot also be the pick,
        # and it must be one of the drafts the voter actually saw.
        if (
            chosen_candidate_id is not None
            and chosen_candidate_id in flagged_candidate_ids
        ):
            return Response(
                serializers.ErrorSerializer(
                    {"error": "The chosen candidate cannot also be flagged"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        if any(cid not in presented_candidate_ids for cid in flagged_candidate_ids):
            return Response(
                serializers.ErrorSerializer(
                    {
                        "error": "Flagged candidates must be among the presented candidates"
                    }
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # A tie names the drafts the voter found equally best: two or more,
        # all shown, none flagged, and the chosen one among them (it stands
        # for the tie wherever one pick is read). Counted in display order.
        if tied_candidate_ids:
            tie_error = None
            if len(tied_candidate_ids) < 2:
                tie_error = "A tie needs at least two candidates"
            elif any(cid not in presented_candidate_ids for cid in tied_candidate_ids):
                tie_error = "Tied candidates must be among the presented candidates"
            elif any(cid in flagged_candidate_ids for cid in tied_candidate_ids):
                tie_error = "A flagged candidate cannot be tied for best"
            elif chosen_candidate_id not in tied_candidate_ids:
                tie_error = "The chosen candidate must be one of the tied candidates"
            if tie_error:
                return Response(
                    serializers.ErrorSerializer({"error": tie_error}).data,
                    status=status.HTTP_400_BAD_REQUEST,
                )
            tied_candidate_ids.sort(key=presented_candidate_ids.index)

        # Every presented id must be one of this task's active candidates,
        # the only ones the next-task endpoint serves: the usage dashboard
        # counts each as a presentation of its model, so an id from another
        # task, or a candidate taken out of rotation, could deflate that
        # model's win rate at will.
        task_candidate_ids = set(
            ChooserCandidate.objects.filter(task=task, is_active=True).values_list(
                "id", flat=True
            )
        )
        if any(cid not in task_candidate_ids for cid in presented_candidate_ids):
            return Response(
                serializers.ErrorSerializer(
                    {"error": "Presented candidates do not all belong to this task"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # A tie is stood for by its first draft shown, whichever of the tied
        # drafts the client named; every tied id is one of this task's
        # active candidates by now.
        if tied_candidate_ids and tied_candidate_ids[0] != chosen_candidate_id:
            chosen_candidate = ChooserCandidate.objects.get(
                id=tied_candidate_ids[0], task=task
            )

        active_raw = serializer.validated_data.get("active_ms")
        active_ms = self._clamp_active_ms(active_raw)
        review_signals = clean_review_signals(
            serializer.validated_data.get("review_signals")
        )
        dropped = [
            name
            for name, was_dropped in (
                ("active_ms", active_raw is not None and active_ms is None),
                ("expanded_candidate_ids", expanded_dropped),
            )
            if was_dropped
        ]
        if dropped:
            review_signals["dropped"] = [*review_signals.get("dropped", []), *dropped]
        user_agent = str(request.META.get("HTTP_USER_AGENT", ""))[
            : self.USER_AGENT_CHARS
        ]
        # A worker on a paid RentAHuman run (paid_reviews.py): the vote is
        # tagged with the run, and the answer says how far along it is.
        paid_run = paid_reviews.session_for(request)

        # One vote per session, and per signed-in user, is held by the
        # database too, for two votes racing from two sessions; atomic, so a
        # refused insert leaves the request's transaction usable.
        try:
            with transaction.atomic():
                vote = ChooserVote.objects.create(
                    task=task,
                    chosen_candidate=chosen_candidate,
                    presented_candidate_ids=presented_candidate_ids,
                    flagged_candidate_ids=flagged_candidate_ids,
                    tied_candidate_ids=tied_candidate_ids,
                    all_bad=all_bad,
                    rationale=serializer.validated_data["rationale"],
                    served_at=self._served_at(request, task.id),
                    active_ms=active_ms,
                    expanded_candidate_ids=expanded_candidate_ids,
                    review_signals=review_signals,
                    user_agent=user_agent,
                    paid_review=paid_run,
                    **self._network_details(request),
                    **voter,
                )
        except IntegrityError:
            return Response(
                serializers.ErrorSerializer(
                    {"error": "You have already voted on this task"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # A judge who skipped the case and has now voted on it reviewed it:
        # mark the skip superseded, matched as the vote's judge is
        # (_judged_by, the address included for a request without a
        # session), so settling never counts them as both a reviewer and a
        # skipper. Kept, not deleted: the staff participation counts read it.
        ChooserSkip.objects.filter(judged, task=task).update(superseded=True)
        self._settle(task.id)

        response_data = {
            "success": True,
            "message": "Vote recorded successfully",
            "vote_id": vote.id,
        }
        if voter["user"] is not None:
            response_data["review_count"] = ChooserVote.objects.filter(
                user=voter["user"]
            ).count()
        if paid_run is not None:
            response_data["paid_review"] = paid_reviews.progress(
                paid_run, last_vote=vote
            )
        return Response(
            serializers.ChooserVoteResponseSerializer(response_data).data,
            status=status.HTTP_200_OK,
        )

    @extend_schema(
        request=serializers.ChooserSkipRequestSerializer,
        responses={
            200: serializers.ChooserSkipResponseSerializer,
            400: serializers.ErrorSerializer,
            404: serializers.ErrorSerializer,
        },
    )
    @action(detail=False, methods=["post"])
    def skip(self, request: Request) -> Response:
        """
        Mark a chooser task as skipped for the current session so it will not be presented again.

        Validates the request payload and session, ensures the task exists, prevents skipping if the session has already voted on the task, and records the skip idempotently.

        Returns:
            Response: HTTP 200 with a success message when the task is skipped; HTTP 400 with error details for invalid input or if the task was already voted on; HTTP 404 if the task does not exist.
        """
        serializer = serializers.ChooserSkipRequestSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(
                serializers.ErrorSerializer({"error": str(serializer.errors)}).data,
                status=status.HTTP_400_BAD_REQUEST,
            )
        denied = self._captcha_gate(request)
        if denied is not None:
            return denied

        voter = self._voter(request)
        task_id = serializer.validated_data["task_id"]

        # Validate task exists
        try:
            task = ChooserTask.objects.get(id=task_id)
        except ChooserTask.DoesNotExist:
            return Response(
                serializers.ErrorSerializer({"error": "Task not found"}).data,
                status=status.HTTP_404_NOT_FOUND,
            )

        judged = self._judged_by(request, voter)
        # Check if already voted on this task (can't skip if already voted)
        if ChooserVote.objects.filter(judged, task=task).exists():
            return Response(
                serializers.ErrorSerializer(
                    {"error": "You have already voted on this task"}
                ).data,
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Create the skip record, or ignore it if this judge already skipped
        # the task in any session (one skip per user is also held by the
        # database, for two skips racing from two of their sessions).
        # Only a skip of a case this session was served counts toward
        # settling it (ChooserSkip.served_at); any skip still hides the case
        # from this judge.
        if not ChooserSkip.objects.filter(judged, task=task).exists():
            served_at = self._served_at(request, task.id)
            try:
                ChooserSkip.objects.get_or_create(
                    task=task,
                    session_key=voter["session_key"],
                    defaults={
                        "user": voter["user"],
                        "client_key": voter["client_key"],
                        "served_at": served_at,
                    },
                )
            except IntegrityError:
                pass
            else:
                if served_at is not None:
                    self._settle(task.id)

        return Response(
            serializers.ChooserSkipResponseSerializer(
                {
                    "success": True,
                    "message": "Task skipped successfully",
                }
            ).data,
            status=status.HTTP_200_OK,
        )
