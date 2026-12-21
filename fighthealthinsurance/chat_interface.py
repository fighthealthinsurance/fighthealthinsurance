import asyncio
import math
import re
import threading
import time
from dataclasses import replace
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    cast,
)

from django.conf import settings as django_settings
from django.utils import timezone

# channels' database_sync_to_async (NOT asgiref's sync_to_async): chat runs
# outside the HTTP request cycle, so only its close_old_connections wrapping
# ever closes the DB connections these calls open.
from channels.db import database_sync_to_async
from loguru import logger

from fhi_users.models import User
from fighthealthinsurance import settings
from fighthealthinsurance.chat.chat_persistence import (
    apersist_chat_turn,
    apersist_microsite_context,
    visible_history,
)
from fighthealthinsurance.chat.context_manager import (
    MOST_RECENT_SUMMARY_WRAPPER_LABEL,
    PREVIOUS_SUMMARY_WRAPPER_LABEL,
    background_generate_summary,
    bound_summary_context,
    make_placeholder,
    prepare_history_for_llm,
    should_store_summary,
)
from fighthealthinsurance.chat.llm_client import (
    AlternateChoice,
    alternate_is_presentable,
    build_llm_calls,
    build_llm_calls_for_variants,
    candidates_best_first,
    create_response_scorer,
    credit_for_delivered_reply,
    find_repeated_reply,
    pick_side_by_side_alternate,
    results_recorder,
    scores_closely_tied,
    user_requested_repeat,
    user_requested_transformation,
)
from fighthealthinsurance.chat.message_preprocessor import (
    MessageVariant,
    is_long_paste,
    paste_document_name,
    prepare_user_message_variants,
    sanitize_document_name,
)
from fighthealthinsurance.chat.document_processor import process_uploaded_document
from fighthealthinsurance.chat.document_search import get_document_context_for_message
from fighthealthinsurance.chat.reply_gate import ReplyGate, gate_for_turn
from fighthealthinsurance.chat.retry_handler import (
    retry_llm_with_fallback,
    should_retry_response,
)
from fighthealthinsurance.chat import shadow_scoring
from fighthealthinsurance.chat.turn_record import (
    ALTERNATE_CRUCIAL,
    OUTCOME_FAILED,
    PASS_PRIMARY,
    PASS_RETRY,
    PASS_TOOL,
    CallLog,
    ReplyCredit,
    TurnRecord,
    arecord_chat_turn,
    arecord_chat_turn_isolated,
)
from fighthealthinsurance.chat.safety_filters import (
    CRISIS_RESOURCES,
    DELETE_DATA_RESPONSE,
    detect_crisis_keywords,
    detect_delete_data_request,
    llm_requested_delete_handoff,
)
from fighthealthinsurance.chat.eligibility_intent import (
    ELIGIBILITY_INTERVIEW_NOTE,
    ELIGIBILITY_REQUEST_NOTE,
    build_eligibility_call,
    detect_eligibility_request,
    state_from_user_messages,
    states_mentioned_in,
)
from fighthealthinsurance.chat.tools.patterns import (
    ACTION_TOKEN_MENTION_RE,
    contains_tool_call,
    count_tool_invocations,
)
from fighthealthinsurance.chat.tools import (
    AppealTool,
    ClinicalTrialsTool,
    DocFetcherTool,
    DocumentSearchTool,
    FinancialAssistanceTool,
    GenerateAppealLetterTool,
    LinkCheckTool,
    MedicaidEligibilityTool,
    MedicaidGovLookupTool,
    MedicaidInfoTool,
    PaRequirementLookupTool,
    PriorAuthTool,
    PubMedTool,
    RxNormLookupTool,
    USPSTFLookupTool,
)
from fighthealthinsurance.chat.research_context import research_for_chat
from fighthealthinsurance.chat.appeal_letter_generator import (
    DraftedLetter,
    denial_has_letter_context,
    draft_letter_for_chat,
    letter_placement_note,
    looks_like_letter_request,
    wants_fresh_letter,
)
from fighthealthinsurance.extralink_context_helper import ExtraLinkContextHelper
from fighthealthinsurance.rag_client import get_rag_context_for_denial
from fighthealthinsurance.ml import chat_gate
from fighthealthinsurance.ml.chat_policy import aget_chat_policy
from fighthealthinsurance.ml.ml_metrics import (
    record_chat_alternate_offered,
    record_chat_repeat,
    record_chat_turn,
)
from fighthealthinsurance.ml.ml_models import (
    RemoteModelLike,
    _env_float,
    remove_repeated_blocks,
    remove_repeated_sentences,
)
from fighthealthinsurance.client_gone import ClientGone
from fighthealthinsurance.reliability_events import capture_reliability_event
from fighthealthinsurance.ml import chat_shadow
from fighthealthinsurance.ml.ml_router import ml_router
from fighthealthinsurance.models import (
    Appeal,
    ChatTurn,
    ChatType,
    OngoingChat,
    PolicyDocument,
    PriorAuthRequest,
)
from fighthealthinsurance.microsites import ATTRIBUTION_ONLY_SLUGS, get_microsite
from fighthealthinsurance.prompt_templates import (
    DELETE_DATA_INSTRUCTION,
    get_intro_template,
)
from fighthealthinsurance.clinicaltrials_tools import ClinicalTrialsTools
from fighthealthinsurance.pubmed_tools import PubMedTools
from fighthealthinsurance.rxnorm_tools import RxNormTools
from fighthealthinsurance.utils import (
    STAGE_IMMEDIATE,
    StagedStart,
    CheckVerdict,
    best_two_within_timelimit,
    fire_and_forget_in_new_threadpool,
)
from fighthealthinsurance.ml.ml_policy_doc_helper import MLPolicyDocHelper

# Policy analysis detection: only match the structured message generated by
# UnderstandPolicyView.form_valid(). This avoids false positives from normal
# chat messages that mention "summary of benefits" or "what is covered".
_POLICY_ANALYSIS_REGEX: re.Pattern[str] = re.compile(
    r"I've uploaded my insurance .+\r?\nPlease analyze this document",
    re.IGNORECASE | re.DOTALL,
)


def _detect_policy_analysis_request(text: str) -> bool:
    """Check if the message is the structured policy analysis request from the form."""
    return bool(_POLICY_ANALYSIS_REGEX.search(text))


# A user message at/below this length right after an assistant question gets
# the terse-reply bridge note (see handle_chat_message): terse answers are
# where models historically looped by re-asking instead of using the answer.
TERSE_REPLY_MAX_CHARS = 60


def _clean_reply(text: str) -> str:
    """Strip the model's self-repetition from a reply before it is shown.

    Shared by the primary answer and the side-by-side alternate: the two are
    displayed next to each other, so cleaning them differently would make the
    comparison the feature exists for unfair.
    """
    stripped = text.strip()
    cleaned = remove_repeated_blocks(stripped) or stripped
    return remove_repeated_sentences(cleaned) or cleaned


def _shown_reply(result: Optional[Tuple[Optional[str], Optional[str]]]) -> Any:
    """The reply a fan-out result would show the person, as cleaned for
    delivery. Its context summary is never shown, so two results that
    differ only there are the same reply."""
    text = result[0] if result else None
    return _clean_reply(text) if text else None


def _rankable(result: Optional[Tuple[Optional[str], Optional[str]]]) -> bool:
    """Whether a fan-out result could be shown the person exactly as it is,
    so Jev may rank it or it may be the side-by-side: deliverable, and
    neither a tool call (another pass follows it) nor the data-deletion
    handoff (a canned reply replaces it), the same replies the check never
    sends."""
    text = result[0] if result else None
    if not text or not _deliverable(result):
        return False
    return not (
        contains_tool_call(text) or "🐼" in text or llm_requested_delete_handoff(text)
    )


def _deliverable(result: Optional[Tuple[Optional[str], Optional[str]]]) -> bool:
    """Whether a fan-out result could be delivered as it is, rather than
    sent on to the retry (empty, too short, or a false promise). No retry
    starts from here, so the retry's log line is left to the retry."""
    return not should_retry_response(result[0] if result else None, log_retry=False)


