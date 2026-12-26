"""
Chat tools package - contains tool handlers for chat interface.

Each tool handler processes specific "tool calls" that the LLM may include
in its responses (e.g., PubMed searches, Medicaid lookups, etc.)

To use these handlers, instantiate them with the appropriate callbacks
and call their handle() method with the LLM response text.
"""

from .appeal_tool import AppealTool
from .base_tool import BaseTool
from .clinical_trials_tool import ClinicalTrialsTool
from .doc_fetcher_tool import DocFetcherTool
from .document_search_tool import DocumentSearchTool
from .financial_assistance_tool import FinancialAssistanceTool
from .generate_appeal_letter_tool import GenerateAppealLetterTool
from .json_followup_tool import JsonFollowupTool
from .link_check_tool import LinkCheckTool
from .medicaid_tool import MedicaidEligibilityTool, MedicaidInfoTool
from .pa_requirement_tool import PaRequirementLookupTool
from .patterns import (
    ALL_TOOL_PATTERNS,
    CHECK_LINKS_REGEX,
    CLINICAL_TRIALS_QUERY_REGEX,
    CREATE_OR_UPDATE_APPEAL_REGEX,
    CREATE_OR_UPDATE_PRIOR_AUTH_REGEX,
    FETCH_DOC_REGEX,
    GENERATE_APPEAL_LETTER_REGEX,
    FINANCIAL_ASSISTANCE_REGEX,
    LOOKUP_PA_REQUIREMENT_REGEX,
    MEDICAID_ELIGIBILITY_REGEX,
    MEDICAID_GOV_LOOKUP_REGEX,
    MEDICAID_INFO_REGEX,
    PUBMED_QUERY_REGEX,
    RXNORM_LOOKUP_REGEX,
    SEARCH_DOCUMENTS_REGEX,
    USPSTF_LOOKUP_REGEX,
    contains_tool_call,
    count_tool_invocations,
)
from .medicaid_gov_tool import MedicaidGovLookupTool
from .prior_auth_tool import PriorAuthTool
from .pubmed_tool import PubMedTool
from .rxnorm_tool import RxNormLookupTool
from .uspstf_tool import USPSTFLookupTool

__all__ = [
    # Patterns
    "PUBMED_QUERY_REGEX",
    "MEDICAID_INFO_REGEX",
    "MEDICAID_ELIGIBILITY_REGEX",
    "MEDICAID_GOV_LOOKUP_REGEX",
    "CREATE_OR_UPDATE_APPEAL_REGEX",
    "CREATE_OR_UPDATE_PRIOR_AUTH_REGEX",
    "GENERATE_APPEAL_LETTER_REGEX",
    "FETCH_DOC_REGEX",
    "CHECK_LINKS_REGEX",
    "SEARCH_DOCUMENTS_REGEX",
    "RXNORM_LOOKUP_REGEX",
    "USPSTF_LOOKUP_REGEX",
    "LOOKUP_PA_REQUIREMENT_REGEX",
    "CLINICAL_TRIALS_QUERY_REGEX",
    "FINANCIAL_ASSISTANCE_REGEX",
    "ALL_TOOL_PATTERNS",
    "contains_tool_call",
    "count_tool_invocations",
    # Tool handlers
    "BaseTool",
    "JsonFollowupTool",
    "PubMedTool",
    "MedicaidInfoTool",
    "MedicaidEligibilityTool",
    "MedicaidGovLookupTool",
    "AppealTool",
    "GenerateAppealLetterTool",
    "PriorAuthTool",
    "DocFetcherTool",
    "LinkCheckTool",
    "DocumentSearchTool",
    "RxNormLookupTool",
    "USPSTFLookupTool",
    "PaRequirementLookupTool",
    "ClinicalTrialsTool",
    "FinancialAssistanceTool",
]
