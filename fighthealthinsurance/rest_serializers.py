from typing import List, Optional

from django import forms
from django.urls import reverse
from django.utils import timezone

from drf_braces.serializers.form_serializer import FormSerializer
from drf_spectacular.utils import extend_schema_field
from loguru import logger
from rest_framework import serializers

from fhi_users.auth import rest_serializers as auth_serializers
from fighthealthinsurance import forms as core_forms
from fighthealthinsurance.ml import denial_triage
from fighthealthinsurance.models import (
    Appeal,
    AppealAttachment,
    AppealOutcome,
    ChatType,
    Denial,
    InterestedProfessional,
    OngoingChat,
    PriorAuthRequest,
    ProposedAppeal,
    ProposedPriorAuth,
    PubMedMiniArticle,
)

# Import common serializers
from fighthealthinsurance.serializers.common import (
    AbsoluteStatisticsSerializer,
    ActorHealthStatusSerializer,
    ErrorSerializer,
    LiveModelsStatusSerializer,
    NextStepInfoSerializableSerializer,
    NotPaidErrorSerializer,
    SearchResultSerializer,
    StatisticsSerializer,
    StatusResponseSerializer,
    SuccessSerializer,
)

# Import common field types from serializers package
from fighthealthinsurance.serializers.fields import (
    DenialTypesListField,
    DenialTypesSerializer,
    DictionaryListField,
    DictionaryStringField,
    StringListField,
)
from fighthealthinsurance.utils import is_valid_denial_id
from fighthealthinsurance.chat.chat_persistence import visible_history

# Legacy alias for backwards compatibility (typo in original name)
NextStepInfoSerizableSerializer = NextStepInfoSerializableSerializer


class ChooseAppealRequestSerializer(serializers.Serializer):
    """Serializer for choosing between generated and edited appeal text."""

    generated_appeal_text = serializers.CharField()
    editted_appeal_text = serializers.CharField()
    denial_id = serializers.CharField()

    def validate_denial_id(self, value: str) -> str:
        if not is_valid_denial_id(value):
            raise serializers.ValidationError("Invalid denial_id format")
        return value


class DenialResponseInfoSerializer(serializers.Serializer):
    """Serializer for denial creation/update response with extracted information."""

    selected_denial_type = DenialTypesListField()
    all_denial_types = DenialTypesListField()
    denial_id = serializers.CharField()
    appeal_id = serializers.IntegerField(required=False)
    your_state = serializers.CharField(required=False)
    procedure = serializers.CharField()
    diagnosis = serializers.CharField()
    semi_sekret = serializers.CharField()
    fax_number = serializers.CharField(required=False)
    date_of_service = serializers.CharField(required=False)

    def validate_denial_id(self, value: str) -> str:
        if not is_valid_denial_id(value):
            raise serializers.ValidationError("Invalid denial_id format in response")
        return value

    plan_id = serializers.CharField(required=False)
    claim_id = serializers.CharField(required=False)
    insurance_company = serializers.CharField(required=False)
    date_of_service = serializers.CharField(required=False)


# Form Serializers
class HealthHistoryFormSerializer(FormSerializer):
    """Serializer for patient health history form data.

    The two consent flags need "absent" and "false" to mean different things.
    They have to stay on the form, because drf_braces builds this serializer
    from it and strips anything the form does not declare, and taking them off
    stopped the API revoking a consent it was explicitly told to revoke while
    still answering 201. But a form BooleanField cleans a missing value to
    False, which update_denial reads as a decision, so leaving it at that would
    make every caller who says nothing revoke both.

    Redeclaring the fields here does not help: drf_braces regenerates them from
    the form. So the keys the caller did not actually send are dropped after
    validation, which is the only place the distinction still exists.
    """

    CALLER_MUST_ASK_FOR = (
        "health_history_anonymized",
        "include_provided_health_history_in_appeal",
        # An omitted BooleanField cleans to False, and the update persists
        # what it is given, so without this an API caller who never mentions
        # consent revokes it. Sending False explicitly still revokes it,
        # which is the point of the distinction.
        "health_history_consent",
    )

    class Meta(object):
        form = core_forms.HealthHistory

    def validate(self, attrs):
        attrs = super().validate(attrs)
        sent = self.initial_data if isinstance(self.initial_data, dict) else {}
        for name in self.CALLER_MUST_ASK_FOR:
            if name not in sent:
                attrs.pop(name, None)
        return attrs


