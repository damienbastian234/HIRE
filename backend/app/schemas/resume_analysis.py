"""
Request and response data schemas for the Resume Analysis API
(HIRE-AI-106, POST /api/v1/resume/analyze).

These are pure data contracts only — no parsing, scoring, matching,
or orchestration logic lives here. They exist because no request
schema for this endpoint previously existed and the response payload
needs a typed shape to subscript the existing `SuccessResponse`
envelope (see app/schemas/responses.py).

Existing models are reused directly wherever possible:
    - JobRequirement    (app.models.job_requirement)
    - CandidateProfile  (app.models.candidate)
    - SkillIntelligence (app.models.skill_intelligence)
    - ExperienceIntelligence (app.models.experience_intelligence_model)
    - CandidateMatching (app.models.candidate_matching_model)
    - PersonalInfoIntelligence (app.models.personal_info_intelligence)
    - EducationIntelligence (app.models.education_intelligence)
    - ProjectIntelligence (app.models.project_intelligence)
    - CertificationIntelligence (app.models.certification_intelligence)
    - LanguageIntelligence (app.models.language_intelligence)

Nothing here duplicates or redefines those models.
"""

from pydantic import BaseModel, Field, field_validator

from app.models.candidate import CandidateProfile
from app.models.candidate_matching_model import CandidateMatching
from app.models.certification_intelligence import CertificationIntelligence
from app.models.education_intelligence import EducationIntelligence
from app.models.experience_intelligence_model import ExperienceIntelligence
from app.models.job_requirement import JobRequirement
from app.models.language_intelligence import LanguageIntelligence
from app.models.personal_info_intelligence import PersonalInfoIntelligence
from app.models.project_intelligence import ProjectIntelligence
from app.models.skill_intelligence import SkillIntelligence


class ResumeAnalysisRequest(BaseModel):
    """
    Request body for POST /api/v1/resume/analyze.

    Accepts plain resume text (no PDF/DOCX extraction — out of scope
    for this ticket) and an optional job requirement to match the
    candidate against, reusing the existing JobRequirement model
    directly.  When job_requirement is omitted, the seven candidate
    intelligence engines still run; only candidate matching is skipped.
    """

    resume_text: str = Field(
        ...,
        min_length=1,
        description="Raw resume text to analyze. Must not be empty or whitespace-only.",
    )
    job_requirement: JobRequirement | None = Field(
        default=None,
        description=(
            "Job posting to match the parsed candidate against. "
            "Optional — omit for resume-only analysis."
        ),
    )

    @field_validator("resume_text")
    @classmethod
    def _reject_blank_resume_text(cls, value: str) -> str:
        """Reject whitespace-only resume text as a validation error (missing resume)."""
        if not value.strip():
            raise ValueError("resume_text must not be blank.")
        return value


class ResumeAnalysisData(BaseModel):
    """
    Aggregated result of a full resume analysis workflow, returned as
    the `data` payload of `SuccessResponse[ResumeAnalysisData]`.

    Bundles the outputs of all Intelligence Systems the workflow
    coordinates, without altering any of their existing shapes.

    Intelligence engine outputs are optional — each is None when its
    engine was not registered in the workflow's registry or failed
    during execution.  ``engine_errors`` records which engines failed
    and why.

    ``candidate_matching`` is present only when a ``job_requirement``
    was supplied in the request and the matching engine completed
    successfully.
    """

    candidate_profile: CandidateProfile = Field(
        ..., description="Structured candidate profile parsed from the resume text."
    )
    personal_info_intelligence: PersonalInfoIntelligence | None = Field(
        default=None,
        description="Personal info completeness audit for the candidate.",
    )
    education_intelligence: EducationIntelligence | None = Field(
        default=None,
        description="Education Intelligence output for the candidate.",
    )
    skill_intelligence: SkillIntelligence | None = Field(
        default=None,
        description="Skill Intelligence output for the candidate.",
    )
    experience_intelligence: ExperienceIntelligence | None = Field(
        default=None,
        description="Experience Intelligence output for the candidate.",
    )
    project_intelligence: ProjectIntelligence | None = Field(
        default=None,
        description="Project Intelligence output for the candidate.",
    )
    certification_intelligence: CertificationIntelligence | None = Field(
        default=None,
        description="Certification Intelligence output for the candidate.",
    )
    language_intelligence: LanguageIntelligence | None = Field(
        default=None,
        description="Language Intelligence output for the candidate.",
    )
    candidate_matching: CandidateMatching | None = Field(
        default=None,
        description=(
            "Candidate-job matching result. Present only when a "
            "job_requirement was supplied and matching completed "
            "successfully."
        ),
    )
    engine_errors: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Map of engine names to error messages for engines that "
            "failed during execution. Empty when all engines succeeded."
        ),
    )