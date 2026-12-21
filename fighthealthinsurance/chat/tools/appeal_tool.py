"""
Appeal creation/update tool handler for the chat interface.

Handles create_or_update_appeal tool calls from the LLM to create
or update appeal records linked to the current chat.
"""

import json
import re
from typing import Any, Awaitable, Callable, FrozenSet, List, Optional, Tuple

from loguru import logger

from fighthealthinsurance.log_tags import error_text
from fighthealthinsurance.utils import aget_related

from .base_tool import (
    BaseTool,
    is_safe_tool_field,
    log_dropped_tool_fields,
    parse_anchored_json_payload,
    replace_anchored_call,
    set_tool_field,
    strip_anchored_calls,
)
from .patterns import CREATE_OR_UPDATE_APPEAL_REGEX


class AppealTool(BaseTool):
    """
    Tool handler for creating or updating appeal records.

    When the LLM includes a create_or_update_appeal call in its response, this tool:
    1. Extracts the JSON parameters (appeal fields)
    2. Creates or updates an Appeal record linked to the chat
    3. Updates the associated Denial record
    4. Returns a response with the appeal link
    """

    pattern = CREATE_OR_UPDATE_APPEAL_REGEX
    detect_flags: int = re.DOTALL | re.MULTILINE | re.IGNORECASE
    # The pattern is ^...$-anchored, so every scan needs MULTILINE -- the
    # base default (no MULTILINE) made the on-error strip in
    # BaseTool.handle miss a call that follows a line of prose, leaking raw
    # tool syntax (and its JSON payload) into the chat when execute raised.
    detect_all_flags: int = re.DOTALL | re.MULTILINE | re.IGNORECASE
    name = "Appeal"
    # Models legitimately emit several update calls in one reply; since
    # execute() replaces only the exact call span, each remaining call must
    # get its own pass or it renders as raw tool syntax.
    max_calls_per_reply: int = 3
    anchored_calls: bool = True

    # What a payload may set: the fields the tool prompt documents, plus a
    # few claim details. Everything else (consent, identity, delivery,
    # bookkeeping, curation) is dropped.
    appeal_fields: FrozenSet[str] = frozenset({"appeal_text"})
    denial_fields: FrozenSet[str] = frozenset(
        {
            "appeal_text",
            "denial_text",
            "procedure",
            "diagnosis",
            "insurance_company",
            "date_of_service_text",
            "employer_name",
        }
    )

    def strip_calls_on_error(self, response_text: str) -> str:
        """Span-bounded on-error strip: the greedy DOTALL pattern would also
        delete the text (and any other pending tool call) between two calls.

        ``empty_fallback`` covers a reply that was nothing BUT the failed
        call: returning the original text there (the base behavior) would
        hand the user the raw token and its payload.
        """
        return strip_anchored_calls(
            self,
            response_text,
            empty_fallback=(
                "Sorry -- I hit a problem saving those appeal details. "
                "Could you tell me again what you'd like recorded?"
            ),
        )

    def __init__(
        self,
        send_status_message: Callable[[str], Awaitable[None]],
        send_error_message: Optional[Callable[[str], Awaitable[None]]] = None,
        domain: str = "",
    ):
        """
        Initialize the Appeal tool.

        Args:
            send_status_message: Async function to send status updates
            send_error_message: Async function to send error messages
            domain: The domain URL for generating appeal links
        """
        super().__init__(send_status_message)
        self.send_error_message = send_error_message or send_status_message
        self.domain = domain

    async def execute(
        self,
        match: re.Match[str],
        response_text: str,
        context: str,
        chat: Any = None,
        **kwargs,
    ) -> Tuple[str, str]:
        """
        Execute appeal creation/update.

        Args:
            match: Regex match containing JSON parameters
            response_text: Current LLM response
            context: Current context string
            chat: The OngoingChat object to link the appeal to

        Returns:
            Tuple of (updated_response, updated_context)
        """
        if not chat:
            logger.warning("AppealTool called without chat object")
            await self.send_error_message("Cannot create appeal: no chat context")
            return response_text, context

        try:
            # Precise payload + span: the greedy anchored pattern can
            # over-capture into a later tool call on another line (see
            # parse_anchored_json_payload); replacing call_span rather than
            # match.group(0) keeps that later call intact for its own handler.
            # Spliced at the match (replace_anchored_call), so a duplicate
            # call gets its own pass via max_calls_per_reply and a copy of
            # the call quoted earlier in the prose is left alone.
            appeal_data, call_span = parse_anchored_json_payload(response_text, match)
            await self.send_status_message("Processing update appeal data...")

            appeal, denial = await self._get_or_create_appeal(chat)

            if appeal and denial:
                await self._update_appeal_fields(appeal, denial, appeal_data)
                await appeal.asave()
                await denial.asave()

                cleaned_response = replace_anchored_call(
                    response_text,
                    match,
                    call_span,
                    f"I've created/updated [Appeal #{appeal.id}]({self.domain}/appeals/{appeal.id}) for you.",
                )
                await self.send_status_message(
                    f"Appeal #{appeal.id} has been created/updated successfully."
                )
                return cleaned_response, context
            else:
                cleaned_response = replace_anchored_call(
                    response_text,
                    match,
                    call_span,
                    "I couldn't create or update the appeal.",
                )
                await self.send_status_message("Failed to create or update appeal.")
                return cleaned_response, context

        except json.JSONDecodeError as e:
            # No payload content in the log or the error frame: the appeal
            # JSON carries medical/claim details (PHI) -- sizes only.
            logger.warning(
                "Invalid JSON in create_or_update_appeal token "
                f"(payload_chars={len(match.group(1))}): {type(e).__name__}"
            )
            await self.send_error_message(
                "Error processing appeal data: the appeal details were not "
                "valid JSON. Please try again."
            )
            raise

        except Exception as e:
            # The class only, no traceback: a field's error quotes its value.
            logger.warning(f"Error processing appeal data: {error_text(e)}")
            # Generic on purpose: the exception text can carry PHI (a
            # database error quotes the failing row).
            await self.send_error_message(
                "Error processing appeal data. Please try again in a moment."
            )
            raise

    async def _get_or_create_appeal(self, chat: Any) -> Tuple[Any, Any]:
        """
        Get existing appeal or create a new one.

        Args:
            chat: The OngoingChat object

        Returns:
            Tuple of (appeal, denial) objects
        """
        # Import here to avoid circular imports
        from fighthealthinsurance.models import Appeal, Denial

        appeal = None
        denial = None

        if await chat.appeals.aexists():
            # select_related caches for_denial so the attribute access below
            # stays async-safe without a bridge.
            appeal = await chat.appeals.select_related("for_denial").afirst()
            if appeal:
                await self.send_status_message(f"Updating existing Appeal #{appeal.id}")
                denial = appeal.for_denial
        else:
            pro_user = await aget_related(chat, "professional_user")
            # Only the chat's own identity, never the payload: deletion finds
            # these rows by it.
            hashed_email = ""
            if chat.hashed_email:
                hashed_email = chat.hashed_email
            elif chat.user_id is not None:
                user = await aget_related(chat, "user")
                if user and user.email:
                    hashed_email = Denial.get_hashed_email(user.email)
            denial = await Denial.objects.acreate(
                creating_professional=pro_user,
                hashed_email=hashed_email,
                # The network the person is chatting from, as the web form
                # records it for the denials it creates.
                asn=chat.asn,
                asn_name=chat.asn_name,
            )
            appeal = await Appeal.objects.acreate(
                chat=chat,
                creating_professional=pro_user,
                for_denial=denial,
                hashed_email=hashed_email,
            )

        return appeal, denial

    async def _update_appeal_fields(
        self, appeal: Any, denial: Any, appeal_data: dict
    ) -> None:
        """
        Update appeal and denial fields from the data dictionary.

        Args:
            appeal: The Appeal object to update
            denial: The Denial object to update
            appeal_data: Dictionary of field values
        """
        # Explicit allowlists: a payload is model output, so it never sets
        # consent, identity, delivery or bookkeeping fields.
        rejected: List[str] = []
        for key, value in appeal_data.items():
            set_field = False

            if is_safe_tool_field(key, self.appeal_fields):
                set_field = True
                set_tool_field(appeal, key, value)

            if is_safe_tool_field(key, self.denial_fields):
                set_field = True
                set_tool_field(denial, key, value)

            if not set_field:
                rejected.append(key)
                await self.send_status_message(
                    f"Key {key} not found in Appeal or Denial model. "
                    f"The value {value} is not synced back yet."
                )

        if rejected:
            # A count: the keys come from the model's reply.
            logger.warning(
                "Skipped payload keys not settable on Appeal or Denial model "
                f"(rejected_keys={len(rejected)})"
            )
            log_dropped_tool_fields(self.name, rejected)