class ShareAppealFormSerializer(FormSerializer):
    """Serializer for sharing an appeal with another user."""

    class Meta(object):
        form = core_forms.ShareAppealForm


class ChooseAppealFormSerializer(FormSerializer):
    """Serializer for selecting final appeal text."""

    class Meta(object):
        form = core_forms.ChooseAppealForm


class DenialFormSerializer(FormSerializer):
    """Serializer for creating or updating denial records from professional form."""

    # Only used during updates
    denial_id = serializers.IntegerField(required=False)

    class Meta(object):
        form = core_forms.ProDenialForm
        exclude = ("plan_documents",)


class PostInferedFormSerializer(FormSerializer):
    """
    Confirm the details we inferred about the denial.
    """

    class Meta(object):
        form = core_forms.ProPostInferedForm


class FollowUpFormSerializer(FormSerializer):
    """Serializer for recording appeal follow-up outcomes."""

    class Meta(object):
        form = core_forms.FollowUpForm
        exclude = ("followup_documents",)
        field_mapping = {forms.UUIDField: serializers.CharField}


class QAResponsesSerializer(serializers.Serializer):
    """Serializer for question-and-answer responses related to a denial."""

    denial_id = serializers.CharField()
    qa = serializers.DictField(child=serializers.CharField())

    def validate_denial_id(self, value: str) -> str:
        if not is_valid_denial_id(value):
            raise serializers.ValidationError("Invalid denial_id format")
        return value


# Model serializers


class ProposedAppealSerializer(serializers.ModelSerializer):
    """Serializer for ML-generated proposed appeal text."""

    class Meta:
        model = ProposedAppeal


class AppealListRequestSerializer(serializers.Serializer):
    """Serializer for appeal list filtering and pagination parameters."""

    status_filter = serializers.ChoiceField(
        choices=[
            "pending",
            "submitted",
            "overdue",
            "denied",
            "approved",
            "in_progress",
            "all",
        ],
        required=False,
    )
    insurance_company_filter = serializers.CharField(required=False)
    procedure_filter = serializers.CharField(required=False)
    provider_filter = serializers.CharField(required=False)
    patient_filter = serializers.CharField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    page = serializers.IntegerField(min_value=1, required=False, default=1)
    page_size = serializers.IntegerField(min_value=1, required=False, default=10)


class AppealSummarySerializer(serializers.ModelSerializer):
    """Serializer for appeal list view with summary information."""

    chat_id = serializers.IntegerField(source="chat.id", read_only=True)
    status = serializers.SerializerMethodField()
    professional_name = serializers.SerializerMethodField()
    patient_name = serializers.SerializerMethodField()
    denial_reason = serializers.SerializerMethodField()
    insurance_company = serializers.SerializerMethodField()

    class Meta:
        model = Appeal
        fields = [
            "id",
            "uuid",
            "status",
            "response_text",
            "response_date",
            "outcome",
            "pending",
            "professional_name",
            "patient_name",
            "insurance_company",
            "denial_reason",
            "creation_date",
            "mod_date",
            "chat_id",
        ]

    @extend_schema_field(serializers.CharField)
    def get_status(self, obj: Appeal) -> str:
        if obj.pending_patient:
            return "pending patient"
        elif obj.pending_professional:
            return "pending professional"
        elif obj.sent:
            return "sent"
        else:
            return "unknown"

    @extend_schema_field(serializers.CharField)
    def get_insurance_company(self, obj: Appeal) -> Optional[str]:
        return obj.for_denial.insurance_company if obj.for_denial else None

    @extend_schema_field(serializers.CharField)
    def get_professional_name(self, obj: Appeal) -> Optional[str]:
        if obj.primary_professional:
            return obj.primary_professional.get_display_name()
        elif obj.creating_professional:
            return obj.creating_professional.get_display_name()
        else:
            return None

    @extend_schema_field(serializers.CharField)
    def get_patient_name(self, obj: Appeal) -> Optional[str]:
        if obj.patient_user:
            return obj.patient_user.get_combined_name()
        return None

    @extend_schema_field(serializers.CharField)
    def get_denial_reason(self, obj: Appeal) -> Optional[str]:
        denial_types: Optional[List[str]] = (
            [x.name for x in obj.for_denial.denial_type.all()]
            if obj.for_denial
            else None
        )
        return ", ".join(denial_types) if denial_types else None


