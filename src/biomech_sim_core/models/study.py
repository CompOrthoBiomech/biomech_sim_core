"""Studies, subjects, and releases.

PRIVACY RULE: nothing in this module may hold PHI. Subjects are known only by a
study-scoped pseudonym. The pseudonym <-> identity mapping lives in the
restricted intake zone (separate DB/credentials), never here.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, JsonValue, model_validator

from .common import BioSimModel, Digest, PhiLevel, Slug, utcnow

#: Regions where imaging/derived geometry may be face-recognisable (ADR-0006).
HEAD_NECK_REGIONS = frozenset({"head", "face", "skull", "jaw", "tmj", "neck", "cervical_spine", "shoulder_with_neck"})


class Study(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    slug: Slug  # e.g. "acl_recon_2027"
    title: str
    irb_protocol: str | None = None
    #: Highest PHI level permitted for artifacts in this study.
    max_phi_level: PhiLevel = PhiLevel.DEIDENTIFIED
    #: e.g. {"knee"}, {"hip"}, {"shoulder"}; drives privacy checks.
    anatomical_regions: frozenset[str] = frozenset({"knee"})
    #: Must be set True (after defacing plan + IRB review) for head/neck studies.
    facial_reidentification_reviewed: bool = False
    #: Data use / transfer agreements covering incoming or shared data.
    agreements: list[str] = Field(default_factory=list)  # e.g. ["DUA-CCF-2027-014"]
    created_at: datetime = Field(default_factory=utcnow)

    @model_validator(mode="after")
    def _head_neck_requires_review(self) -> Study:
        risky = self.anatomical_regions & HEAD_NECK_REGIONS
        if risky and not self.facial_reidentification_reviewed:
            raise ValueError(
                f"Study includes {sorted(risky)}: images, segmentations, surfaces and meshes "
                "may allow facial re-identification. Plan defacing/access restrictions "
                "(docs/adr/0006-privacy-zones.md), then set facial_reidentification_reviewed=True."
            )
        return self


class Subject(BioSimModel):
    id: UUID = Field(default_factory=uuid4)
    study_id: UUID
    pseudonym: Slug  # e.g. "s0042" - assigned by the intake/honest-broker step
    #: De-identified attributes only: coarse age bins, sex, side, cohort.
    #: Never: names, MRNs, full dates, ZIP codes, free-text notes.
    attributes: dict[str, JsonValue] = Field(default_factory=dict)
    source: Literal["human", "cadaver", "phantom", "synthetic"] = "human"


class Release(BioSimModel):
    """A frozen, named set of artifacts (paper, deliverable, regulatory package).

    Members are pinned: garbage collection never evicts their bytes, nor the
    bytes of anything in their upstream lineage unless explicitly allowed.
    """

    id: UUID = Field(default_factory=uuid4)
    study_id: UUID
    name: str  # e.g. "jbiomech-2027-submission"
    description: str | None = None
    artifact_ids: frozenset[UUID]
    pin_upstream: bool = True
    created_at: datetime = Field(default_factory=utcnow)


class ReleaseSignature(BioSimModel):
    """A person's SSH signature over a release manifest (ADR-0016).

    The manifest (`catalog.signing.release_manifest`) lists the release and every
    record it cites: artifacts with their content digests, the activities that made
    them, their workflow runs and software environments. Signing its digest vouches
    for all of them at once. Append-only: a release may carry several signatures
    (e.g. author and PI); none is ever edited or removed.
    """

    release_id: UUID
    #: Digest of the canonical manifest bytes that were signed.
    manifest_digest: Digest
    #: Principal as listed in the study's `allowed_signers` file (e.g. an email).
    signer: str
    #: SSH public-key fingerprint, e.g. "SHA256:...".
    key_fingerprint: str
    #: Armored `ssh-keygen -Y sign` output ("-----BEGIN SSH SIGNATURE-----...").
    signature: str
    signed_at: datetime = Field(default_factory=utcnow)
