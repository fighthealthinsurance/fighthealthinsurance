"""State laws that tell insured private plans what to cover or how to decide.

Entries per state and topic, each read at the state's own source (or a mirror of
its code). They reach plans the state regulates, not self-funded employer plans,
Medicare or Medicaid. ``service_coverage`` puts the patient's own state's entries
in the appeal prompt. A state missing from a topic may have no such law, or one
we could not verify, so nothing is said about it. Prior authorization and
utilization review laws are in ``state_laws``.

docs/updating-coverage-policies.md says how to recheck and change them.
"""

import datetime

from fighthealthinsurance.state_policies import StatePolicy

BIOMARKER_TESTING = "biomarker_testing"
STEP_THERAPY = "step_therapy"
MID_YEAR_DRUG_CHANGE = "mid_year_drug_change"
FERTILITY = "fertility"
GROUND_AMBULANCE = "ground_ambulance"


STATE_SERVICE_LAWS: dict[str, dict[str, tuple[StatePolicy, ...]]] = {}