class DenialTriageSerializer(serializers.Serializer):
    """The letter's triage (ml/denial_triage.py), as far as it may be read:
    current values only, each with the model's confidence, and the deadline
    only under the rule a patient is shown it by."""

    category = serializers.CharField(allow_null=True)
    category_confidence = serializers.FloatField(allow_null=True)
    regulation = serializers.CharField(allow_null=True)
    regulation_confidence = serializers.FloatField(allow_null=True)
    pre_service = serializers.FloatField(allow_null=True)
    urgent = serializers.FloatField(allow_null=True)
    appeal_deadline = serializers.DateField(allow_null=True)


class DenialModelSerializer(serializers.ModelSerializer):
    """Full model serializer for Denial records.

    The raw triage columns are left out: they outlive the letter they were
    computed from, and a deadline is only fit to read when it is confident,
    current and still ahead. ``triage`` carries what may be read instead.
    """

    triage = serializers.SerializerMethodField()

    class Meta:
        model = Denial
        # person_counted is staff-page bookkeeping (lifetime_counters), not
        # denial data; the normalized columns are keys for the staff charts,
        # as of the last backfill (denied_item_normalization); the triage
        # columns are served through ``triage``.
        exclude: list[str] = [
            "person_counted",
            "normalized_procedure",
            "normalized_diagnosis",
            *denial_triage.TRIAGE_COLUMNS,
        ]

    @extend_schema_field(DenialTriageSerializer(allow_null=True))
    def get_triage(self, obj: Denial) -> Optional[dict]:
        if not denial_triage.usable(obj):
            return None
        deadline = (
            denial_triage.deadline_to_show(obj, timezone.localdate())
            if denial_triage.deadline_show_enabled()
            else None
        )
        return {
            "category": obj.triage_category,
            "category_confidence": obj.triage_category_confidence,
            "regulation": obj.triage_regulation,
            "regulation_confidence": obj.triage_regulation_confidence,
            "pre_service": obj.triage_pre_service,
            "urgent": obj.triage_urgent,
            "appeal_deadline": deadline.isoformat() if deadline else None,
        }


class AppealDetailSerializer(serializers.ModelSerializer):
    """Serializer for individual appeal detail view with computed fields."""

    chat_id = serializers.IntegerField(source="chat.id", read_only=True)
    appeal_pdf_url = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    professional_name = serializers.SerializerMethodField()
    patient_name = serializers.SerializerMethodField()
    denial_reason = serializers.SerializerMethodField()
    insurance_company = serializers.SerializerMethodField()

    class Meta:
        model = Appeal
        fields = [
            "id",
            "uuid",
            "status",
            "response_text",
            "response_date",
            "outcome",
            "appeal_text",
            "pending",
            "professional_name",
            "patient_name",
            "insurance_company",
            "denial_reason",
            "creation_date",
            "mod_date",
            "appeal_pdf_url",
            "chat_id",
        ]

    @extend_schema_field(serializers.CharField)
    def get_status(self, obj: Appeal) -> str:
        if obj.pending_patient:
            return "pending patient"
        elif obj.pending_professional:
            return "pending professional"
        elif obj.sent:
            return "sent"
        else:
            return "unknown"

    @extend_schema_field(serializers.CharField)
    def get_appeal_pdf_url(self, obj: Appeal) -> Optional[str]:
        if obj.document_enc:
            return reverse("appeal_file_view", kwargs={"appeal_uuid": obj.uuid})
        return None

    @extend_schema_field(serializers.CharField)
    def get_insurance_company(self, obj: Appeal) -> Optional[str]:
        return obj.for_denial.insurance_company if obj.for_denial else None

    @extend_schema_field(serializers.CharField)
    def get_professional_name(self, obj: Appeal) -> Optional[str]:
        if obj.primary_professional:
            return obj.primary_professional.get_display_name()
        elif obj.creating_professional:
            return obj.creating_professional.get_display_name()
        else:
            return None

    @extend_schema_field(serializers.CharField)
    def get_patient_name(self, obj: Appeal) -> Optional[str]:
        if obj.patient_user:
            return obj.patient_user.get_combined_name()
        return None

    @extend_schema_field(serializers.CharField)
    def get_denial_reason(self, obj: Appeal) -> Optional[str]:
        denial_types: Optional[List[str]] = (
            [x.name for x in obj.for_denial.denial_type.all()]
            if obj.for_denial
            else None
        )
        return ", ".join(denial_types) if denial_types else None