class ChatInterface:
    def __init__(
        self,
        send_json_message_func: Callable[[Dict[str, Any]], Awaitable[None]],
        chat: OngoingChat,
        user: User,
        # External models participate by default (matches the client-side
        # default; the consent-form toggle sends an explicit opt-out).
        use_external_models: bool = True,
        server_session_key: Optional[str] = None,
        state_hint: Optional[str] = None,
        debug_llm: bool = False,
    ):
        # Set by the first send that finds the client gone, and never unset:
        # a disconnected socket does not come back, and a reconnect gets a
        # new consumer and a new ChatInterface. Recorded HERE, at the one
        # send path, because the ClientGone itself does not always reach
        # handle_chat_message: the heartbeat task and BaseTool.handle both
        # swallow it, and a turn that finishes after the user left
        # was then counted "ok" and sent its reply into a closed socket
        # (review).
        self._client_gone = False

        async def wrap_send_json_message_func(message: Dict[str, Any]) -> None:
            """Every frame to the client: stamps the chat id, and remembers a
            departure (see ``_client_gone``)."""
            if "chat_id" not in message:
                message["chat_id"] = str(chat.id)
            if self._client_gone:
                # No write into a socket already found closed: every later
                # frame (heartbeat, tool status, progress) fails the same way,
                # so fail it here without the doomed transport call.
                raise ClientGone()
            try:
                await send_json_message_func(message)
            except ClientGone:
                self._client_gone = True
                raise

        self.send_json_message_func = wrap_send_json_message_func
        self.pubmed_tools = PubMedTools()
        # Single RxNormTools shared across RxNormLookupTool and PubMedTool
        # so they reuse the same client / cache view per chat session.
        self.rxnorm_tools = RxNormTools()
        self.clinical_trials_tools = ClinicalTrialsTools()
        self.chat: OngoingChat = chat
        self.user: User = user
        self.use_external_models: bool = use_external_models
        # The DJANGO session key from the WebSocket scope. Distinct from
        # chat.session_key, which anonymous clients generate themselves
        # (localStorage random string): server-side flows like the policy
        # upload store their artifacts under the Django session, so lookups
        # must try this key first.
        self.server_session_key: Optional[str] = server_session_key
        # Best-effort US-state guess derived from the connection's IP (see
        # fhi_users.audit.guess_us_state). Transient by design: it flows into
        # the LLM context as an UNCONFIRMED hint each turn but is never
        # persisted with the chat, so anonymous users' location is not stored.
        self.state_hint: Optional[str] = state_hint
        # When True (gated upstream to settings.DEBUG or staff users), each
        # turn also sends a debug_llm_input frame showing exactly what was
        # sent to the backend model.
        self.debug_llm: bool = debug_llm
        self._doc_fetch_count: list[int] = [0]
        # Per-session cap for check_links (same shape as _doc_fetch_count).
        self._link_check_count: list[int] = [0]
        # Runner-up answer from the most recent top-level LLM fan-out,
        # offered to the client as a side-by-side alternate when presentable
        # AND closely tied with the winner (see scores_closely_tied).
        self._candidate_alternate: Optional[str] = None
        # Side-by-sides this socket has offered (see _side_by_side_allowed).
        self._side_by_sides_shown: Optional[int] = None
        # Whether any pass of the turn in flight (the primary pass or a
        # recursive tool pass) hard-rejected a repeated candidate. Reset by
        # _call_llm_with_actions at depth 0, ORed into at every depth, and
        # recorded as ONE loop-alerting metric hit per turn.
        self._turn_saw_repeats: bool = False
        # Per-session strike counts for backends whose candidates were
        # hard-rejected as repeats (label -> count). Shared with the scorer,
        # which decays a striking backend's base score so a looping model
        # stops winning every fan-out this session. In-memory only.
        self._repeat_offenders: Dict[str, int] = {}
        # Set once the medicaid_eligibility checker has actually produced a
        # determination in this session. Shared with MedicaidEligibilityTool
        # via a one-element list (same trick as _doc_fetch_count) because the
        # tool is rebuilt per turn. Until it flips, the scorer treats a
        # candidate that asserts an eligibility verdict as inventing one.
        self._eligibility_computed: list[bool] = [False]
        # Set once the medicaid_eligibility tool has RUN in this session (a
        # verdict or not). While it has and no verdict has landed, an
        # interview is underway: each user turn carries a note to send the
        # new answers back through the tool, and a request to "check my
        # eligibility" is no longer answered by injecting a fresh call,
        # which would restart the interview and lose the answers collected.
        # In-memory like the flag above, so a reconnect mid-interview starts
        # over (the model's own context summary still carries the answers).
        self._eligibility_tool_ran: list[bool] = [False]
        # Per-session cap for medicaid_gov_lookup, kept out here because the
        # tool is rebuilt every turn (same shape as _doc_fetch_count).
        self._medicaid_gov_lookup_count: list[int] = [0]
        # The model-race record of the turn in flight (one turn at a time
        # per instance, like _candidate_alternate), written as one ChatTurn
        # row when the turn ends. None outside a model turn.
        self._turn: Optional[TurnRecord] = None
        # The top-level pass's runner-up answer, kept only while shadow
        # scoring is on and only until the turn ends, so the background
        # scorer can read it (chat/shadow_scoring.py). Never persisted.
        self._shadow_runner_up: Optional[str] = None
        # Seconds the turn's fan-outs hold the outside models back while our
        # own models answer, from the chat routing policy (0 asks them all
        # together). Set per turn once the backends are known.
        self._external_delay_seconds: float = 0.0
        # The live Jev check on the turn's first usable reply of ours
        # (chat/reply_gate.py), or None when it is off for the turn. Set per
        # turn just before the models are asked.
        self._reply_gate: Optional[ReplyGate] = None
        # monotonic deadline of the turn in flight (set by handle_chat_message
        # just before its wait_for). Lets the letter tool clamp its generation
        # deadline to the time actually left in the turn -- see
        # _remaining_letter_deadline. None outside a budgeted turn.
        self._turn_deadline: Optional[float] = None
        # The appeal letter drafted in the turn in flight, if any. Shared
        # with GenerateAppealLetterTool via a one-element list (same trick as
        # _doc_fetch_count; the tool is rebuilt for every pass of a turn) so
        # a turn drafts at most one letter, and so the total-failure fallback
        # delivers a letter the tool already drafted instead of generating --
        # and saving over it -- another. Reset at the start of each turn.
        self._turn_drafted_letter: list[Optional[DraftedLetter]] = [None]
        # The research blocks PubMedTool and ClinicalTrialsTool found in the
        # turn in flight. The turn's context, which carries them too, is
        # only stored when the turn ends, so a letter drafted later in the
        # same turn (in a tool's follow-up pass, or by the total-failure
        # fallback) reads them here. Reset at the start of each turn.
        self._turn_research_found: list[str] = []
        # Set while a research tool's follow-up pass runs and the pass that
        # called it still has research to run: the follow-up then leaves its
        # letter call for that pass (see _call_llm_with_actions).
        self._defer_letter_calls = False
        # Whether the turn's message asks for a new letter (a redo, another
        # version). Then neither the letter tool nor the total-failure
        # fallback may hand back a stored draft: it predates the request.
        self._turn_wants_fresh_letter = False

    @property
    def is_patient(self) -> bool:
        return self.chat.chat_type == ChatType.PATIENT

    @property
    def is_professional(self) -> bool:
        return self.chat.chat_type == ChatType.PROFESSIONAL

    @property
    def is_trial_professional(self) -> bool:
        return self.chat.chat_type == ChatType.TRIAL_PROFESSIONAL

    async def send_error_message(self, message: str):
        """Sends an error message to the client."""
        await self.send_json_message_func(
            {"error": message, "chat_id": str(self.chat.id)}
        )

    async def send_status_message(self, message: str):
        """Sends a status message to the client."""
        logger.debug(f"Chat {self.chat.id} status (status_chars={len(message)})")
        await self.send_json_message_func(
            {"status": message, "chat_id": str(self.chat.id)}
        )

    async def _turn_heartbeat(self) -> None:
        """Emit a status frame every FHI_CHAT_HEARTBEAT_SECONDS while a turn
        is being generated.

        Long tool/LLM turns can go minutes without a frame on the socket;
        idle-reaping proxies kill those connections and the user sees a
        spinner that never resolves. Cancelled by the caller when the turn
        finishes; the client already renders ``status`` frames as its loading
        state, so this needs no frontend changes.
        """
        interval = _env_float("FHI_CHAT_HEARTBEAT_SECONDS", 20.0)
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self.send_status_message("Still working on your reply...")
                except ClientGone:
                    # Nobody left to keep alive. The send path has recorded
                    # the departure; the turn itself finishes and persists
                    # its reply so a reconnect can replay it, and is counted
                    # "client_gone" rather than "ok".
                    return
                except Exception:
                    # One failed send must not end heartbeats for the rest of
                    # the turn (a transient send error is exactly the flaky
                    # long-turn case this loop exists for). If the socket is
                    # truly gone the main turn surfaces that on its own send.
                    logger.debug(f"Heartbeat send failed for chat {self.chat.id}")
        except asyncio.CancelledError:
            pass

    async def send_message_to_client(
        self,
        message: str,
        alternate_content: Optional[str] = None,
        turn_id: Optional[str] = None,
    ):
        """Sends a message to the client, optionally with a side-by-side
        alternate answer (rendered behind a toggle client-side; only the
        primary message is persisted in chat history). With an alternate,
        ``turn_id`` names the turn's ChatTurn row so the client can echo it
        back with the person's pick."""
        payload: Dict[str, Any] = {
            "content": message,
            "chat_id": str(self.chat.id),
            "role": "assistant",
        }
        if alternate_content:
            payload["alternate_content"] = alternate_content
            if turn_id:
                payload["turn_id"] = turn_id
        await self.send_json_message_func(payload)

    async def _write_turn_record(self, outcome: str) -> bool:
        """Write the turn's ChatTurn row, once, then the reply check's
        health record when the turn ran a check. Returns whether the row was
        written. Never raises, except that a cancellation still propagates.
        A write cancelled while it waits for the chat's executor never runs,
        so a counted turn's row is then written from a thread of its own
        first, as in _end_cancelled_turn. The row's id is the turn's, so a
        write that did run is not doubled."""
        turn, self._turn = self._turn, None
        gate, self._reply_gate = self._reply_gate, None
        try:
            written = await arecord_chat_turn(self.chat.id, turn, outcome)
        except asyncio.CancelledError:
            if turn is not None and turn.counted_outcome:
                await arecord_chat_turn_isolated(
                    self.chat.id, turn, turn.counted_outcome
                )
            raise
        if gate is not None:
            await gate.anote_health()
        return written

    async def _side_by_side_allowed(self, chat: OngoingChat) -> bool:
        """Whether this chat may be shown another side-by-side: at most
        FHI_CHAT_SIDE_BY_SIDES_PER_CHAT. Counted from its ChatTurn rows each
        time, so every socket open on the chat sees the others' offers, and
        never below what this socket has offered itself (a row whose write
        failed is still counted here). A count that fails means no
        side-by-side. Never raises."""
        limit = int(getattr(django_settings, "FHI_CHAT_SIDE_BY_SIDES_PER_CHAT", 2))
        if limit <= 0:
            return False
        try:
            recorded = await ChatTurn.objects.filter(
                chat_id=chat.id, alternate_offered=True
            ).acount()
        except Exception as e:
            logger.warning(
                f"Chat {chat.id}: side-by-side count failed: {type(e).__name__}"
            )
            return False
        return max(recorded, self._side_by_sides_shown or 0) < limit

    def _start_shadow_scoring(
        self,
        turn: Optional[TurnRecord],
        message: str,
        reply: str,
        alternate: Optional[str],
        runner_up: Optional[str],
    ) -> None:
        """Hand a delivered turn to background shadow scoring
        (chat/shadow_scoring.py), which starts nothing unless the person
        allowed outside models and the flag and key are set. Only a turn
        that showed a side-by-side, or one in a sample of the others
        (chat_shadow.wanted), and only while TypeSafe's chat budget allows.
        Never awaits and never raises.

        The second answer is the alternate when one was shown, otherwise
        the runner-up, cleaned the way the alternate is. Nothing starts for
        a reply a tool rewrote (it is no longer the winning model's answer)
        or for the canned data-deletion reply.
        """
        try:
            if turn is None or not chat_shadow.enabled():
                return
            if turn.tool_rewrote or reply == DELETE_DATA_RESPONSE:
                return
            if not chat_shadow.wanted(turn.alternate_offered):
                return
            if not chat_shadow.budget_allows():
                return
            second: Optional[str]
            if turn.alternate_offered:
                second = alternate
            else:
                second = _clean_reply(runner_up) if runner_up else None
                if second and llm_requested_delete_handoff(second):
                    second = None
            shadow_scoring.start(
                chat_id=self.chat.id,
                turn_id=turn.turn_id,
                external_allowed=turn.use_external and self.use_external_models,
                message=message,
                reply=reply,
                second=second or None,
            )
        except Exception as e:
            logger.warning(f"Chat shadow scoring not started: {type(e).__name__}")

    def _count_turn(self, outcome: str) -> None:
        """Count the turn in fhi_chat_turns_total and note the outcome on its
        record, so its ChatTurn row says the same however the turn ends."""
        record_chat_turn(outcome)
        if self._turn is not None:
            self._turn.counted_outcome = outcome

    async def _end_turn_client_gone(self) -> None:
        """The client left mid-turn: counted "client_gone" in the metric, and
        no ChatTurn row (chat/turn_record.py says why), so nothing to shadow
        score either. A reply check that ran still gets its health note, as
        in _write_turn_record: the check's health does not depend on whether
        anyone stayed to read the reply."""
        self._count_turn("client_gone")
        self._turn = None
        self._shadow_runner_up = None
        gate, self._reply_gate = self._reply_gate, None
        if gate is not None:
            await gate.anote_health()

    async def _end_turn_after_exception(self) -> None:
        """An exception is escaping the turn (chat/turn_record.py lists how
        each ending is recorded). A turn that reached the models keeps its
        row: with the outcome the metric already counted, or counted
        "failed" now. Never raises."""
        turn = self._turn
        if turn is None:
            # Written already, or the turn never got a record.
            return
        if not turn.counted_outcome:
            if not turn.reached_models:
                self._turn = None
                gate, self._reply_gate = self._reply_gate, None
                if gate is not None:
                    gate.forget()
                return
            self._count_turn(OUTCOME_FAILED)
        await self._write_turn_record(turn.counted_outcome)

    async def _end_cancelled_turn(self) -> None:
        """The turn is being cancelled. Only a turn the metric already
        counted gets its row (chat/turn_record.py says why), written from a
        thread of its own with a bounded wait so it cannot hold up the
        socket's teardown. Never raises beyond a further cancellation."""
        turn, self._turn = self._turn, None
        gate, self._reply_gate = self._reply_gate, None
        if gate is not None:
            gate.forget()
        if turn is None or not turn.counted_outcome:
            return
        await arecord_chat_turn_isolated(self.chat.id, turn, turn.counted_outcome)

    async def _get_user_info(self) -> str:
        """Generates a descriptive string for the user (either professional or patient)."""
        try:
            return cast(str, await database_sync_to_async(self.chat.summarize_user)())
        except Exception as e:
            logger.warning(f"Could not generate detailed user info: {type(e).__name__}")
            return "a user"

    async def _denial_context_for_chat(self, chat: OngoingChat) -> Optional[str]:
        """Build a short denial-context string (procedure/diagnosis) for a chat.

        Used to give document/long-paste summarization a hint about what the
        linked appeal is about. Returns None when there's no linked denial.
        """
        appeal = (
            await Appeal.objects.select_related("for_denial").filter(chat=chat).afirst()
        )
        if not appeal or not appeal.for_denial:
            return None
        linked_denial = appeal.for_denial
        parts = []
        procedure = linked_denial.value_or_candidate("procedure")
        if procedure:
            parts.append(f"Procedure: {procedure}")
        diagnosis = linked_denial.value_or_candidate("diagnosis")
        if diagnosis:
            parts.append(f"Diagnosis: {diagnosis}")
        return "; ".join(parts) if parts else None

    def _record_turn_repeat_metric(self, depth: int) -> None:
        """Record the once-per-turn loop-alerting metric for this turn.

        Called at every depth-0 exit of _call_llm_with_actions, including the
        no-response one: a turn where every candidate was rejected as a
        repeat AND the retry delivered nothing is the loudest possible loop,
        and skipping it there reported "loops never happen" in exactly that
        case. Clears the accumulator so the two exits can't double-count.
        """
        if depth != 0 or not self._turn_saw_repeats:
            return
        self._turn_saw_repeats = False
        record_chat_repeat("rejected_candidates")

    @staticmethod
    def _rank_candidates(
        completed: Dict[Awaitable, Tuple[Optional[str], Optional[str]]],
        scores: Dict[Awaitable, float],
        calls: Sequence[Awaitable],
        limit: int,
    ) -> List[Awaitable]:
        """The pass's deliverable results, one call per reply the person
        would see, best race score first (exact ties to the earlier-listed
        call), at most ``limit``: the candidates a ranking scores."""
        order = {id(call): position for position, call in enumerate(calls)}
        usable = [
            call
            for call, result in completed.items()
            if _rankable(result) and math.isfinite(scores.get(call, float("-inf")))
        ]
        usable.sort(key=lambda c: (-scores[c], order.get(id(c), len(order))))
        seen: Set[Any] = set()
        out: List[Awaitable] = []
        for call in usable:
            shown = _shown_reply(completed[call])
            if not shown or shown in seen:
                continue
            seen.add(shown)
            out.append(call)
            if len(out) >= limit:
                break
        return out

    def _crucial_alternate(
        self,
        picked: Optional[Tuple[Optional[str], Optional[str]]],
        picked_model: Optional[str],
        jev_order: Sequence[Awaitable],
        reserved: Sequence[Awaitable],
        completed: Dict[Awaitable, Tuple[Optional[str], Optional[str]]],
        scores: Dict[Awaitable, float],
        calls: Sequence[Awaitable],
        labels: Dict[Awaitable, str],
        excluded: Any = None,
    ) -> Optional[AlternateChoice]:
        """The reply to show beside the delivered one at a crucial moment:
        Jev's best other reply when it ranked them, else the side-by-side
        model's, else the best other model's. Never the delivered reply,
        never ``excluded`` (what the person would see of a reply the check
        failed and demoted), and never one from the same model unless Jev
        ranked it."""
        if picked is None:
            return None
        delivered = _shown_reply(picked)

        def choice(call: Awaitable) -> Optional[AlternateChoice]:
            result = completed.get(call)
            if not result or not result[0] or not _rankable(result):
                return None
            shown = _shown_reply(result)
            if not shown or shown == delivered:
                return None
            if excluded is not None and shown == excluded:
                return None
            model = labels.get(call)
            return AlternateChoice(
                text=result[0], model=model, cross_model=model != picked_model
            )

        for call in jev_order:
            found = choice(call)
            if found is not None:
                return found
        for call in reserved:
            found = choice(call)
            if found is not None:
                return found
        for call in self._rank_candidates(completed, scores, calls, len(calls)):
            found = choice(call)
            if found is not None and found.cross_model:
                return found
        return None

    async def _call_llm_with_actions(
        self,
        model_backends: List[RemoteModelLike],
        current_message_for_llm: str,
        previous_context_summary: Optional[str],
        history_for_llm: List[Dict[str, str]],
        depth: int = 0,
        is_logged_in: bool = True,
        is_professional: bool = True,
        fallback_backends: Optional[List[RemoteModelLike]] = None,
        full_history: Optional[List[Dict[str, str]]] = None,
        user_message_for_scoring: Optional[str] = None,
        message_variants: Optional[List[MessageVariant]] = None,
        eligibility_verified: bool = False,
        *,
        credit_out: Optional[List[ReplyCredit]] = None,
        side_by_side_backend: Optional[RemoteModelLike] = None,
    ) -> Tuple[Optional[str], Optional[str]]:
        """
        Calls the LLM, handles PubMed query requests if present and returns the response.
        Also processes special tokens for creating or updating Appeals and PriorAuthRequests.

        Args:
            model_backends: List of model backends to try
            current_message_for_llm: The current message to send
            previous_context_summary: Summary of previous context
            history_for_llm: Truncated history (last 20 messages)
            depth: Recursion depth for tool handling
            is_logged_in: Whether user is logged in
            is_professional: Whether user is a professional
            fallback_backends: Backup models to try if primary fails
            full_history: Full untruncated history (optional) - will also try with this
                         if provided and model context allows it
            user_message_for_scoring: The raw user message used by repetition-penalty
                scoring. Distinct from current_message_for_llm, which may be wrapped
                with intro-template content or the delete-data instruction. Defaults
                to current_message_for_llm when not provided.
            message_variants: Optional list of LLM-ready message variants (primary
                first, lower-scored long/Unicode alternatives after). When provided,
                calls are fanned out per variant and each variant's score_delta is
                applied so the primary path wins unless it fails. When None (e.g.
                recursive tool calls), the single current_message_for_llm is used.
            eligibility_verified: True when this pass is writing up output the
                medicaid_eligibility checker just produced. OR'd with the
                session-level flag; see score_llm_response.
            credit_out: Optional list; when this pass returns a reply, it
                appends the ReplyCredit naming the model that wrote it. Tool
                follow-ups pass one so the turn can credit the model whose
                reply was delivered.
            side_by_side_backend: The model a crucial moment is compared
                with (chat/reply_gate.py). Only the primary pass of a turn
                with a reply check uses it: its one call is reserved, started
                only when Jev reads the message as crucial, and never asked
                by the retry.
        """
        if depth > 3:
            return None, None
        # The turn's model-race record, when a turn is in flight. Every pass
        # (primary, retry, recursive tool passes) adds its calls to it.
        turn = self._turn
        if depth == 0:
            # Turn-scoped accumulator (same pattern as _candidate_alternate:
            # one turn in flight per instance). Recursive tool passes run
            # this method with their own local rejection_stats, so counting
            # per depth inflated the loop-alerting metric, and gating on
            # depth==0 alone made it blind to repeats rejected only inside
            # a tool's follow-up pass.
            self._turn_saw_repeats = False
        elif turn is not None:
            turn.tool_passes += 1
        chat = self.chat
        history = history_for_llm

        # Fall back to the model-facing string for scoring when no raw user
        # message was supplied (e.g. recursive tool calls that already carry
        # the wrapped message and don't have access to the original).
        scoring_message = (
            user_message_for_scoring
            if user_message_for_scoring is not None
            else current_message_for_llm
        )

        # Did the user explicitly ask for a repeat -- or for a transformation
        # (proofread / reformat), whose faithful output also legitimately
        # resembles a recent message? Derived from the RAW message
        # (scoring_message) BEFORE prompt wrapping -- the wrapped
        # current_message_for_llm contains system-injected text that itself
        # says "repeat", so testing it there would always match. Forwarded to
        # the backends so their per-backend self-heal loop doesn't fight the
        # user's request (the scorers make the same check independently).
        allow_repeat = user_requested_repeat(
            scoring_message
        ) or user_requested_transformation(scoring_message)

        # Build LLM calls using the extracted module. When message variants are
        # supplied (top-level user turn), fan out per variant and apply each
        # variant's score delta; only the primary_original variant's calls keep
        # the is-primary scoring bonus. Otherwise (recursive tool calls) fall
        # back to the single wrapped message, preserving existing behavior.
        call_labels: Dict[Awaitable, str] = {}
        call_backends: Dict[Awaitable, RemoteModelLike] = {}
        call_log = (
            CallLog(PASS_PRIMARY if depth == 0 else PASS_TOOL, depth)
            if turn is not None
            else None
        )
        if message_variants:
            calls, call_scores, primary_calls = build_llm_calls_for_variants(
                model_backends=model_backends,
                variants=message_variants,
                previous_context_summary=previous_context_summary,
                history=history,
                is_professional=is_professional,
                is_logged_in=is_logged_in,
                full_history=full_history,
                allow_repeated_reply=allow_repeat,
                call_labels=call_labels,
                call_log=call_log,
                call_backends=call_backends,
            )
        else:
            calls, call_scores = build_llm_calls(
                model_backends=model_backends,
                current_message=current_message_for_llm,
                previous_context_summary=previous_context_summary,
                history=history,
                is_professional=is_professional,
                is_logged_in=is_logged_in,
                full_history=full_history,
                allow_repeated_reply=allow_repeat,
                call_labels=call_labels,
                call_log=call_log,
                call_backends=call_backends,
            )
            primary_calls = calls

        # Ours first: with a routing-policy delay, the outside models' calls
        # are held back while ours answer, started only if nothing of ours
        # is usable in time (or ours have all failed), and never sent when
        # one of ours answers first. Without a delay, or with nothing of
        # ours in the fan-out, every call starts at once as before.
        external_calls = [
            call
            for call in calls
            if getattr(call_backends.get(call), "external", None) is True
        ]
        external_delay = self._external_delay_seconds
        stage: Optional[StagedStart] = None
        race_staging: Dict[str, Any] = {}
        # The live Jev check (chat/reply_gate.py), on the person's own
        # message only: the outside calls are held back until our first
        # usable reply is judged or the hold runs out, and not sent by this
        # pass when it passes (the retry may still ask them). The hold is the check's own wait, or the policy's delay
        # when that is longer, so it does not depend on the policy.
        gate = (
            self._reply_gate
            if depth == 0 and turn is not None and 0 < len(external_calls) < len(calls)
            else None
        )
        # The side-by-side model's one call (truncated history, the primary
        # message), reserved: the race starts it only when the check names
        # it, so it is sent on crucial turns and no others.
        reserved_calls: List[Awaitable] = []
        if gate is not None and side_by_side_backend is not None:
            reserved_calls, reserved_scores = build_llm_calls(
                model_backends=[side_by_side_backend],
                current_message=current_message_for_llm,
                previous_context_summary=previous_context_summary,
                history=history,
                is_professional=is_professional,
                is_logged_in=is_logged_in,
                full_history=None,
                allow_repeated_reply=allow_repeat,
                call_labels=call_labels,
                call_log=call_log,
                call_backends=call_backends,
            )
            calls = list(calls) + list(reserved_calls)
            call_scores.update(reserved_scores)
            if turn is not None:
                turn.add_reserved_backend(side_by_side_backend)
            if call_log is not None:
                call_log.mark_reserved(reserved_calls)
        if gate is not None:
            reply_gate: ReplyGate = gate
            reply_gate.used = True
            reply_gate.bind(external_calls, reserved_calls)
            external_delay = max(external_delay, reply_gate.max_wait_seconds)

            async def check_ours(
                result: Tuple[Optional[str], Optional[str]], call: Awaitable
            ) -> CheckVerdict:
                # What the person would be shown: the reply as cleaned for
                # delivery.
                text = result[0] if result else None
                return await reply_gate.judge(
                    scoring_message,
                    _clean_reply(text) if text else None,
                    call_labels.get(call),
                )

            stage = StagedStart()
            race_staging = {
                "deferred": external_calls,
                "defer_seconds": external_delay,
                "stage": stage,
                "check": check_ours,
                # A failed reply must not keep winning on our models' higher
                # base score: the race ranks it just below the outside
                # answers the failure started (below their base score while
                # none has arrived), and still delivers it when nothing else
                # usable arrives. Only after a fail, while the setting is on.
                "demote_failed": reply_gate.wants_demotion,
                "held_base": max(
                    (call_scores[c] for c in external_calls if c in call_scores),
                    default=None,
                ),
                # The judged reply with another context summary is still
                # the judged reply, and is demoted with it.
                "demote_key": _shown_reply,
                # Only an outside answer the turn could deliver pushes the
                # failed reply down. One that would go to the retry (empty,
                # too short, a false promise) must not win over it, or a
                # retry that finds nothing would leave the turn with no
                # reply at all.
                "replaces_demoted": _deliverable,
                "reserved": reserved_calls,
            }
        elif external_delay > 0 and 0 < len(external_calls) < len(calls):
            stage = StagedStart()
            race_staging = {
                "deferred": external_calls,
                "defer_seconds": external_delay,
                "stage": stage,
            }

        # Create scoring function using the extracted module. rejection_stats
        # is shared with the scorer so we can tell "no usable response" apart
        # from "responses arrived but all repeated a recent reply" -- the
        # latter retries with an explicit anti-repeat instruction.
        # call_labels + self._repeat_offenders let the scorer demote backends
        # that produced hard-rejected repeats earlier in this session, and
        # score_log records per-candidate final scores for debug reporting.
        rejection_stats: Dict[str, int] = {}
        score_log: Dict[Awaitable, float] = {}
        score_fn = create_response_scorer(
            call_scores,
            primary_calls=primary_calls,
            chat_history=chat.chat_history,
            current_message=scoring_message,
            rejection_stats=rejection_stats,
            call_labels=call_labels,
            repeat_offenders=self._repeat_offenders,
            score_log=score_log,
            eligibility_verified=eligibility_verified or self._eligibility_computed[0],
        )
        # The race hands back only its top two results. The top-level pass
        # also keeps every completed result so the side-by-side alternate
        # can come from a different model than the winner (see
        # pick_side_by_side_alternate). Local to this pass, never recorded.
        completed_results: Dict[Awaitable, Tuple[Optional[str], Optional[str]]] = {}
        race_score_fn = (
            results_recorder(score_fn, completed_results) if depth == 0 else score_fn
        )
        if call_log is not None:
            race_score_fn = call_log.scoring(race_score_fn)

        llm_pass_started = time.monotonic()
        picked_model: Optional[str] = None
        picked_score: Optional[float] = None
        picked_result: Optional[Tuple[Optional[str], Optional[str]]] = None
        runner_up_model: Optional[str] = None
        runner_up_score: Optional[float] = None
        runner_up_text: Optional[str] = None
        try:
            # Explicit overtime window: with the defaults (2x timeout) the
            # primary pass could take 90s and the retry pass 105s -- past the
            # 150s turn budget, so the budget killed retries that would have
            # succeeded. 30+30 here plus 35+40 in retry_llm_with_fallback
            # keeps the whole ladder inside the budget.
            best_two = await best_two_within_timelimit(
                calls,
                race_score_fn,
                timeout=30.0,
                extended_timeout=30.0,
                **race_staging,
            )
            response_text, context_part = (
                best_two.best if best_two.best is not None else (None, None)
            )
            if best_two.best is not None:
                picked_result = best_two.best
                picked_score = best_two.best_score
                if best_two.best_task is not None:
                    picked_model = call_labels.get(best_two.best_task)
            if best_two.runner_up is not None:
                runner_up_text = best_two.runner_up[0]
                runner_up_score = best_two.runner_up_score
                if best_two.runner_up_task is not None:
                    runner_up_model = call_labels.get(best_two.runner_up_task)
        except Exception as e:
            logger.warning(f"Primary models all failed: {type(e).__name__}")
            response_text = None
            context_part = None
        finally:
            # Also on cancellation (the turn budget firing mid-race), so a
            # timed-out turn still shows which calls were still running.
            if call_log is not None and stage is not None:
                call_log.mark_skipped(stage.skipped)
            if call_log is not None and turn is not None:
                turn.calls.extend(call_log.finish())
            if depth == 0 and turn is not None and external_calls:
                if stage is not None:
                    turn.set_external_start(
                        stage.outcome or STAGE_IMMEDIATE, external_delay
                    )
                else:
                    turn.set_external_start(STAGE_IMMEDIATE, 0.0)
            if turn is not None and gate is not None:
                # The race sets check_passed when it acted on the verdict; a
                # verdict that landed after the hold ran out was not seen.
                gate.finish(
                    verdict_seen=stage is None or stage.check_passed is not None
                )
                gate_scores = gate.scores
                turn.set_gate(
                    gate.outcome,
                    (
                        (
                            gate_scores.answers,
                            gate_scores.verdict,
                            gate_scores.asks_again,
                            gate_scores.promises,
                        )
                        if gate_scores is not None
                        else None
                    ),
                    gate.scorer,
                    gate.ms,
                    gate.model,
                    gate_scores.crucial if gate_scores is not None else None,
                )
                if stage is not None:
                    # Whether it was still delivered is known after the
                    # retry decision below.
                    turn.set_gate_demotion(stage.demoted, False)

        # After a borderline check, Jev scores every deliverable candidate
        # (ours and the outside models') in one request, and its best is
        # delivered. Each ranked call keeps Jev's score, for the routing
        # policy. Jev's order is kept for a crucial side-by-side below.
        jev_order: List[Awaitable] = []
        if (
            gate is not None
            and turn is not None
            and gate.wants_rank()
            and picked_result is not None
        ):
            ranked_calls = self._rank_candidates(
                completed_results, score_log, calls, chat_gate.MAX_RANKED
            )
            if len(ranked_calls) >= 2:
                ranking = await gate.rank(
                    scoring_message,
                    [_shown_reply(completed_results[c]) for c in ranked_calls],
                )
                changed = False
                for i, call in enumerate(ranked_calls):
                    if call_log is not None and i < len(ranking.scores):
                        call_log.note_jev(call, chat_gate.quality(ranking.scores[i]))
                jev_order = [ranked_calls[i] for i in ranking.order()]
                if jev_order:
                    top = jev_order[0]
                    top_result = completed_results[top]
                    if _shown_reply(top_result) != _shown_reply(picked_result):
                        changed = True
                        picked_result = top_result
                        response_text, context_part = top_result
                        picked_model = call_labels.get(top)
                        picked_score = score_log.get(top, picked_score)
                    # The row's runner-up is Jev's best other reply, whether
                    # or not the pick moved: the race's may now be the pick
                    # itself, or one Jev ranked lower.
                    shown = _shown_reply(picked_result)
                    second = next(
                        (
                            c
                            for c in jev_order
                            if _shown_reply(completed_results[c]) != shown
                        ),
                        None,
                    )
                    if second is not None:
                        runner_up_text = completed_results[second][0]
                        runner_up_model = call_labels.get(second)
                        runner_up_score = score_log.get(second)
                    else:
                        runner_up_text = runner_up_model = runner_up_score = None
                turn.set_rank(gate.rank_outcome, gate.rank_ms, gate.rank_count, changed)
        if gate is not None:
            # The identifier list is needed no further than the ranking.
            gate.forget()

        response_text = response_text or ""

        # Record rejected repeats for EVERY turn that had them, not only turns
        # that also needed a retry. The common success case is "an internal
        # backend looped, its candidates were hard-rejected, another backend's
        # answer won" -- which needs no retry, and used to leave the counter
        # flat while the ladder was working hard. That made the metric read as
        # "loops never happen" exactly when a backend started looping.
        saw_repeats = bool(rejection_stats.get("repeated_rejected"))
        if turn is not None:
            turn.rejected_repeats += rejection_stats.get("repeated_rejected", 0)
        if saw_repeats:
            # Counted once per turn (the stat itself is per candidate):
            # accumulate here at every depth, recorded by depth 0 at the
            # end of the turn -- see the accumulator's comment above.
            self._turn_saw_repeats = True
            logger.info(
                f"Chat {chat.id}: primary pass rejected "
                f"{rejection_stats['repeated_rejected']} repeated "
                f"candidate replies"
            )

        # If primary models failed, use retry handler with fallback
        retry_used = False
        retry_debug: Dict[str, Any] = {}
        if should_retry_response(response_text):
            retry_log = CallLog(PASS_RETRY, depth) if turn is not None else None
            if turn is not None:
                turn.retry_ran = True
            try:
                retry_response, retry_context = await retry_llm_with_fallback(
                    model_backends=model_backends,
                    current_message=current_message_for_llm,
                    previous_context_summary=previous_context_summary,
                    history=history,
                    is_professional=is_professional,
                    is_logged_in=is_logged_in,
                    fallback_backends=fallback_backends,
                    timeout=35.0,
                    status_callback=self.send_status_message,
                    chat_history=chat.chat_history,
                    user_message_for_scoring=scoring_message,
                    anti_repeat=saw_repeats,
                    allow_repeated_reply=allow_repeat,
                    debug_info=retry_debug,
                    call_log=retry_log,
                )
            finally:
                if retry_log is not None and turn is not None:
                    turn.calls.extend(retry_log.finish())
            if retry_response and len(retry_response.strip()) > 5:
                response_text = retry_response
                context_part = retry_context
                retry_used = True
                picked_model = retry_debug.get("retry_picked_model") or picked_model
                picked_score = retry_debug.get("retry_picked_score", picked_score)
                # The retry winner replaced the primary answer; the primary
                # pass's runner-up no longer describes a comparable pair.
                runner_up_text = None
                runner_up_model = None
                runner_up_score = None

        if depth == 0 and turn is not None:
            turn.mark_fanout_done(llm_pass_started)
        # The reply a failed check demoted, while this pass still holds it
        # (never offered as the alternate below).
        demoted_reply: Optional[Tuple[Optional[str], Optional[str]]] = None
        if gate is not None and stage is not None and turn is not None:
            turn.set_gate_demotion(stage.demoted, stage.best_demoted and not retry_used)
            if stage.demoted and stage.checked is not None:
                demoted_reply = completed_results.get(stage.checked)
        # Who wrote this pass's reply, until a tool follow-up's reply
        # replaces it (see credit_for_delivered_reply below).
        pass_credit = ReplyCredit(
            model=picked_model or "",
            score=picked_score,
            pass_kind=(
                PASS_TOOL if depth > 0 else PASS_RETRY if retry_used else PASS_PRIMARY
            ),
            from_retry=retry_used,
        )

        logger.debug(
            f"Using best result (response_chars={len(response_text) if response_text else 0})"
        )

        if not response_text:
            logger.debug("Got empty response from LLM")
            # This exit is the WORST case for the loop metric -- every
            # candidate rejected as a repeat and the retry delivering
            # nothing -- so it must not be the one path that skips it.
            self._record_turn_repeat_metric(depth)
            return None, None

        # Capture a presentable runner-up as a side-by-side alternate answer
        # -- but only when the top two scores are CLOSELY TIED (see
        # scores_closely_tied): when the winner is clearly better, showing a
        # second answer is noise; when the race was close, the user is the
        # right tiebreaker. Only for the top-level user turn (depth 0);
        # recursive tool calls must not clobber it. Cleared again below if
        # tool processing changes the primary response (action flows don't
        # get a raw alternate).
        #
        # The side-by-side pick is a model-versus-model comparison, so the
        # alternate is the best closely tied, presentable candidate from a
        # DIFFERENT model than the winner, and the plain runner-up (usually
        # the winner's own other call) only when no other model's candidate
        # qualifies. A retry winner replaced the primary pass's answer, so
        # nothing from that pass is comparable with it any more. A reply the
        # check failed and demoted is never offered: the race never makes it
        # the runner-up, and it is left out of the candidates.
        closely_tied = False
        alternate_model: Optional[str] = None
        # Jev answered the check: side-by-sides are its call, on crucial
        # moments only. Otherwise (no check, or no answer) our tied rule.
        jev_decides = gate is not None and gate.scores is not None
        if depth == 0:
            self._candidate_alternate = None
            closely_tied = (
                picked_score is not None
                and runner_up_score is not None
                and scores_closely_tied(picked_score, runner_up_score)
            )
            if not retry_used and jev_decides and gate is not None and gate.crucial:
                crucial_choice = self._crucial_alternate(
                    picked_result,
                    picked_model,
                    jev_order,
                    reserved_calls,
                    completed_results,
                    score_log,
                    calls,
                    call_labels,
                    excluded=(
                        _shown_reply(demoted_reply)
                        if demoted_reply is not None
                        else None
                    ),
                )
                if crucial_choice is not None:
                    self._candidate_alternate = crucial_choice.text
                    alternate_model = crucial_choice.model
                    if turn is not None:
                        turn.set_alternate_candidate(
                            crucial_choice.model,
                            crucial_choice.cross_model,
                            ALTERNATE_CRUCIAL,
                        )
            elif not retry_used and not jev_decides:
                # What the person would see of the demoted reply, from any
                # model: never offered, as a candidate or as the runner-up.
                demoted_shown = (
                    _shown_reply(demoted_reply) if demoted_reply is not None else None
                )
                runner_up_choice: Optional[Tuple[Optional[str], float, str]] = None
                if (
                    runner_up_text
                    and runner_up_score is not None
                    and (
                        demoted_shown is None
                        or _shown_reply((runner_up_text, None)) != demoted_shown
                    )
                ):
                    runner_up_choice = (
                        runner_up_model,
                        runner_up_score,
                        runner_up_text,
                    )
                choice = pick_side_by_side_alternate(
                    response_text,
                    picked_model,
                    picked_score,
                    candidates_best_first(
                        (
                            # The same reply under another context summary
                            # is the same reply to the person: left out too.
                            {
                                call: result
                                for call, result in completed_results.items()
                                if _shown_reply(result) != demoted_shown
                            }
                            if demoted_reply is not None
                            else completed_results
                        ),
                        score_log,
                        call_labels,
                        calls,
                        exclude=picked_result,
                    ),
                    runner_up_choice,
                    chat_history=chat.chat_history,
                    current_message=scoring_message,
                )
                if choice is not None:
                    self._candidate_alternate = choice.text
                    alternate_model = choice.model
                    if turn is not None:
                        turn.set_alternate_candidate(choice.model, choice.cross_model)
                elif runner_up_text and not closely_tied:
                    logger.debug(
                        f"Chat {chat.id}: runner-up not closely tied "
                        f"({runner_up_score} vs {picked_score}); no alternate"
                    )
            if turn is not None:
                turn.set_winner(
                    picked_model,
                    picked_score,
                    retry_used,
                    runner_up_model,
                    runner_up_score,
                    closely_tied,
                )
            # The runner-up the turn row names, for shadow scoring only (a
            # retry winner cleared it above: nothing from the primary pass
            # compares with that answer).
            self._shadow_runner_up = (
                runner_up_text
                if turn is not None and runner_up_text and chat_shadow.enabled()
                else None
            )

        # One compact selection line per LLM pass at INFO: this is the
        # production-debuggable record of which backend won and why the
        # alternates/retries behaved as they did (the debug frame below
        # only reaches DEBUG deployments and staff).
        elapsed_ms = int((time.monotonic() - llm_pass_started) * 1000)
        logger.info(
            f"Chat {chat.id}: picked {picked_model or 'unknown'}"
            f" (score={picked_score}) runner_up={runner_up_model}"
            f" (score={runner_up_score}, tied={closely_tied})"
            f" candidates={len(calls)} rejected_repeats="
            f"{rejection_stats.get('repeated_rejected', 0)}"
            f" retry_used={retry_used} elapsed_ms={elapsed_ms} depth={depth}"
        )
        if depth == 0 and self.debug_llm:
            # -inf (hard-rejected candidates) is not valid JSON -- json.dumps
            # emits `-Infinity`, which browser JSON.parse refuses, killing
            # the whole frame client-side. Map non-finite scores to None and
            # mark the rejection explicitly instead.
            scored_candidates = [
                {
                    "model": call_labels.get(task, "unknown"),
                    "score": score if math.isfinite(score) else None,
                    "rejected": not math.isfinite(score),
                }
                for task, score in score_log.items()
            ]
            await self.send_json_message_func(
                {
                    "debug_llm_result": {
                        "picked_model": picked_model,
                        "picked_score": picked_score,
                        "runner_up_model": runner_up_model,
                        "runner_up_score": runner_up_score,
                        "closely_tied": closely_tied,
                        # "candidate", not "offered": this frame is sent
                        # before tool processing and the delivery-time
                        # presentability check, either of which can still
                        # drop the alternate -- claiming "offered" here sent
                        # debugging down the wrong path when no alternate
                        # reached the client.
                        "alternate_candidate": bool(self._candidate_alternate),
                        "alternate_candidate_model": alternate_model,
                        "candidate_count": len(calls),
                        "scored_candidates": scored_candidates,
                        "rejected_repeats": rejection_stats.get("repeated_rejected", 0),
                        "repeat_offenders": dict(self._repeat_offenders),
                        "retry_used": retry_used,
                        "anti_repeat_retry": saw_repeats and retry_used,
                        "allow_repeated_reply": allow_repeat,
                        "elapsed_ms": elapsed_ms,
                    }
                }
            )
        response_before_tools = response_text

        # The eligibility check is the one tool the prompt REQUIRES for a
        # question ("do I qualify for Medi-Cal?") rather than merely offers.
        # When the user asked and the winning reply still carries no tool
        # call, the call is injected here, so the checker -- not the model's
        # memory -- answers. Done after response_before_tools is taken, so
        # the alternate is dropped below like any other tool rewrite.
        injected_eligibility_call: Optional[str] = None
        if depth == 0 and response_text:
            injected_eligibility_call = self._eligibility_call_to_inject(
                response_text, scoring_message, chat
            )
            if injected_eligibility_call:
                response_text = injected_eligibility_call

        # Every recursive tool's LLM pass goes through follow_up, which keeps
        # the follow-up's reply and the credit for it, so the turn can credit
        # the model whose reply was delivered. The reply text stays a local
        # of this pass and is never recorded.
        follow_ups: List[Tuple[str, ReplyCredit]] = []

        async def follow_up(
            *args: Any, **kwargs: Any
        ) -> Tuple[Optional[str], Optional[str]]:
            credits: List[ReplyCredit] = []
            text, follow_up_context = await self._call_llm_with_actions(
                *args, credit_out=credits, **kwargs
            )
            if text and credits:
                follow_ups.append((text, credits[-1]))
            return text, follow_up_context

        # Process tool calls via modular tool handlers
        context = context_part or ""

        # Shared kwargs for recursive tools (medicaid, pubmed, doc fetcher).
        # history_for_llm is COPIED: several tools append the current
        # exchange to it in place before their recursive call, so sharing one
        # list let the first tool's appends garble the second tool's view of
        # the conversation.
        tool_kwargs = dict(
            model_backends=model_backends,
            current_message_for_llm=current_message_for_llm,
            previous_context_summary=previous_context_summary,
            history_for_llm=list(history_for_llm) if history_for_llm else [],
            depth=depth,
            is_logged_in=is_logged_in,
            is_professional=is_professional,
            fallback_backends=fallback_backends,
            full_history=full_history,
            user_message_for_scoring=scoring_message,
        )

        appeal_tool = AppealTool(self.send_status_message, self.send_error_message)
        response_text, context, _ = await appeal_tool.handle(
            response_text, context, chat=chat
        )

        # Research tools before the letter tool, so a reply that both
        # searches and asks for the letter drafts it from what the search
        # found (each records its block in _turn_research_found). They join
        # their follow-up onto the reply with a blank line, which keeps a
        # pending letter call parseable; the medicaid tools, after the
        # letter tool, can replace the reply or run their follow-up onto its
        # last line. RxNorm runs before PubMed so the LLM can plug a
        # canonical drug name into a follow-up pubmed_query.
        research_tools = [
            RxNormLookupTool(
                self.send_status_message,
                rxnorm_tools=self.rxnorm_tools,
                call_llm_callback=follow_up,
            ),
            PubMedTool(
                self.send_status_message,
                pubmed_tools=self.pubmed_tools,
                rxnorm_tools=self.rxnorm_tools,
                call_llm_callback=follow_up,
                research_found=self._turn_research_found,
            ),
            ClinicalTrialsTool(
                self.send_status_message,
                clinical_trials_tools=self.clinical_trials_tools,
                call_llm_callback=follow_up,
                research_found=self._turn_research_found,
            ),
        ]
        for i, research_tool in enumerate(research_tools):
            # A tool's follow-up pass can ask for the letter too. While this
            # pass still has research to run, that letter call waits for
            # this pass's letter tool (_defer_letter_calls): drafted in the
            # follow-up, the letter would miss that research, and the
            # turn's one-letter rule would then strip the call here.
            outer_defer = self._defer_letter_calls
            self._defer_letter_calls = outer_defer or any(
                later.detect(response_text) for later in research_tools[i + 1 :]
            )
            try:
                response_text, context, _ = await research_tool.handle(
                    response_text, context, **tool_kwargs
                )
            finally:
                self._defer_letter_calls = outer_defer

        # After AppealTool on purpose too: when a reply carries both calls,
        # the field updates from create_or_update_appeal land first and the
        # generated letter (which reads them) wins the appeal_text. Skipped
        # in a follow-up pass whose parent still has research to run: its
        # letter call is joined onto the parent's reply and runs there.
        if not self._defer_letter_calls:
            generate_letter_tool = GenerateAppealLetterTool(
                self.send_status_message,
                self.send_error_message,
                use_external=self.use_external_models,
                deadline_seconds=self._remaining_letter_deadline(),
                drafted_this_turn=self._turn_drafted_letter,
                use_reserve=not self._turn_wants_fresh_letter,
                research_found=self._turn_research_found,
            )
            response_text, context, _ = await generate_letter_tool.handle(
                response_text, context, chat=chat
            )

        prior_auth_tool = PriorAuthTool(
            self.send_status_message, self.send_error_message
        )
        response_text, context, _ = await prior_auth_tool.handle(
            response_text, context, chat=chat
        )

        # Recursive tools: medicaid eligibility, medicaid info, doc fetcher, ...
        medicaid_elig_tool = MedicaidEligibilityTool(
            self.send_status_message,
            follow_up,
            eligibility_computed=self._eligibility_computed,
        )
        response_text, context, eligibility_handled = await medicaid_elig_tool.handle(
            response_text, context, **tool_kwargs
        )
        if eligibility_handled:
            self._eligibility_tool_ran[0] = True
        if injected_eligibility_call and medicaid_elig_tool.detect(response_text):
            # The injected call is still in the reply: the checker's follow-up
            # pass produced nothing (every model failed, or the tool errored
            # and its syntax was left in place). The person must not see raw
            # tool syntax where the model's own words were, so those words
            # come back -- the prompt's rules still bound them.
            logger.warning(
                f"Chat {chat.id}: injected medicaid_eligibility call produced "
                "no reply; delivering the model's own reply instead"
            )
            response_text = response_before_tools

        medicaid_info_tool = MedicaidInfoTool(self.send_status_message, follow_up)
        response_text, context, _ = await medicaid_info_tool.handle(
            response_text, context, **tool_kwargs
        )

        medicaid_gov_tool = MedicaidGovLookupTool(
            self.send_status_message,
            call_llm_callback=follow_up,
            lookup_count=self._medicaid_gov_lookup_count,
        )
        response_text, context, _ = await medicaid_gov_tool.handle(
            response_text, context, **tool_kwargs
        )

        uspstf_tool = USPSTFLookupTool(self.send_status_message, follow_up)
        response_text, context, _ = await uspstf_tool.handle(
            response_text, context, **tool_kwargs
        )

        doc_fetcher_tool = DocFetcherTool(
            self.send_status_message,
            call_llm_callback=follow_up,
            fetch_count=self._doc_fetch_count,
            chat=self.chat,
        )
        response_text, context, _ = await doc_fetcher_tool.handle(
            response_text, context, **tool_kwargs
        )

        # Checks links work before the model gives them to someone.
        link_check_tool = LinkCheckTool(
            self.send_status_message,
            call_llm_callback=follow_up,
            check_count=self._link_check_count,
        )
        response_text, context, _ = await link_check_tool.handle(
            response_text, context, **tool_kwargs
        )

        # Searches what the user pasted or uploaded (and what fetch_doc
        # stored), so the model can look past the preview it was given.
        document_search_tool = DocumentSearchTool(
            self.send_status_message,
            call_llm_callback=follow_up,
            chat=self.chat,
        )
        response_text, context, _ = await document_search_tool.handle(
            response_text, context, **tool_kwargs
        )

        pa_requirement_tool = PaRequirementLookupTool(
            self.send_status_message,
            call_llm_callback=follow_up,
        )
        response_text, context, _ = await pa_requirement_tool.handle(
            response_text, context, **tool_kwargs
        )

        financial_assistance_tool = FinancialAssistanceTool(
            self.send_status_message,
            call_llm_callback=follow_up,
        )
        response_text, context, _ = await financial_assistance_tool.handle(
            response_text, context, **tool_kwargs
        )

        # Tool processing rewrote the reply (an action/tool flow ran): the
        # raw runner-up no longer corresponds to it, so drop the alternate.
        if depth == 0 and response_text != response_before_tools:
            self._candidate_alternate = None
            self._shadow_runner_up = None
            if turn is not None:
                turn.tool_rewrote = True
                turn.clear_alternate_candidate()

        # The credit for the reply this pass returns: a tool follow-up's
        # when its reply is in it, this pass's own pick otherwise.
        credit = pass_credit
        if response_text != response_before_tools:
            credit = credit_for_delivered_reply(
                pass_credit, follow_ups, response_text or ""
            )
        if credit_out is not None:
            credit_out.append(credit)
        if depth == 0 and turn is not None:
            turn.set_delivered(credit)

        # One count per turn, covering the primary pass AND every recursive
        # tool pass (each ORs into the accumulator above).
        self._record_turn_repeat_metric(depth)

        logger.debug(f"Return with context length {len(context) if context else 0}.")
        return response_text, context

    def _eligibility_note_for_turn(
        self, user_message: Optional[str], is_document: bool
    ) -> str:
        """The system note an eligibility turn appends to the user's message.

        ELIGIBILITY_REQUEST_NOTE when the message asks whether they qualify
        and the checker has no verdict yet; ELIGIBILITY_INTERVIEW_NOTE when a
        check is underway (the tool ran this session, no verdict yet) and the
        message is something else -- usually the answers it asked for. Empty
        otherwise: an upload is never a request, and once the checker has
        produced a verdict the prompt's own rules (re-run with a target_year,
        follow with medicaid_info) are enough.
        """
        if is_document or self._eligibility_computed[0]:
            return ""
        if detect_eligibility_request(user_message):
            return ELIGIBILITY_REQUEST_NOTE
        if self._eligibility_tool_ran[0]:
            return ELIGIBILITY_INTERVIEW_NOTE
        return ""

    def _eligibility_call_to_inject(
        self, response_text: str, user_message: Optional[str], chat: OngoingChat
    ) -> Optional[str]:
        """The medicaid_eligibility call to run in place of ``response_text``,
        or None when the reply should stand.

        Injected only for the chat's FIRST eligibility request, when the
        checker has not run this session and the winning reply carries no
        tool call or action token (the model running any tool, this one
        included, is left to it). A later request is not re-injected: the
        check already ran then, and a bare call would restart the interview
        and discard the answers collected. The injected call carries the
        state when the person's own messages name one -- never the
        IP-derived hint, which is unconfirmed -- and nothing else: the
        checker asks for what it lacks, and the person's other details are
        the model's to parse on the next call.
        """
        if self._eligibility_computed[0] or self._eligibility_tool_ran[0]:
            return None
        request = detect_eligibility_request(user_message)
        if request is None:
            return None
        if count_tool_invocations(response_text) or ACTION_TOKEN_MENTION_RE.search(
            response_text
        ):
            return None
        # The person's own earlier messages, newest first. The current
        # message is pre-persisted before the models are asked, so a copy of
        # it at the tail is skipped. Internal entries are the system's.
        earlier_user_messages = [
            m.get("content") or ""
            for m in reversed(chat.chat_history or [])
            if m.get("role") == "user"
            and not m.get("internal")
            and m.get("content") != user_message
        ]
        if any(detect_eligibility_request(m) for m in earlier_user_messages):
            return None
        # The message's own state wins. One naming two states is ambiguous
        # and gets no state at all -- not an older message's, which may be
        # the state the person just said they left. Only a message naming
        # none falls back to the earlier ones, newest first, under the same
        # rule.
        named = states_mentioned_in(user_message)
        state: Optional[str]
        if len(named) > 1:
            state = None
        elif named:
            state = next(iter(named))
        else:
            state = state_from_user_messages(earlier_user_messages)
        logger.info(
            f"Chat {chat.id}: reply to an eligibility request carried no tool "
            f"call; injecting medicaid_eligibility (state_known={bool(state)})"
        )
        return build_eligibility_call(state)

    async def handle_chat_message(
        self,
        user_message: str,
        iterate_on_appeal: Optional[str] = None,
        iterate_on_prior_auth: Optional[str] = None,
        user: Optional[User] = None,
        is_document: bool = False,
        document_name: Optional[str] = None,
    ):
        """
        Handles an incoming chat message, interacts with LLMs, and manages chat history.

        However the turn ends, one that reached the models and was counted
        in fhi_chat_turns_total leaves its ChatTurn row with the counted
        outcome (chat/turn_record.py describes each ending).
        """
        # Set once the turn is over, however it ends: a long paste stored
        # during the turn starts its background analysis only then.
        turn_over = threading.Event()
        try:
            await self._run_chat_turn(
                user_message,
                iterate_on_appeal=iterate_on_appeal,
                iterate_on_prior_auth=iterate_on_prior_auth,
                user=user,
                is_document=is_document,
                document_name=document_name,
                turn_over=turn_over,
            )
        except asyncio.CancelledError:
            await self._end_cancelled_turn()
            raise
        except Exception:
            await self._end_turn_after_exception()
            raise
        finally:
            turn_over.set()
            # The runner-up text is kept for this turn's shadow scoring only,
            # however the turn ends.
            self._shadow_runner_up = None

    async def _run_chat_turn(
        self,
        user_message: str,
        iterate_on_appeal: Optional[str] = None,
        iterate_on_prior_auth: Optional[str] = None,
        user: Optional[User] = None,
        is_document: bool = False,
        document_name: Optional[str] = None,
        turn_over: Optional[threading.Event] = None,
    ):
        """The turn itself; see handle_chat_message."""
        chat = self.chat
        # A stale alternate from a previous turn must never attach to this
        # turn's reply (early-return paths below don't go through the LLM).
        self._candidate_alternate = None
        # Likewise the model-race record: only a turn that reaches the
        # models gets one (created once the backends are known, below).
        self._turn = None
        self._shadow_runner_up = None
        self._external_delay_seconds = 0.0
        self._reply_gate = None
        # Nor may a previous turn's letter count as this turn's.
        self._turn_drafted_letter[0] = None
        self._turn_research_found.clear()
        self._defer_letter_calls = False
        self._turn_wants_fresh_letter = not is_document and wants_fresh_letter(
            user_message
        )

        # SAFETY: Check for crisis/self-harm indicators in user-authored messages.
        # Skip for document uploads — OCR'd clinical text often contains
        # phrases that match crisis patterns but aren't user distress signals.
        crisis_detected = not is_document and detect_crisis_keywords(user_message)
        if crisis_detected:
            logger.warning(
                f"Crisis keywords detected in chat {chat.id}, providing resources"
            )
            # Send crisis resources as a status/system message first
            # This ensures the user sees help resources immediately
            crisis_response = f"I noticed you might be going through a difficult time. Before we continue, I want to make sure you have access to support:\n\n{CRISIS_RESOURCES}\n\nI'm here to help with health insurance questions, but please reach out to these resources if you need immediate support."
            await self.send_message_to_client(crisis_response)
            # Log the crisis detection for monitoring
            logger.info(f"Crisis resources provided for chat {chat.id}")
            # Add to chat history (transactional merge against the fresh row)
            self.chat = chat = await apersist_chat_turn(
                chat,
                new_messages=[
                    {"role": "user", "content": user_message},
                    {"role": "assistant", "content": crisis_response},
                ],
            )
            # Don't continue with normal processing - let the user respond
            return

        # SAFETY: Check for data-deletion requests in user-authored messages.
        # We can't (and shouldn't) delete data from chat — direct the user to
        # the self-service /remove_data flow which verifies email ownership.
        # Skip for document uploads since OCR'd text often contains the word
        # "delete" out of context.
        if not is_document and detect_delete_data_request(user_message):
            logger.info(
                f"Delete-data request detected in chat {chat.id}, providing self-service link"
            )
            await self.send_message_to_client(DELETE_DATA_RESPONSE)
            # Transactional merge against the fresh row -- background-task
            # updates (summaries, microsite context) can't be clobbered.
            self.chat = chat = await apersist_chat_turn(
                chat,
                new_messages=[
                    {"role": "user", "content": user_message},
                    {"role": "assistant", "content": DELETE_DATA_RESPONSE},
                ],
            )
            return

        # Set when this turn's full text was diverted to document storage (an
        # explicit upload here, or a long paste further down): if every model
        # fails, the turn answers with it instead of an error frame. The
        # content is stored and being analyzed, so "all models are
        # experiencing issues, try again" would be unhelpful and misleading.
        stored_content_ack: Optional[str] = None

        # Handle document uploads: store separately and replace with marker in chat
        if is_document and user_message:
            # Client-supplied name: sanitize so a newline inside a filename
            # can't break the single-line marker built around it below.
            doc_name = sanitize_document_name(document_name) or "uploaded_document"
            char_count = len(user_message)
            logger.info(
                f"Document uploaded in chat {chat.id} "
                f"(name_chars={len(doc_name)}, {char_count} chars)"
            )

            denial_context = await self._denial_context_for_chat(chat)

            uploaded_doc = await process_uploaded_document(
                chat=chat,
                document_name=doc_name,
                full_text=user_message,
                denial_context=denial_context,
            )
            # Re-uploading identical content dedupes to the earlier document:
            # name the document that exists (sanitized -- legacy rows may
            # predate the name sanitization).
            doc_name = sanitize_document_name(uploaded_doc.document_name) or doc_name
            # The variants tell the model how to read the upload, by the name
            # it is stored under.
            document_name = doc_name

            user_message = (
                f"I've uploaded a document: {doc_name} ({char_count:,} characters). "
                f"The document is being analyzed and its contents are available for reference."
            )
            await self.send_status_message(
                f"Document received: {doc_name}. Analyzing content in background..."
            )
            stored_content_ack = (
                f"I've received your document {doc_name} ({char_count:,} characters) "
                f"and I'm reading through it in the background. I couldn't put "
                f"together a full reply on this pass — ask me a question about the "
                f"document, or tell me what you'd like to do next (for example "
                f'"summarize it" or "help me draft an appeal from it").'
            )

        # Check if this is a new chat BEFORE any linking modifies chat_history
        is_new_chat = not bool(chat.chat_history)

        # Load microsite context on first interaction (before linking may return early)
        # Attribution-only slugs (e.g. the medicaid-eligibility funnel) are
        # persisted for attribution but by design have no Microsite entry to
        # load context from -- warning on them made every legitimate funnel
        # visitor look like an invalid/attacker-supplied slug in the logs.
        if (
            is_new_chat
            and chat.microsite_slug
            and chat.microsite_slug not in ATTRIBUTION_ONLY_SLUGS
        ):
            try:
                microsite = get_microsite(chat.microsite_slug)
                if microsite:

                    async def fetch_microsite_context():
                        """Fetch microsite context including RAG evidence."""
                        try:
                            # Send status message if PubMed search is available
                            if microsite.pubmed_search_terms:
                                safe_procedure = str(microsite.default_procedure)[:100]
                                await self.send_status_message(
                                    f"Searching medical literature for {safe_procedure}..."
                                )

                            # Fetch combined context (extralinks + PubMed) and RAG in parallel
                            combined_awaitable = microsite.get_combined_context(
                                pubmed_tools=(
                                    self.pubmed_tools
                                    if microsite.pubmed_search_terms
                                    else None
                                ),
                                max_extralink_docs=5,
                                max_extralink_chars=2000,
                                max_pubmed_terms=3,
                                max_pubmed_articles=20,
                            )

                            # Build a denial-like query from microsite info
                            rag_query_parts = [microsite.default_procedure]
                            if microsite.default_condition:
                                rag_query_parts.append(microsite.default_condition)
                            if microsite.common_denial_reasons:
                                rag_query_parts.append(
                                    microsite.common_denial_reasons[0]
                                )
                            rag_query = " - ".join(rag_query_parts)

                            # Try to get state from a linked denial if available
                            rag_state = None
                            if await chat.appeals.aexists():
                                # select_related caches for_denial so the
                                # attribute access below stays async-safe
                                # without a bridge.
                                appeal = await chat.appeals.select_related(
                                    "for_denial"
                                ).afirst()
                                if appeal and appeal.for_denial:
                                    rag_state = appeal.for_denial.state

                            rag_awaitable = get_rag_context_for_denial(
                                denial_text=rag_query,
                                state=rag_state,
                            )

                            results = await asyncio.gather(
                                combined_awaitable,
                                rag_awaitable,
                                return_exceptions=True,
                            )

                            combined_context = (
                                results[0] if isinstance(results[0], str) else None
                            )
                            rag_context = (
                                results[1] if isinstance(results[1], str) else None
                            )

                            all_context_parts = []
                            if combined_context:
                                all_context_parts.append(combined_context)
                            if rag_context:
                                all_context_parts.append(
                                    f"Medical guidelines and regulations:\n{rag_context}"
                                )
                                logger.info(
                                    f"RAG context added to chat for microsite {microsite.slug}"
                                )

                            if all_context_parts:
                                full_context = "\n\n".join(all_context_parts)
                                microsite_entry = f"Microsite context:\n{full_context}"
                                # Store via the transactional helper: this
                                # background task races the main turn's
                                # persist, and a read-modify-asave here was a
                                # classic lost-update writer. The helper also
                                # keeps the placeholder-safety rule (own entry
                                # rather than appending to a placeholder tag).
                                await apersist_microsite_context(chat, microsite_entry)

                                logger.info(
                                    f"Stored microsite context for {microsite.slug} in chat"
                                )

                            # Send completion message if PubMed search was performed
                            if microsite.pubmed_search_terms:
                                await self.send_status_message(
                                    "Medical literature search complete"
                                )
                        except Exception as e:
                            logger.opt(exception=True).warning(
                                f"Error loading microsite context: {type(e).__name__}"
                            )

                    await fire_and_forget_in_new_threadpool(fetch_microsite_context())
                else:
                    logger.warning(
                        f"Could not find microsite for slug {chat.microsite_slug}"
                    )
            except Exception as e:
                logger.warning(
                    f"Error loading microsite for chat {chat.id}: {type(e).__name__}"
                )

        # Check for policy document analysis request
        if _detect_policy_analysis_request(user_message):
            await self._handle_policy_analysis(chat, user_message)
            return

        # Handle chat ↔ appeal/prior auth linking if requested

        link_message = None
        user_facing_message = None
        # Note: We intentionally do NOT send the link message to the LLM/model immediately.
        # This allows the user to drive the next step, and avoids confusing the model with system state changes.
        # Also we require their is a pro user to enable linking.
        if iterate_on_appeal and user:
            await self.send_status_message("Linking appeal into chat")
            appeal = await database_sync_to_async(Appeal.get_optional_for_user)(
                user, id=iterate_on_appeal
            )
            if not appeal:
                await self.send_error_message(
                    "Appeal not found, or you do not have permission to access it."
                )
                return
            appeal_details = await database_sync_to_async(appeal.details)()
            if appeal.chat_id != chat.id:
                appeal.chat = chat
                # Only this field: a full save would write back the document
                # this copy was read with, over one assembled since.
                await appeal.asave(update_fields=["chat", "mod_date"])
                link_message = f"Linked this chat to Appeal #{appeal.id} -- help the user iterate on {appeal_details}"
                user_facing_message = "I've linked this chat to your appeal. How can I help you iterate on it?"
            else:
                link_message = f"This chat is already linked to Appeal #{appeal.id} -- the current appeal text is {appeal_details}, help the user iterate on it"
                user_facing_message = "This chat is already linked to your appeal. How can I help you with it?"
        if iterate_on_prior_auth and user:
            await self.send_status_message(
                "Linking prior authorization request into chat"
            )
            prior_auth = await database_sync_to_async(
                PriorAuthRequest.get_optional_for_user
            )(user, id=iterate_on_prior_auth)
            if not prior_auth:
                await self.send_error_message(
                    "Prior Auth Request not found or you do not have permission to access it."
                )
                return
            # PriorAuthRequest.details() only reads local columns (unlike
            # Appeal.details(), which walks relations) — no bridge needed.
            prior_auth_details = prior_auth.details()
            if prior_auth.chat_id != chat.id:
                prior_auth.chat = chat
                await prior_auth.asave()
                link_message = f"Linked this chat to Prior Auth Request #{prior_auth.id}, details are {prior_auth_details}"
                user_facing_message = "I've linked this chat to your prior authorization request. How can I help you with it?"
            else:
                link_message = f"This chat is already linked to Prior Auth Request #{prior_auth.id}, current details are {prior_auth_details}"
                user_facing_message = "This chat is already linked to your prior authorization request. How can I help you with it?"
        if link_message and user_facing_message:
            await asyncio.sleep(0.01)
            # Transactional merge against the fresh row (see apersist_chat_turn).
            # The link note is context for the LLM, not something the user
            # typed: flag it internal so replays don't render it as a user
            # bubble (see chat_persistence.is_internal_history_message).
            self.chat = chat = await apersist_chat_turn(
                chat,
                new_messages=[
                    {"role": "user", "content": link_message, "internal": True},
                    {"role": "assistant", "content": user_facing_message},
                ],
            )
            await self.send_message_to_client(user_facing_message)
            return

        # Get primary and fallback models based on user preference, and the
        # chat routing policy (ml/chat_policy.py): the default unless it is
        # switched on, readable and fresh. It can only narrow the outside
        # models, and none are asked without the person's consent.
        policy = await aget_chat_policy()
        if policy.narrows_nothing:
            primary_models, fallback_models = ml_router.get_chat_backends_with_fallback(
                use_external=self.use_external_models
            )
        else:
            primary_models, fallback_models = ml_router.get_chat_backends_with_fallback(
                use_external=self.use_external_models, policy=policy
            )
            if self.use_external_models:
                self._external_delay_seconds = ml_router.chat_external_delay(policy)
        if not primary_models:
            await self.send_error_message(
                "Sorry, no language models are currently available."
            )
            return
        self._turn = TurnRecord.start(
            use_external=self.use_external_models,
            primary_models=primary_models,
            fallback_models=fallback_models,
        )

        # Refresh from the DB so background-task updates (summaries, microsite
        # context) are visible for this LLM call. A full refetch is safe here:
        # every path that mutated chat state above either persisted through
        # the transactional helper (and rebound self.chat) or returned early.
        try:
            self.chat = chat = await OngoingChat.objects.aget(id=chat.id)
        except OngoingChat.DoesNotExist:
            logger.warning(f"Chat {chat.id} vanished before LLM call; keeping copy")

        current_llm_context = None
        if chat.summary_for_next_call and len(chat.summary_for_next_call) > 0:
            current_llm_context = chat.summary_for_next_call[-1]
            # Include the previous context summary so the model has continuity
            # across summarization boundaries (e.g. microsite context, PubMed).
            if len(chat.summary_for_next_call) > 1:
                prev_summary = chat.summary_for_next_call[-2]
                if prev_summary and str(prev_summary).strip():
                    # Built from context_manager's exported labels: its
                    # strip_previous_summary_blocks recognizes these exact
                    # strings as block boundaries, so a wording tweak here
                    # would silently break the strip.
                    current_llm_context = (
                        f"{PREVIOUS_SUMMARY_WRAPPER_LABEL}\n{prev_summary}\n\n"
                        f"{MOST_RECENT_SUMMARY_WRAPPER_LABEL}\n{current_llm_context}"
                    )
            # Bound the accreted context: summaries nest labels over long
            # chats ("Earlier conversation summary: ... Additional context:
            # ...") and an unbounded blob both crowds out the actual history
            # and degrades weaker models into replaying old turns.
            current_llm_context = bound_summary_context(
                current_llm_context,
                int(_env_float("FHI_CHAT_MAX_SUMMARY_CHARS", 6000.0)),
            )

        # Long paste (not an explicit upload -- those were stored above):
        # preserve the full original in document storage and switch
        # history/scoring to a compact marker, so we neither bloat
        # chat_history nor fan the huge text out to every backend. Stored
        # BEFORE the variants are built, so the marker names the document
        # storage resolved to (an identical re-paste reuses the earlier one).
        # Never patch the name into built variants instead: the truncated
        # variant's text IS the raw paste, which may contain that name.
        if is_long_paste(user_message, is_document=is_document):
            paste_name = paste_document_name(document_name)
            # Sizes only: the name is client-supplied and may identify the
            # person.
            logger.info(
                f"Long pasted message in chat {chat.id}: storing "
                f"{len(user_message)} chars for reference "
                f"(name_chars={len(paste_name)})"
            )
            # Analyzed only once this turn is over: fanning the chunk
            # summaries out now would compete with the user's own turn for
            # the same backends -- on internal-only deployments that
            # self-inflicted contention helped time out exactly the turns
            # that deliver a long paste.
            stored = await process_uploaded_document(
                chat=chat,
                document_name=paste_name,
                full_text=user_message,
                denial_context=await self._denial_context_for_chat(chat),
                summarize_after=turn_over,
            )
            document_name = stored.document_name

        # Build message variants: the original/primary path plus lower-scored
        # long-message and weird-Unicode alternatives. A normal short message
        # yields a single primary_original variant, so the wrapped input, stored
        # history, and scoring stay identical to sending the raw message.
        message_variants = prepare_user_message_variants(
            user_message,
            is_document=is_document,
            document_name=document_name,
        )

        long_paste_variant = next(
            (v for v in message_variants if v.metadata.get("store_full_text")),
            None,
        )
        # An upload or a stored long paste leaves only a marker naming the
        # stored document, which the reply check cannot read a question from.
        typed_message = not is_document and long_paste_variant is None
        # Shadow scoring reads the person's message against the reply. An
        # upload or a stored long paste leaves only a marker naming the
        # stored document, so those turns are never shadow scored.
        shadow_message_ok = not is_document and long_paste_variant is None
        if long_paste_variant is not None and not is_document:
            char_count = long_paste_variant.metadata.get(
                "char_count", len(user_message)
            )
            doc_name = long_paste_variant.metadata.get(
                "document_name",
                f"pasted_message_{int(timezone.now().timestamp())}.txt",
            )
            await self.send_status_message(
                f"Long message received ({char_count:,} chars). "
                f"Stored for reference and analyzing in background..."
            )
            # From here on, history + scoring use the compact marker.
            user_message = long_paste_variant.display_text or user_message
            stored_content_ack = (
                f"I've received your message — it's a long one (~{char_count:,} "
                f"characters), so I saved the full text as {doc_name} and I'm "
                f"reading through it in the background. I couldn't put together a "
                f"full reply on this pass. You don't need to paste it again — just "
                f"tell me what you'd like me to do with it (for example "
                f'"summarize this denial letter" or "help me draft an appeal"), or '
                f"ask about a specific part."
            )

        # A Medicaid/Medicare eligibility turn gets a system note after the
        # message (both branches below): start the check with the tool, or
        # send the new answers back through it. Read off the RAW message,
        # like the terse-reply bridge, before any wrapping.
        eligibility_note = self._eligibility_note_for_turn(user_message, is_document)

        # Determine how to wrap a variant's text for the LLM (intro template on
        # new chats, delete-data instruction on ongoing turns), then apply it to
        # every variant. The trial banner is a one-time side effect for new chats.
        if is_new_chat:
            if self.is_trial_professional:
                trial_banner = {
                    "role": "system",
                    "content": "⚠️ You're using a free trial version. Responses may be slower, and features like linked appeals and prior auths require a full professional account.\n\nWant full access? [Create a free account →](/signup)",
                    "timestamp": timezone.now().isoformat(),
                }
                # We don't add the trial banner to the history since it needs to
                # go user -> agent -> user.
                await self.send_json_message_func(trial_banner)

            user_info_str = await self._get_user_info()
            template = get_intro_template(self.chat.chat_type)

            def wrap_for_llm(text: str) -> str:
                return (
                    template.format(user_info=user_info_str, message=text)
                    + eligibility_note
                )

        else:
            # Terse-reply bridge: short answers like "CA" or "yes 2 people"
            # right after we asked a question are exactly where models fell
            # into re-asking loops -- they'd ignore the terse reply and
            # re-send the previous message. Make the linkage explicit so the
            # model treats the reply as the answer to its own question.
            terse_bridge = ""
            stripped_message = (user_message or "").strip()
            if (
                stripped_message
                and len(stripped_message) <= TERSE_REPLY_MAX_CHARS
                and not is_document
            ):
                last_assistant_reply = next(
                    (
                        m.get("content")
                        for m in reversed(chat.chat_history or [])
                        if m.get("role") == "assistant" and m.get("content")
                    ),
                    None,
                )
                if last_assistant_reply and "?" in last_assistant_reply:
                    terse_bridge = (
                        "\n\n[Note from the system, not the user: this short "
                        "reply answers the question(s) in your previous "
                        "message. Combine it with the conversation history "
                        "and take the next step -- do not re-ask questions it "
                        "answers and do not repeat your previous message.]"
                    )

            def wrap_for_llm(text: str) -> str:
                # Re-inject the delete-data handoff instruction on every ongoing
                # turn. The intro template (which contains it) only fires for new
                # chats, so without this the sentinel fallback would silently
                # stop working past the first message.
                return (
                    f"{DELETE_DATA_INSTRUCTION}\n\n{text}{terse_bridge}"
                    f"{eligibility_note}"
                )

        llm_message_variants = [
            replace(v, text_for_llm=wrap_for_llm(v.text_for_llm))
            for v in message_variants
        ]
        # Prefer the primary variant for the single-message fields (recursion,
        # tool calls); fall back to the best alternative for long pastes.
        primary_variant = next(
            (v for v in llm_message_variants if v.kind == "primary_original"),
            llm_message_variants[0],
        )
        llm_input_message = primary_variant.text_for_llm

        # Prepare history for LLM using the context manager
        # This handles truncation, summarization, and full history preservation
        (
            history_for_llm,
            full_history_for_llm,
            summarized_context,
        ) = await prepare_history_for_llm(
            chat_history=chat.chat_history,
            existing_summary=current_llm_context,
            summarize_callback=self.send_status_message,
        )

        # Summary entries added this turn. Persistence appends these to the
        # FRESH row inside a transaction (apersist_chat_turn), so we track
        # them separately from the in-memory list, which may be stale.
        turn_summaries: List[Optional[str]] = []

        # Store the updated summary if it changed
        if should_store_summary(chat.summary_for_next_call, summarized_context):
            if not chat.summary_for_next_call:
                chat.summary_for_next_call = []
            chat.summary_for_next_call.append(summarized_context)
            turn_summaries.append(summarized_context)
            logger.info(f"Stored updated summary for chat {chat.id}")

        final_response_text = None
        final_context_part = None

        # Inject uploaded document context into the LLM call. Guarded: a
        # failure searching stored documents must degrade to "no doc context"
        # rather than kill the whole turn. A stored long paste only lists the
        # documents: its message is now the marker, whose words ("pasted",
        # "stored", "reference") would pick sections at random, and the
        # model already has the paste's beginning and end -- it searches the
        # rest with search_documents.
        doc_context_str = None
        try:
            doc_context_str = await get_document_context_for_message(
                chat.id, user_message if long_paste_variant is None else ""
            )
        except Exception as e:
            logger.warning(
                f"Skipping document context for chat {chat.id}: {type(e).__name__}"
            )
        if doc_context_str:
            summarized_context = (
                f"{doc_context_str}\n\n{summarized_context}"
                if summarized_context
                else doc_context_str
            )

        # Transient IP-derived location hint (never persisted): lets the
        # model skip the "which state are you in?" round-trip when the guess
        # is right, while the wording keeps it explicitly unconfirmed so the
        # model verifies rather than assumes when the state matters.
        if self.state_hint:
            state_hint_context = (
                f"Possible user location based on network information "
                f"(an UNCONFIRMED guess that can be wrong, e.g. VPNs or "
                f"shared networks): {self.state_hint}. If the user's state "
                f"matters for your answer (for example Medicaid questions), "
                f"confirm it with the user -- for instance 'It looks like "
                f"you might be in {self.state_hint}, is that right?' -- "
                f"instead of assuming. Do NOT put this guess in your context "
                f"summary unless the user confirms it: the summary is stored "
                f"with the chat, and an unconfirmed network-derived location "
                f"must not be."
            )
            summarized_context = (
                f"{summarized_context}\n\n{state_hint_context}"
                if summarized_context
                else state_hint_context
            )

        if self.is_trial_professional:
            await asyncio.sleep(0.5)  # Half a second delay for trial users.

        # Note: Medicaid queries are now handled through the tool calling system
        # The model can call the medicaid_info tool when needed using the format:
        # **medicaid_info {"state": "StateName", "topic": "", "limit": 5}**
        # (The double asterisks around the entire tool call are required)
        # USPSTF preventive recommendations: **uspstf_lookup {"query": "...", "grade": "A"}**

        # Persist the user's message BEFORE generation. Channels cancels the
        # consumer's coroutine on disconnect, and persistence used to happen
        # only after the LLM returned -- so a network blip mid-turn silently
        # erased the user's message from history (CancelledError skips the
        # failure-path persist too). The final persist below merges against
        # fresh state with tail-dedup, so this never duplicates the message.
        # Deliberately NOT rebinding self.chat/chat: scoring and history prep
        # treat chat.chat_history as the PRE-turn history (the current
        # message travels separately). Guarded: persistence problems must
        # not block the turn -- worst case we fall back to the old
        # persist-at-end behavior.
        # Once pre-persisted, the end-of-turn persists must NOT resubmit the
        # user message: with two connections racing on one chat, the other
        # turn's pre-persist can merge into this message ("A" -> "A B"), and
        # resubmitting "A" against that merged tail would append it AGAIN
        # ("A B A") instead of deduping.
        user_message_prepersisted = False
        if user_message and user_message.strip():
            try:
                await apersist_chat_turn(
                    chat,
                    new_messages=[{"role": "user", "content": user_message}],
                )
                user_message_prepersisted = True
            except OngoingChat.DoesNotExist:
                logger.warning(
                    f"Chat {chat.id} vanished before the turn started; "
                    f"continuing unpersisted"
                )
            except Exception:
                logger.opt(exception=True).warning(
                    f"Could not pre-persist user message for chat {chat.id}; "
                    f"continuing (will persist at turn end)"
                )

        # Debug visibility: show exactly what is being sent to the backend
        # model for this turn. Gated upstream (settings.DEBUG or staff), and
        # the content is the requesting user's own conversation, so sending
        # it back over their socket exposes nothing new. Also logged
        # server-side (sizes only -- message content is PHI).
        if self.debug_llm:
            debug_payload = {
                "message_for_llm": llm_input_message,
                "context_summary": summarized_context,
                "history_message_count": len(history_for_llm),
                "full_history_message_count": (
                    len(full_history_for_llm) if full_history_for_llm else 0
                ),
                "message_variants": [v.kind for v in llm_message_variants],
                "state_hint": self.state_hint,
            }
            await self.send_json_message_func({"debug_llm_input": debug_payload})
        logger.debug(
            f"Chat {chat.id}: sending turn to LLM "
            f"(message_chars={len(llm_input_message)}, "
            f"context_chars={len(summarized_context) if summarized_context else 0}, "
            f"history_msgs={len(history_for_llm)}, "
            f"full_history_msgs={len(full_history_for_llm) if full_history_for_llm else 0})"
        )

        # Overall wall-clock budget for this turn's LLM + tool work, plus a
        # heartbeat so the user (and any idle-reaping proxy between us) sees
        # traffic while a long turn is still working. Without the budget a
        # wedged backend chain could hold the turn open indefinitely with the
        # client showing a spinner forever.
        turn_budget = _env_float("FHI_CHAT_TURN_BUDGET", 150.0)
        turn_timed_out = False
        # The live Jev check on our first usable reply (chat/reply_gate.py):
        # only with the person's consent to outside models, for a typed
        # message, and while one of our own models is selectable.
        self._reply_gate = gate_for_turn(
            chat.id,
            external_allowed=self.use_external_models,
            typed_message=typed_message,
            ours_selectable=ml_router.chat_internal_selectable,
        )
        # The model a crucial moment is compared with, reserved in the
        # checked pass: only while the chat has a side-by-side left.
        side_by_side_backend: Optional[RemoteModelLike] = None
        if self._reply_gate is not None and await self._side_by_side_allowed(chat):
            side_by_side_backend = ml_router.chat_side_by_side_model()
        # The models are asked from here on, so an exception escaping the
        # turn now counts it as failed (see _end_turn_after_exception).
        if self._turn is not None:
            self._turn.reached_models = True
        # Exception class name only, for the failure log below.
        turn_error: Optional[str] = None
        # A turn can also end because the user left. That is not a generation
        # failure and must not be counted, reported or apologised for -- see
        # the failure branch below.
        client_hung_up = False
        # Recorded so the letter tool can clamp its generation deadline to
        # what is actually left of this budget (see
        # _remaining_letter_deadline).
        self._turn_deadline = time.monotonic() + turn_budget
        heartbeat_task = asyncio.create_task(self._turn_heartbeat())
        try:
            response_text, context_part = await asyncio.wait_for(
                self._call_llm_with_actions(
                    primary_models,
                    llm_input_message,
                    summarized_context,
                    history_for_llm,
                    is_logged_in=(self.user is not None and self.user.is_authenticated),
                    is_professional=self.is_professional or self.is_trial_professional,
                    fallback_backends=fallback_models if fallback_models else None,
                    full_history=full_history_for_llm,  # Also try with full history if model supports it
                    user_message_for_scoring=user_message,
                    message_variants=llm_message_variants,
                    side_by_side_backend=side_by_side_backend,
                ),
                timeout=turn_budget,
            )

            if response_text and response_text.strip():
                cleaned = _clean_reply(response_text)
                if llm_requested_delete_handoff(cleaned):
                    logger.info(
                        f"LLM emitted delete-data sentinel in chat {chat.id}, swapping in canned response"
                    )
                    cleaned = DELETE_DATA_RESPONSE
                final_response_text = cleaned
                final_context_part = context_part
                # Observability for the loop-prevention ladder: a delivered
                # reply that STILL repeats a recent reply means every rung
                # (hard rejection, anti-repeat retry) produced only repeats.
                # Should stay rare -- alert on this counter growing.
                repeats = bool(
                    final_response_text
                    and not user_requested_repeat(user_message)
                    and find_repeated_reply(
                        final_response_text, chat.chat_history, user_message
                    )
                )
                if repeats and stored_content_ack:
                    # A stored-content turn has a better last resort than a
                    # repeat (which here would be the user's own marker, or
                    # our previous reply, echoed back): its acknowledgment.
                    # It goes out as the turn's reply -- the models did
                    # answer, so the turn counts "ok", not as a failure.
                    record_chat_repeat("replaced_by_stored_content_ack")
                    logger.warning(
                        f"Chat {chat.id}: every anti-repeat rung produced only "
                        f"repeats on a stored-content turn; sending the "
                        f"stored-content acknowledgment instead"
                    )
                    final_response_text = stored_content_ack
                    final_context_part = None
                    # No model answer may sit beside it as an "alternate".
                    self._candidate_alternate = None
                elif repeats:
                    record_chat_repeat("delivered_repeat")
                    if self._turn is not None:
                        self._turn.delivered_repeat = True
                    logger.warning(
                        f"Chat {chat.id}: delivering a reply that repeats a "
                        f"recent reply (all anti-repeat rungs exhausted)"
                    )
        except asyncio.TimeoutError:
            if self._client_gone:
                # The heartbeat saw the user leave, then the model ran out
                # the clock. Reporting that as a timeout logged an ERROR (a
                # Sentry issue) for a hangup and counted the one turn under
                # both "timeout" and "client_gone" (review). The failure
                # branch below records it once, as the departure it was.
                client_hung_up = True
                logger.warning(
                    f"Chat {chat.id}: turn budget ran out after the client "
                    f"left; abandoning the turn"
                )
            else:
                logger.error(
                    f"Chat turn exceeded its {turn_budget:.0f}s budget for chat "
                    f"{chat.id}; giving up on this turn"
                )
                # Recorded here as "timeout"; the shared failure branch below
                # checks this flag so the same turn isn't also counted "failed".
                turn_timed_out = True
                self._count_turn("timeout")
        except Exception as e:
            # The status/heartbeat frames this turn writes go down the same
            # socket as the reply, so a user who closes the tab mid-turn
            # surfaces here as a failed generation. It isn't one: nothing
            # broke and nobody is waiting. isinstance, not a type sniff of
            # e: this try also wraps every tool handler and model call, and
            # a "connection reset by peer" out of Postgres or a model
            # backend is a real failure that the user (still here) must be
            # told about (review). A departure seen by a send that something
            # else swallowed is in self._client_gone, checked below.
            if isinstance(e, ClientGone):
                client_hung_up = True
                logger.warning(
                    f"Chat {chat.id}: client disconnected mid-turn; "
                    f"abandoning the turn"
                )
            else:
                turn_error = type(e).__name__
                logger.opt(exception=True).error(
                    f"Chat generation failed for chat {chat.id}: {turn_error}"
                )
                logger.debug(
                    f"Models tried for failed chat {chat.id}: {primary_models}"
                )
        finally:
            heartbeat_task.cancel()
            # Backstop for the once-per-turn loop metric. The depth-0 exits
            # inside _call_llm_with_actions record it themselves, but a tool
            # handler raising -- or the turn budget above firing -- unwinds
            # past them, losing the metric for a turn that DID reject
            # repeats. The helper clears its own flag, so this no-ops
            # whenever the turn already recorded.
            self._record_turn_repeat_metric(0)

        if final_response_text:
            if should_store_summary(chat.summary_for_next_call, final_context_part):
                if not chat.summary_for_next_call:
                    chat.summary_for_next_call = []
                chat.summary_for_next_call.append(final_context_part)
                turn_summaries.append(final_context_part)

            # If model didn't return a context summary, store a placeholder and
            # fire a background task to generate one
            background_summary_task = None
            if final_response_text and not final_context_part:
                if not chat.summary_for_next_call:
                    chat.summary_for_next_call = []
                # The counter only needs to make the placeholder tag unique;
                # +2 accounts for the user/assistant pair persisted below.
                history_len = (len(chat.chat_history) if chat.chat_history else 0) + 2
                placeholder = make_placeholder(history_len)
                chat.summary_for_next_call.append(placeholder)
                turn_summaries.append(placeholder)
                background_summary_task = background_generate_summary(
                    chat.id, placeholder
                )

            # Persist against the fresh row (transactional re-read + merge) so
            # concurrent writers -- background summaries, the microsite fetch,
            # a second tab -- can't be clobbered by this stale in-memory
            # object. Duplicate detection and consecutive-user-message merging
            # happen in the helper, against the fresh tail. Rebind to the
            # merged row so later turns and replays see the true state.
            # Guarded: the chat row can vanish mid-turn (data deletion); the
            # user still gets the generated reply, it just isn't persisted.
            try:
                # The user message is only resubmitted when the pre-persist
                # failed -- see user_message_prepersisted above for why.
                end_of_turn_messages = [
                    {"role": "assistant", "content": final_response_text}
                ]
                if not user_message_prepersisted:
                    end_of_turn_messages.insert(
                        0, {"role": "user", "content": user_message}
                    )
                self.chat = chat = await apersist_chat_turn(
                    chat,
                    new_messages=end_of_turn_messages,
                    new_summaries=turn_summaries,
                )
            except OngoingChat.DoesNotExist:
                logger.warning(
                    f"Chat {chat.id} vanished before the turn could be "
                    f"persisted; delivering the reply unpersisted"
                )
                background_summary_task = None

            # Launch background summary after save so the task can read the latest history
            if background_summary_task is not None:
                await fire_and_forget_in_new_threadpool(background_summary_task)
            if self._client_gone:
                # The reply is generated and persisted above, so a reconnect
                # replays it; there is just nobody here to send it to.
                logger.info(
                    f"Chat {chat.id}: reply persisted but not sent; the "
                    f"client left mid-turn"
                )
                await self._end_turn_client_gone()
                return
            # Side-by-side alternate answer (ChatGPT-style "here's another
            # take"): cleaned like the primary, dropped if cleaning leaves it
            # too similar to what we're already sending. Ephemeral -- only
            # the primary reply is persisted, so replays show one answer.
            alternate_content = self._candidate_alternate
            self._candidate_alternate = None
            if alternate_content:
                alt_cleaned = _clean_reply(alternate_content)
                # A runner-up that also asked for the delete-data handoff must
                # never be shown: the primary gets swapped for the approved
                # DELETE_DATA_RESPONSE, so an unswapped alternate would sit
                # beside it either leaking the raw sentinel or making
                # model-authored promises about deleting the user's data.
                if alt_cleaned and llm_requested_delete_handoff(alt_cleaned):
                    logger.info(
                        f"Chat {chat.id}: dropping alternate that requested the "
                        f"delete-data handoff"
                    )
                    alt_cleaned = ""
                if (
                    alt_cleaned
                    and alternate_is_presentable(
                        alt_cleaned,
                        final_response_text,
                        chat_history=chat.chat_history,
                        current_message=user_message,
                    )
                    and await self._side_by_side_allowed(chat)
                ):
                    alternate_content = alt_cleaned
                    self._side_by_sides_shown = (self._side_by_sides_shown or 0) + 1
                    record_chat_alternate_offered()
                    if self._turn is not None:
                        self._turn.offer_alternate()
                    logger.info(f"Chat {chat.id}: offering an alternate answer")
                else:
                    alternate_content = None
            turn = self._turn
            turn_id = str(turn.turn_id) if turn is not None else None
            runner_up_for_shadow, self._shadow_runner_up = self._shadow_runner_up, None
            try:
                await self.send_message_to_client(
                    final_response_text,
                    alternate_content=alternate_content,
                    turn_id=turn_id,
                )
            except ClientGone:
                # The reply itself was the first write to find the socket
                # closed -- a fast turn, or a tab closed after the last
                # status frame. Counting "ok" before this send filed exactly
                # those hangups as successes (review). The reply is persisted
                # above, so a reconnect still replays it.
                logger.info(
                    f"Chat {chat.id}: reply persisted but not delivered; the "
                    f"client left as it was sent"
                )
                await self._end_turn_client_gone()
                return
            except BaseException:
                # Any other send failure, or a cancellation, is counted "ok"
                # as it always was: the reply was generated and saved, and
                # handle_chat_message still leaves the row.
                self._count_turn("ok")
                raise
            self._count_turn("ok")
            # Awaited, not fire-and-forget: channels handles one frame at a
            # time per connection, so this row exists before the person's
            # side-by-side pick for it can arrive.
            recorded = await self._write_turn_record("ok")
            # Only once the reply is out and its row exists: the scores land
            # on that row. Starts a background task at most, never waits.
            if recorded and shadow_message_ok:
                self._start_shadow_scoring(
                    turn,
                    user_message,
                    final_response_text,
                    alternate_content,
                    runner_up_for_shadow,
                )
        else:
            # The turn failed after the user already committed their message:
            # persist it anyway so a reconnect/replay doesn't erase what they
            # typed (previously the whole turn was dropped on failure). Only
            # resubmitted when the pre-persist failed -- see
            # user_message_prepersisted above.
            try:
                self.chat = chat = await apersist_chat_turn(
                    chat,
                    new_messages=(
                        []
                        if user_message_prepersisted
                        else [{"role": "user", "content": user_message}]
                    ),
                    new_summaries=turn_summaries,
                )
            except Exception:
                logger.opt(exception=True).error(
                    f"Could not persist user message for failed turn in chat {chat.id}"
                )
            if client_hung_up or self._client_gone:
                # The user's message is persisted above, so a reconnect
                # replays it. Everything below reports "a user got NOTHING",
                # which is only true when there was a user left to get it:
                # counting, paging and apologising to an absent client turned
                # every closed tab into four separate Sentry issues, one of
                # them fingerprinted by the message text itself.
                logger.info(
                    f"Chat {chat.id}: turn abandoned because the client left; "
                    f"not counted as a generation failure"
                )
                # Still counted, under its own outcome: the thing worth
                # alerting on is the RATE of hangups climbing (which would
                # mean we got slow, or a proxy started reaping sockets), and
                # that is a metric question, not one issue per user.
                await self._end_turn_client_gone()
                return

            # Letter-draft rescue: when the failed turn was asking us to
            # draft the appeal letter and the chat is linked to an appeal
            # with real denial context, route the request to the dedicated
            # appeal-generation pipeline instead of erroring out. It fails
            # differently from chat (no repeat-rejection scoring, its own
            # backend ladder), its specialized static templates need no
            # model at all, and a precomputed ProposedAppeal reserve is
            # served straight from the DB -- so "every chat model failed"
            # does not mean the letter is out of reach.
            fallback_reply: Optional[str] = None
            letter_appeal = None
            # A letter this turn's tool already drafted qualifies whatever
            # the message said (e.g. a bare "yes" to the model's offer to
            # draft one): it is already on the appeal, and an error reply
            # would hide it.
            letter_request = (
                looks_like_letter_request(user_message)
                or self._turn_drafted_letter[0] is not None
            )
            if letter_request:
                # One lookup for both the fallback attempt and the
                # appeal-page link in the error message below.
                try:
                    letter_appeal = await self._linked_appeal_for_letter_fallback()
                except Exception:
                    logger.opt(exception=True).warning(
                        f"Could not look up linked appeal for chat {chat.id}"
                    )
                if letter_appeal:
                    fallback_reply = await self._attempt_letter_fallback_reply(
                        letter_appeal,
                        fresh_letter=self._turn_wants_fresh_letter,
                    )
                else:
                    logger.info(
                        f"Chat {chat.id}: no letter-capable linked appeal; "
                        f"skipping letter fallback"
                    )
            if fallback_reply:
                try:
                    self.chat = chat = await apersist_chat_turn(
                        chat,
                        new_messages=[{"role": "assistant", "content": fallback_reply}],
                    )
                except Exception:
                    logger.opt(exception=True).warning(
                        f"Could not persist letter-fallback reply for chat "
                        f"{chat.id}; delivering it unpersisted"
                    )
            if self._client_gone:
                # The user left while the fallback ran (one of its status or
                # heartbeat frames found the socket closed). As in the check
                # above, that is a departure, not a failure to report; a
                # letter it drafted is persisted above, so a reconnect
                # replays it.
                logger.info(
                    f"Chat {chat.id}: client left during the letter fallback; "
                    f"not counted as a generation failure"
                )
                await self._end_rescue_client_gone(turn_timed_out)
                return
            if fallback_reply:
                logger.warning(
                    f"Chat {chat.id}: all chat models failed for a letter-draft "
                    f"request but the appeal-generator fallback delivered "
                    f"(use_external_models={bool(self.use_external_models)}, "
                    f"turn_timed_out={turn_timed_out})"
                )
                try:
                    await self.send_message_to_client(fallback_reply)
                except ClientGone:
                    # As for a normal reply: persisted above, so a reconnect
                    # replays it, and the turn is the departure it became.
                    logger.info(
                        f"Chat {chat.id}: letter-fallback reply persisted but "
                        f"not delivered; the client left as it was sent"
                    )
                    await self._end_rescue_client_gone(turn_timed_out)
                    return
                except BaseException:
                    if not turn_timed_out:
                        self._count_turn(OUTCOME_FAILED)
                    raise
                # The chat models failed all the same, so the turn is counted,
                # and its ChatTurn row written, exactly as an unrescued
                # failure (a timed-out one was counted "timeout" above): the
                # routing policy reads those rows for how each model's calls
                # ended, and a row's outcome is always the one the metric
                # counted. The rescue is reported by its reliability event.
                if not turn_timed_out:
                    self._count_turn(OUTCOME_FAILED)
                capture_reliability_event(
                    "chat_turn_letter_fallback_rescue",
                    chat_id=str(chat.id),
                    use_external_models=self.use_external_models,
                    turn_timed_out=turn_timed_out,
                )
                self._shadow_runner_up = None
                await self._write_turn_record("timeout" if turn_timed_out else "failed")
                return

            # Provide more helpful error message based on context
            err_msg = (
                "Sorry, all available models (including backup models) are currently "
                "experiencing issues. Please try again in a few moments. "
                "If the problem persists, try refreshing the page or starting a new chat."
            )
            if not self.use_external_models:
                err_msg = (
                    "Sorry, our primary models are currently busy or experiencing issues. "
                    "You can enable 'Use backup models' in settings to allow fallback to "
                    "additional model providers when our primary models are unavailable."
                )
            if letter_appeal:
                # Plain text: the client shows an error frame as text, so a
                # markdown link would render as raw [...](...) syntax.
                err_msg += (
                    f" You can also generate your appeal letter directly "
                    f"from the page for Appeal #{letter_appeal.id}."
                )
            # Sizes, the error class and flags only: message text is PHI.
            logger.error(
                f"Failed to generate a response in chat {chat.id} after trying "
                f"all models (message_chars={len(user_message or '')}, "
                f"error={turn_error or 'none'}, timed_out={turn_timed_out}, "
                f"letter_request={letter_request}, "
                f"use_external_models={bool(self.use_external_models)})"
            )
            if not turn_timed_out:
                self._count_turn(OUTCOME_FAILED)
            capture_reliability_event(
                "chat_turn_total_failure",
                chat_id=str(chat.id),
                use_external_models=self.use_external_models,
                message_chars=len(user_message or ""),
                letter_request=letter_request,
                # Ran and failed, vs. never ran (no letter-capable appeal):
                # letter_appeal is set exactly when the fallback was tried.
                letter_fallback_attempted=letter_appeal is not None,
                stored_content_ack_delivered=bool(stored_content_ack),
            )
            self._shadow_runner_up = None
            # As above, a send that raises or is cancelled still leaves the
            # row: handle_chat_message writes it.
            if stored_content_ack:
                # The content IS stored and queued for analysis, so say so
                # instead of erroring: "try again" reads as "your paste was
                # lost", and re-sending it only repeats the failure.
                # Persisted here, where it is sent, so a turn the letter
                # fallback rescued never shows it beside the letter.
                try:
                    self.chat = chat = await apersist_chat_turn(
                        chat,
                        new_messages=[
                            {"role": "assistant", "content": stored_content_ack}
                        ],
                    )
                except Exception:
                    logger.opt(exception=True).warning(
                        f"Could not persist stored-content acknowledgment for "
                        f"chat {chat.id}; delivering it unpersisted"
                    )
                logger.info(
                    f"Delivering stored-content acknowledgment in chat {chat.id}"
                )
                await self.send_message_to_client(stored_content_ack)
            else:
                await self.send_error_message(err_msg)
            await self._write_turn_record("timeout" if turn_timed_out else "failed")

    async def _end_rescue_client_gone(self, turn_timed_out: bool) -> None:
        """End a turn whose client left during the letter fallback.

        A turn that timed out was counted "timeout" before the fallback ran,
        so it keeps that count and its row: ending it as "client_gone" too
        would count the one turn twice and drop the row the count promises.
        Any other turn is the departure it became.
        """
        if turn_timed_out:
            self._shadow_runner_up = None
            await self._write_turn_record("timeout")
        else:
            await self._end_turn_client_gone()

    async def _linked_appeal_for_letter_fallback(self):
        """The chat's linked appeal (with denial preloaded) if its denial
        carries enough context to draft a letter from, else None."""
        appeal = (
            await Appeal.objects.select_related("for_denial")
            .filter(chat=self.chat)
            .afirst()
        )
        if not appeal or not appeal.for_denial:
            return None
        if not denial_has_letter_context(appeal.for_denial):
            return None
        return appeal

    def _remaining_letter_deadline(self) -> Optional[float]:
        """Letter-generation deadline clamped to the turn budget's remainder.

        Without the clamp, a letter drafted near the budget's end was
        cancelled at the wait_for timeout -- the bridge thread kept burning
        model quota on a drain nobody would read, the finished letter was
        discarded unsaved, and the total-failure fallback then re-generated
        it from scratch. The margin leaves room to persist and deliver the
        reply; the floor keeps a near-exhausted turn's attempt cheap (the
        pipeline degrades to its static templates almost immediately).
        Returns None outside a budgeted turn (e.g. direct tool tests),
        letting the pipeline's env default apply.
        """
        if self._turn_deadline is None:
            return None
        remaining = self._turn_deadline - time.monotonic() - 15.0
        default = _env_float("FHI_CHAT_LETTER_DEADLINE", 75.0)
        return max(10.0, min(default, remaining))

    async def _attempt_letter_fallback_reply(
        self, appeal, fresh_letter: bool = False
    ) -> Optional[str]:
        """Draft the requested appeal letter after a total chat-model failure.

        ``appeal`` is the letter-capable linked appeal the caller already
        looked up. A letter this turn's letter tool already drafted is
        delivered as is. Otherwise serves an existing ProposedAppeal first (a
        DB read is the one step guaranteed to work while models are down),
        then runs a bounded appeal-pipeline generation. ``fresh_letter``
        (a redo/rewrite request) skips the ProposedAppeal: it was written
        before whatever the person now wants changed, and would be offered
        as the new draft. Never raises: the caller still owes the user an
        error frame when this returns None.
        """
        chat = self.chat
        try:
            # The tool can finish its letter and the turn still fail, e.g. a
            # later research pass running out the budget. Drafting again
            # would repeat up to a minute of model work only to save a
            # different letter over the one just saved.
            drafted = self._turn_drafted_letter[0]
            if drafted is None:
                await self.send_status_message(
                    "Our chat models are having trouble right now -- drafting "
                    "your appeal letter through the appeal generator instead..."
                )
                # The turn's own heartbeat was cancelled when generation
                # failed; the fallback can run for another minute, so keep
                # frames moving on the socket for the user (and any
                # idle-reaping proxy).
                heartbeat_task = asyncio.create_task(self._turn_heartbeat())
                try:
                    drafted = await draft_letter_for_chat(
                        appeal=appeal,
                        denial=appeal.for_denial,
                        use_external=self.use_external_models,
                        prefer_existing=not fresh_letter,
                        use_reserve=not fresh_letter,
                        deadline_seconds=_env_float(
                            "FHI_CHAT_LETTER_FALLBACK_DEADLINE", 60.0
                        ),
                        research=research_for_chat(chat, self._turn_research_found),
                    )
                finally:
                    heartbeat_task.cancel()
            if not drafted:
                return None
            # Word the appeal-row relationship honestly: saved, deliberately
            # left alone (or already sent), or failed to save.
            saved_note = letter_placement_note(
                drafted, f"[Appeal #{appeal.id}](/appeals/{appeal.id})"
            )
            return (
                f"Our chat models are having trouble right now, so I drafted "
                f"your appeal letter with our dedicated appeal generator "
                f"instead. {saved_note} Here's the draft -- please review "
                f"the details before sending:\n\n---\n\n{drafted.text}"
            )
        except ClientGone:
            # The send path has recorded the departure; the caller ends the
            # turn as one.
            return None
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Letter fallback failed for chat {chat.id}: {type(e).__name__}"
            )
            return None

    async def replay_chat_history(self):
        """Sends the existing chat history to the client, minus internal
        LLM-context-only messages (which would render as user bubbles the
        user never typed)."""
        chat = self.chat
        await self.send_json_message_func(
            {"messages": visible_history(chat.chat_history)}
        )

    async def _handle_policy_analysis(
        self, chat: OngoingChat, user_message: str
    ) -> None:
        """
        Handle policy document analysis request.
        Looks for associated policy documents and triggers chunked parallel analysis.
        Always sends a response (success or error) so the caller can return immediately.
        """
        try:
            policy_doc: Optional[PolicyDocument] = None
            # PolicyDocument rows are keyed by the DJANGO session key (the
            # upload happens in a regular HTTP view), while chat.session_key
            # is a client-generated localStorage string -- the two never
            # match for anonymous users, which left this handoff dead. Try
            # the server session key first, then the chat's own key.
            candidate_keys = [
                k for k in (self.server_session_key, chat.session_key) if k
            ]

            from django.contrib.sessions.backends.db import SessionStore

            def _get_session_doc_id(sk: str) -> Optional[str]:
                session = SessionStore(session_key=sk)
                return session.get("policy_document_id")

            for session_key in candidate_keys:
                doc_id = await database_sync_to_async(_get_session_doc_id)(session_key)
                if doc_id:
                    policy_doc = await PolicyDocument.objects.filter(
                        id=doc_id,
                        session_key=session_key,
                    ).afirst()
                if not policy_doc:
                    policy_doc = (
                        await PolicyDocument.objects.filter(session_key=session_key)
                        .order_by("-created_at")
                        .afirst()
                    )
                    logger.debug(
                        f"Policy doc session_key fallback: doc_id={policy_doc.id if policy_doc else None}"
                    )
                if policy_doc:
                    break

            if not policy_doc:
                logger.debug("No policy document found for session")
                await self.send_error_message(
                    "I couldn't find the uploaded policy document for this chat. "
                    "Please re-upload it from the Understand My Policy page."
                )
                return

            logger.info(f"Analyzing policy document {policy_doc.id}")
            await self.send_status_message(
                f"Analyzing your {policy_doc.get_document_type_display()} document..."
            )

            # Extract user's specific question from the message if present
            user_question = None
            question_match = re.search(
                r"My question:\s*(.+?)(?:\n\s*\n|(?:\n)?Please analyze\b|$)",
                user_message,
                re.DOTALL,
            )
            if question_match:
                user_question = re.sub(r"\s+", " ", question_match.group(1)).strip()

            # Progress callback for countdown display
            async def _progress_callback(remaining: int, total: int) -> None:
                try:
                    await _send_progress(remaining, total)
                except ClientGone:
                    # Progress frames are advisory. The analysis runs on and
                    # is persisted below, so a reconnect replays it rather
                    # than the agents' work being thrown away mid-run.
                    pass

            async def _send_progress(remaining: int, total: int) -> None:
                if total == 0:
                    await self.send_status_message("Finalizing analysis...")
                elif total == 1 and remaining == 1:
                    await self.send_status_message(
                        "Combining findings into final analysis..."
                    )
                elif remaining == total:
                    await self.send_status_message(
                        f"Launching {total} analysis agents..."
                    )
                else:
                    await self.send_status_message(
                        f"Analyzing policy — {remaining} of {total} agents remaining..."
                    )

            # Get or create analysis with progress updates
            analysis = await MLPolicyDocHelper.get_or_create_analysis(
                policy_doc, user_question, progress_callback=_progress_callback
            )

            if analysis:
                formatted_analysis = MLPolicyDocHelper.format_analysis_for_chat(
                    analysis
                )

                # Persist turn + analysis context transactionally against the
                # fresh row (replaces the old refetch-modify-asave, which
                # could still clobber a writer landing between the two).
                self.chat = chat = await apersist_chat_turn(
                    chat,
                    new_messages=[
                        {"role": "user", "content": user_message},
                        {"role": "assistant", "content": formatted_analysis},
                    ],
                    new_summaries=[
                        f"Policy document analysis ({policy_doc.get_document_type_display()}, id={policy_doc.id}):\n{formatted_analysis[:4000]}"
                    ],
                )

                await self.send_status_message("Policy analysis complete!")
                await self.send_message_to_client(formatted_analysis)
            else:
                await self.send_error_message(
                    "Could not analyze the policy document. Please try again or contact support."
                )

        except ClientGone:
            # Not an analysis failure, and nobody to apologise to: the
            # apology below would only raise ClientGone again.
            logger.info(f"Chat {chat.id}: client left during policy analysis")
        except Exception as e:
            logger.opt(exception=True).warning(
                f"Error handling policy analysis for chat {chat.id}: "
                f"{type(e).__name__}"
            )
            await self.send_error_message(
                "There was an error analyzing your policy document. "
                "Please try again or continue with your question."
            )
