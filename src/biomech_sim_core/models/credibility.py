"""ASME V&V40 credibility assessment, linked to provenance (ADR-0007).

A V&V40 report becomes a *query*: for each credibility factor, the goal and
achieved gradation plus links to the activities (mesh convergence runs,
validation simulations) and artifacts (experimental comparator data, results)
that are the evidence. Freeze the evidence with a Release so GC never touches it.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field

from .common import BioSimModel, utcnow


class CredibilityFactor(StrEnum):
    """The 13 credibility factors of ASME V&V40-2018."""

    # Verification - code
    SOFTWARE_QUALITY_ASSURANCE = "software_quality_assurance"
    NUMERICAL_CODE_VERIFICATION = "numerical_code_verification"
    # Verification - calculation
    DISCRETIZATION_ERROR = "discretization_error"
    NUMERICAL_SOLVER_ERROR = "numerical_solver_error"
    USE_ERROR = "use_error"
    # Validation - computational model
    MODEL_FORM = "model_form"
    MODEL_INPUTS = "model_inputs"
    # Validation - comparator
    TEST_SAMPLES = "test_samples"
    TEST_CONDITIONS = "test_conditions"
    # Validation - assessment
    EQUIVALENCY_OF_INPUT_PARAMETERS = "equivalency_of_input_parameters"
    OUTPUT_COMPARISON = "output_comparison"
    # Applicability
    RELEVANCE_OF_QOIS = "relevance_of_qois"
    RELEVANCE_OF_VALIDATION_TO_COU = "relevance_of_validation_to_cou"


Level = Literal["low", "medium", "high"]


class ModelRisk(BioSimModel):
    model_influence: Level
    decision_consequence: Level
    #: From your organisation's risk matrix (V&V40 leaves the mapping to you).
    risk_level: int = Field(ge=1, le=5)
    rationale: str


class ContextOfUse(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    study_id: UUID
    question_of_interest: str
    context_of_use: str
    quantities_of_interest: list[str]  # e.g. ["peak_tibial_contact_pressure_MPa"]
    risk: ModelRisk
    created_at: datetime = Field(default_factory=utcnow)


class CredibilityEvidence(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    context_of_use_id: UUID
    factor: CredibilityFactor
    goal_gradation: str  # e.g. "c" on the factor's gradation scale
    achieved_gradation: str | None = None  # None until assessed
    rationale: str
    activity_ids: list[UUID] = Field(default_factory=list)
    artifact_ids: list[UUID] = Field(default_factory=list)
    assessed_by: UUID | None = None  # Agent
    assessed_at: datetime | None = None