class NotifyPatientRequestSerializer(serializers.Serializer):
    """Serializer for patient notification requests."""

    # We either notify by patient id or appeal id and resolve to the patient
    id = serializers.IntegerField(required=False)
    include_provider = serializers.BooleanField(default=False)
    professional_to_finish = serializers.BooleanField(default=True)


class AppealFullSerializer(serializers.ModelSerializer):
    """Full appeal serializer including related denial, domain, and user data."""

    chat_id = serializers.IntegerField(source="chat.id", read_only=True)
    appeal_pdf_url = serializers.SerializerMethodField()
    denial = serializers.SerializerMethodField()
    in_userdomain = serializers.SerializerMethodField()
    primary_professional = serializers.SerializerMethodField()
    patient = serializers.SerializerMethodField()

    class Meta:
        model = Appeal
        exclude: list[str] = []

    @extend_schema_field(serializers.CharField(allow_null=True))
    def get_appeal_pdf_url(self, obj: Appeal) -> Optional[str]:
        if obj.document_enc:
            return reverse("appeal_file_view", kwargs={"appeal_uuid": obj.uuid})
        return None

    @extend_schema_field(DenialModelSerializer(allow_null=True))
    def get_denial(self, obj: Appeal):
        if obj.for_denial:
            return DenialModelSerializer(obj.for_denial).data
        return None  # type: ignore

    @extend_schema_field(auth_serializers.UserDomainSerializer(allow_null=True))
    def get_in_userdomain(self, obj: Appeal):
        if obj.domain:
            return auth_serializers.UserDomainSerializer(obj.domain).data  # type: ignore
        return None  # type: ignore

    @extend_schema_field(auth_serializers.FullProfessionalSerializer(allow_null=True))
    def get_primary_professional(self, obj: Appeal):
        if obj.primary_professional:
            ser_data = auth_serializers.FullProfessionalSerializer(
                obj.primary_professional
            ).data
            return ser_data
        if obj.creating_professional:
            ser_data = auth_serializers.FullProfessionalSerializer(
                obj.creating_professional
            ).data
            return ser_data
        return None

    @extend_schema_field(auth_serializers.PatientUserSerializer(allow_null=True))
    def get_patient(self, obj: Appeal):
        if obj.patient_user:
            ser_data = auth_serializers.PatientUserSerializer(obj.patient_user).data
            return ser_data
        return None


class AssembleAppealRequestSerializer(serializers.Serializer):
    """Serializer for assembling a final appeal document from components."""

    denial_uuid = serializers.CharField(required=False, allow_blank=True)
    denial_id = serializers.CharField(required=False, allow_blank=True)
    completed_appeal_text = serializers.CharField(required=True)
    # Optional id of the ProposedAppeal draft the text was built from (the id
    # on its streaming frame), so the pick keeps its model attribution even
    # after edits. See common_view_logic.record_professional_pick.
    proposed_appeal_id = serializers.IntegerField(required=False, allow_null=True)
    insurance_company = serializers.CharField(required=False, allow_blank=True)
    fax_phone = serializers.CharField(required=False, allow_blank=True)
    pubmed_articles_to_include = serializers.ListField(
        child=serializers.CharField(required=False, allow_blank=True),
        required=False,
    )
    include_provided_health_history = serializers.BooleanField(
        required=False, allow_null=True
    )

    def validate(self, attrs):
        denial_id = attrs.get("denial_id")
        denial_uuid = attrs.get("denial_uuid")
        if denial_id and not is_valid_denial_id(denial_id):
            raise serializers.ValidationError({"denial_id": "Invalid denial_id format"})
        if not denial_id and not denial_uuid:
            raise serializers.ValidationError(
                "One of denial_id or denial_uuid must be provided"
            )
        return attrs


class AssembleAppealResponseSerializer(serializers.Serializer):
    """Response serializer for appeal assembly containing the created appeal ID."""

    appeal_id = serializers.IntegerField(required=True)
    status = serializers.CharField(required=False)
    message = serializers.CharField(required=False)


class EmailVerifierSerializer(serializers.Serializer):
    """Serializer for email verification tokens."""

    email = serializers.EmailField()
    token = serializers.CharField()
    user_id = serializers.IntegerField()


class InterestedProfessionalSerializer(serializers.ModelSerializer):
    """Serializer for Fight Paperwork professional-interest lead submissions.

    Exposes the same lead fields collected by the web /pro_version interest
    form. Internal fields (paid/clicked_for_paid/signup_date/mod_date/
    thankyou_email_sent) are set server-side and are not client-writable.
    """

    class Meta:
        model = InterestedProfessional
        fields = [
            "email",
            "name",
            "business_name",
            "phone_number",
            "address",
            "comments",
            "most_common_denial",
            "job_title_or_provider_type",
        ]


class SendToUserSerializer(serializers.Serializer):
    """Serializer for sending a draft appeal to a user for completion."""

    appeal_id = serializers.IntegerField()
    professional_final_review = serializers.BooleanField()


class SendFax(serializers.Serializer):
    """Serializer for fax transmission requests."""

    appeal_id = serializers.IntegerField(required=True)
    fax_number = serializers.CharField(required=False)
    include_cover = serializers.BooleanField(required=False, default=True)


class InviteProviderSerializer(serializers.Serializer):
    """Serializer for inviting a provider to collaborate on an appeal."""

    professional_id = serializers.IntegerField(required=False)
    email = serializers.EmailField(required=False)
    appeal_id = serializers.IntegerField(required=True)

    def validate(self, data: dict) -> dict:
        if not data.get("professional_id") and not data.get("email"):
            raise serializers.ValidationError(
                "Either professional_id or email must be provided."
            )
        return data


class AppealAttachmentSerializer(serializers.ModelSerializer):
    """Serializer for appeal file attachment metadata."""

    class Meta:
        model = AppealAttachment
        fields = ["id", "filename", "mime_type", "created_at"]


#: The largest attachment accepted, like a plan document; downloads decrypt it whole in memory.
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024


class AppealAttachmentUploadSerializer(serializers.Serializer):
    """Serializer for uploading a file attachment to an appeal."""

    appeal_id = serializers.IntegerField()
    file = serializers.FileField()

    def validate_file(self, value):  # type: ignore[no-untyped-def]
        from django import forms

        from fighthealthinsurance import upload_limits

        if value.size > MAX_ATTACHMENT_BYTES:
            raise serializers.ValidationError(
                f"Attachments can be at most {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB."
            )
        try:
            upload_limits.validate_attachment(value, max_bytes=MAX_ATTACHMENT_BYTES)
        except forms.ValidationError as error:
            raise serializers.ValidationError(error.messages)
        value.name = upload_limits.safe_filename(value.name)
        return value


class PubMedMiniArticleSerializer(serializers.ModelSerializer):
    """Serializer for PubMed article summary data."""

    class Meta:
        model = PubMedMiniArticle
        fields = ["pmid", "title", "abstract", "article_url", "created"]


class GetCandidateArticlesSerializer(serializers.Serializer):
    """Serializer for requesting candidate PubMed articles for a denial."""

    denial_id = serializers.IntegerField(required=True)


class SelectContextArticlesSerializer(serializers.Serializer):
    """Serializer for selecting PubMed articles to include in denial context."""

    denial_id = serializers.IntegerField(required=True)
    pmids = serializers.ListField(child=serializers.CharField(), required=True)


class RecordAppealOutcomeSerializer(serializers.Serializer):
    """The insurer's answer to an appeal, as a professional records it."""

    appeal_id = serializers.IntegerField(required=True)
    outcome = serializers.ChoiceField(
        choices=[(o.value, o.label) for o in AppealOutcome.decided()]
    )
    # When the insurer answered. Defaults to the appeal's stored response
    # date, else today, so the appeal counts in the success rate's
    # denominator (appeals with a response date).
    response_date = serializers.DateField(required=False, allow_null=True)

    def validate_response_date(self, value):
        if value is not None and value > timezone.localdate():
            raise serializers.ValidationError("The response date is in the future.")
        return value


class SelectAppealArticlesSerializer(serializers.Serializer):
    """Serializer for selecting PubMed articles to include in an appeal fax."""

    appeal_id = serializers.IntegerField(required=True)
    pmids = serializers.ListField(child=serializers.CharField(), required=True)


# Prior Authorization Serializers
class PriorAuthCreateSerializer(serializers.Serializer):
    """Serializer for creating a new prior authorization request."""

    diagnosis = serializers.CharField(required=True)
    treatment = serializers.CharField(required=True)
    insurance_company = serializers.CharField(required=False, allow_blank=True)
    mode = serializers.ChoiceField(choices=["guided", "raw"], default="guided")
    patient_health_history = serializers.CharField(required=False, allow_blank=True)
    patient_name = serializers.CharField(required=False, allow_blank=True)
    plan_id = serializers.CharField(required=False, allow_blank=True)
    creator_professional_user_id = serializers.IntegerField(required=False)
    created_for_professional_user_id = serializers.IntegerField(required=False)
    urgent = serializers.BooleanField(required=False, default=False)
    member_id = serializers.CharField(required=False, allow_blank=True)
    patient_dob = serializers.DateField(required=False)
    proposal_type = serializers.ChoiceField(
        choices=["letter", "case_note"], default="letter"
    )


class PriorAuthAnswersSerializer(serializers.Serializer):
    """Serializer for submitting answers to prior authorization questions."""

    token = serializers.CharField(required=True)
    answers = DictionaryStringField()


class PriorAuthSelectSerializer(serializers.Serializer):
    """Serializer for selecting a proposed prior authorization."""

    token = serializers.CharField(required=True)
    proposed_id = serializers.CharField(required=True)
    user_text = serializers.CharField(required=False, allow_blank=True)


class ProposedPriorAuthSerializer(serializers.ModelSerializer):
    """Serializer for proposed prior authorizations."""

    class Meta:
        model = ProposedPriorAuth
        fields = ["proposed_id", "text", "created_at", "selected"]


class PriorAuthRequestSerializer(serializers.ModelSerializer):
    """Serializer for prior authorization requests."""

    chat_id = serializers.IntegerField(source="chat.id", read_only=True)
    professional_name = serializers.SerializerMethodField()
    questions = serializers.SerializerMethodField()
    proposals = ProposedPriorAuthSerializer(many=True, read_only=True)

    class Meta:
        model = PriorAuthRequest
        fields = [
            "id",
            "professional_name",
            "diagnosis",
            "treatment",
            "insurance_company",
            "patient_health_history",
            "patient_name",
            "plan_id",
            "status",
            "token",
            "questions",
            "answers",
            "created_at",
            "updated_at",
            "proposals",
            "chat_id",
        ]
        read_only_fields = ["id", "token", "status", "created_at", "updated_at"]

    @extend_schema_field(DictionaryStringField)
    def get_questions(self, obj):
        """Format questions for display."""
        if not obj.questions:
            return {}
        try:
            questions = {}
            for k, v in obj.questions:
                questions[k] = v
            return questions
        except Exception as e:
            logger.opt(exception=True).debug(f"Error serializing questions: {e}")
            return {}

    @extend_schema_field(serializers.CharField())
    def get_professional_name(self, obj):
        """Get the name of the professional user."""
        if obj.created_for_professional_user:
            return obj.created_for_professional_user.get_display_name()
        elif obj.creator_professional_user:
            return obj.creator_professional_user.get_display_name()
        return None


class PriorAuthDetailSerializer(PriorAuthRequestSerializer):
    """Detailed serializer for prior authorization requests."""

    domain_info = serializers.SerializerMethodField()
    creator_professional = serializers.SerializerMethodField()
    created_for_professional = serializers.SerializerMethodField()

    class Meta(PriorAuthRequestSerializer.Meta):
        # Include all fields from the parent serializer plus the new fields
        fields = PriorAuthRequestSerializer.Meta.fields + [
            "domain_info",
            "creator_professional",
            "created_for_professional",
            "mode",
            "text",
            "urgent",
            "chat_id",
        ]

    @extend_schema_field(serializers.DictField())
    def get_domain_info(self, obj):
        """Get information about the domain."""
        if obj.domain:
            return {
                "id": obj.domain.id,
                "name": obj.domain.name,
                "display_name": obj.domain.display_name,
                "business_name": obj.domain.business_name,
            }
        return None

    @extend_schema_field(serializers.DictField())
    def get_creator_professional(self, obj):
        """Get detailed information about the creator professional user."""
        if obj.creator_professional_user:
            return {
                "id": obj.creator_professional_user.id,
                "name": obj.creator_professional_user.get_display_name(),
                "npi_number": obj.creator_professional_user.npi_number,
                "email": (
                    obj.creator_professional_user.user.email
                    if obj.creator_professional_user.user
                    else None
                ),
            }
        return None

    @extend_schema_field(serializers.DictField())
    def get_created_for_professional(self, obj):
        """Get detailed information about the professional user the request was created for."""
        if obj.created_for_professional_user:
            return {
                "id": obj.created_for_professional_user.id,
                "name": obj.created_for_professional_user.get_display_name(),
                "npi_number": obj.created_for_professional_user.npi_number,
                "email": (
                    obj.created_for_professional_user.user.email
                    if obj.created_for_professional_user.user
                    else None
                ),
            }
        return None


# Ongoing Chat Serializers
class OngoingChatMessageSerializer(serializers.Serializer):
    """Serializer for individual chat messages."""

    role = serializers.CharField()
    content = serializers.CharField()
    timestamp = serializers.DateTimeField(required=False)


class OngoingChatSerializer(serializers.ModelSerializer):
    """Serializer for ongoing chats."""

    messages = serializers.SerializerMethodField()
    professional_name = serializers.SerializerMethodField()
    user_name = serializers.SerializerMethodField()
    appeals = serializers.SerializerMethodField()
    prior_auths = serializers.SerializerMethodField()

    class Meta:
        model = OngoingChat
        fields = [
            "id",
            "professional_name",
            "user_name",
            "messages",
            "created_at",
            "updated_at",
            "appeals",
            "prior_auths",
            "is_patient",
            "chat_type",
            "denied_item",
            "denied_reason",
        ]

    read_only_fields = [
        "id",
        "created_at",
        "updated_at",
        "denied_item",
        "denied_reason",
    ]

    @extend_schema_field(serializers.ListField(child=serializers.IntegerField()))
    def get_appeals(self, obj):
        return list(obj.appeals.values_list("id", flat=True))

    @extend_schema_field(serializers.ListField(child=serializers.CharField()))
    def get_prior_auths(self, obj):
        return list(obj.prior_auths.values_list("id", flat=True))

    @extend_schema_field(OngoingChatMessageSerializer(many=True))
    def get_messages(self, obj):
        """Get formatted chat messages.

        LLM-context-only notes (stored with role=user so the model sees them,
        but never typed by anyone) are filtered out, the same as in WebSocket
        replay -- otherwise the two views of one chat disagree and this one
        attributes system text to the user.
        """
        if not obj.chat_history:
            return []
        return visible_history(obj.chat_history)

    @extend_schema_field(serializers.CharField())
    def get_professional_name(self, obj):
        """Get the name of the professional user, if applicable."""
        if obj.professional_user:
            return obj.professional_user.get_display_name()
        return None

    @extend_schema_field(serializers.CharField())
    def get_user_name(self, obj):
        """Get the name of the user (professional or patient)."""
        if obj.chat_type == ChatType.PATIENT and obj.user:
            return obj.user.email
        elif obj.professional_user:
            return obj.professional_user.get_display_name()
        return None


class ChatMessageRequestSerializer(serializers.Serializer):
    """Serializer for sending a new chat message."""

    chat_id = serializers.CharField(required=False, allow_null=True)
    message = serializers.CharField(required=True)
    iterate_on_appeal = serializers.UUIDField(required=False, allow_null=True)
    iterate_on_prior_auth = serializers.UUIDField(required=False, allow_null=True)
    is_patient = serializers.BooleanField(required=False, default=False)


class ExtractPatientFieldsSerializer(serializers.Serializer):
    """Serializer for extracting patient fields from text."""

    text = serializers.CharField(required=True)


class ExtractPatientFieldsResponseSerializer(serializers.Serializer):
    """Serializer for patient field extraction response."""

    patient_name = serializers.CharField(required=False, allow_blank=True, default="")
    member_id = serializers.CharField(required=False, allow_blank=True, default="")
    dob = serializers.DateField(required=False, allow_null=True)
    plan_id = serializers.CharField(required=False, allow_blank=True, default="")
    insurance_company = serializers.CharField(
        required=False, allow_blank=True, default=""
    )
    # Per-field confidence notes, e.g. {"patient_name": "high", "dob": "low"}.
    # The dict has one entry per expected field; the choices enforce that
    # only "high" | "medium" | "low" can leak to clients.
    confidence_notes = serializers.DictField(
        child=serializers.ChoiceField(choices=["high", "medium", "low"]),
        required=False,
        default=dict,
    )


# Chooser Serializers
class ChooserCandidateSerializer(serializers.Serializer):
    """Serializer for individual chooser candidates.

    Blind on purpose: no model name, no synthesized flag, no metadata. The
    voter is comparing drafts, and a vote that could see the author would
    rank the brand as much as the letter. The authorship is joined back in
    from the database when the votes are counted.
    """

    # An opaque token (chooser_tokens.candidate_token), not the row id, and
    # no candidate_index: both run in generation order (internal model
    # first, synthesized last) and would give the author away.
    id = serializers.CharField(read_only=True)
    kind = serializers.CharField()
    content = serializers.CharField()
    # A chat draft's lookups (chooser_chat_tools.ToolCallRecord.as_dict):
    # the tool, what it was asked and what it found, so the voter can check
    # the reply against it. Nothing about the author: which tool a draft
    # reached for is part of the answer being judged. The combined draft
    # carries the lookups of the drafts it merged, served like any other's
    # (chooser_tasks.served_tool_calls).
    tool_calls = serializers.ListField(
        child=serializers.DictField(), required=False, default=list
    )


class PaidReviewProgressSerializer(serializers.Serializer):
    """A paid RentAHuman run's progress (paid_reviews.progress): reviews
    counted of those required, the completion code once earned, and after
    a vote, whether it counted and if not why."""

    counted = serializers.IntegerField(min_value=0)
    required = serializers.IntegerField(min_value=0)
    completion_code = serializers.CharField(allow_blank=True)
    min_seconds = serializers.IntegerField(required=False, min_value=0)
    last_vote_counted = serializers.BooleanField(required=False)
    note = serializers.CharField(required=False, allow_blank=True)


class ChooserTaskSerializer(serializers.Serializer):
    """Serializer for chooser tasks returned by next endpoints."""

    task_id = serializers.IntegerField()
    task_type = serializers.CharField()
    task_context = serializers.JSONField(required=False, allow_null=True)
    candidates = ChooserCandidateSerializer(many=True)
    review_count = serializers.IntegerField(required=False, min_value=0)
    paid_review = PaidReviewProgressSerializer(required=False)


class ChooserNoTaskSerializer(serializers.Serializer):
    """What the next endpoints answer when they have no task for this
    session: 202 while one is being written (``generating``, with
    ``retry_after`` seconds to wait before asking again), 404 when nothing
    is underway."""

    message = serializers.CharField()
    task_type = serializers.CharField()
    generating = serializers.BooleanField()
    retry_after = serializers.IntegerField(required=False)


class ChooserVoteRequestSerializer(serializers.Serializer):
    """Serializer for voting on a chooser task."""

    task_id = serializers.IntegerField(required=True)
    # Candidate references as the next-task endpoint served them: opaque
    # tokens (chooser_tokens), and nothing else (see resolve_candidate).
    # An all-bad review has no chosen candidate.
    chosen_candidate_id = serializers.CharField(required=False, allow_null=True)
    presented_candidate_ids = serializers.ListField(
        child=serializers.CharField(), required=True
    )
    # Presented candidates the voter flagged as making things up. Optional;
    # never the chosen one.
    flagged_candidate_ids = serializers.ListField(
        child=serializers.CharField(), required=False, default=list
    )
    # A tie: the presented candidates the voter found equally best. Optional;
    # when given, two or more, none flagged, chosen_candidate_id among them.
    tied_candidate_ids = serializers.ListField(
        child=serializers.CharField(), required=False, default=list
    )
    all_bad = serializers.BooleanField(required=False, default=False)
    rationale = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
        trim_whitespace=True,
        default="",
    )
    # Review insights (ChooserVote.active_ms, expanded_candidate_ids,
    # review_signals). Optional, so older clients still vote, and taken as
    # plain JSON so a value of any shape reaches the view, which keeps what
    # it can use and notes the rest under review_signals["dropped"]: they
    # never cost a vote.
    active_ms = serializers.JSONField(required=False, allow_null=True)
    expanded_candidate_ids = serializers.JSONField(required=False, allow_null=True)
    review_signals = serializers.JSONField(
        required=False, allow_null=True, default=dict
    )


class ChooserVoteResponseSerializer(serializers.Serializer):
    """Serializer for vote response."""

    success = serializers.BooleanField()
    message = serializers.CharField()
    vote_id = serializers.IntegerField(required=False)
    review_count = serializers.IntegerField(required=False, min_value=0)
    paid_review = PaidReviewProgressSerializer(required=False)


class ChooserSkipRequestSerializer(serializers.Serializer):
    """Serializer for skipping a chooser task."""

    task_id = serializers.IntegerField(required=True)


class ChooserSkipResponseSerializer(serializers.Serializer):
    """Serializer for skip response."""

    success = serializers.BooleanField()
    message = serializers.CharField()
