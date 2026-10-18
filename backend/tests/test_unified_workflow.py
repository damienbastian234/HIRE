"""
Tests for the Unified Candidate Intelligence Workflow.

These tests exercise the complete end-to-end resume analysis pipeline
with real engines — no engine logic is mocked.  The only mock used is
a deliberately-failing engine registered under a real engine name to
test partial-failure resilience.
"""

import asyncio

import pytest

from app.ai.base_engine import BaseEngine
from app.ai.context import AIContext
from app.ai.engines.candidate_matching import CandidateMatchingEngine
from app.ai.engines.certification_intelligence import CertificationIntelligenceEngine
from app.ai.engines.education_intelligence import EducationIntelligenceEngine
from app.ai.engines.experience_intelligence import ExperienceIntelligenceEngine
from app.ai.engines.language_intelligence import LanguageIntelligenceEngine
from app.ai.engines.personal_info_intelligence import PersonalInfoIntelligenceEngine
from app.ai.engines.project_intelligence import ProjectIntelligenceEngine
from app.ai.engines.resume_intelligence import ResumeIntelligenceEngine
from app.ai.engines.skill_intelligence import SkillIntelligenceEngine
from app.ai.exceptions import EngineExecutionException
from app.ai.registry import EngineRegistry
from app.ai.result import IntelligenceResult
from app.ai.workflows.resume_analysis_workflow import run_resume_analysis
from app.models.candidate_matching_model import CandidateMatching
from app.models.certification_intelligence import CertificationIntelligence
from app.models.education_intelligence import EducationIntelligence
from app.models.experience_intelligence_model import ExperienceIntelligence
from app.models.language_intelligence import LanguageIntelligence
from app.models.personal_info_intelligence import PersonalInfoIntelligence
from app.models.project_intelligence import ProjectIntelligence
from app.models.skill_intelligence import SkillIntelligence
from app.schemas.resume_analysis import ResumeAnalysisData


def run_async(coro):
    return asyncio.run(coro)


def make_full_registry() -> EngineRegistry:
    """A fresh registry with all nine real engines."""
    registry = EngineRegistry()
    registry.register(ResumeIntelligenceEngine())
    registry.register(PersonalInfoIntelligenceEngine())
    registry.register(EducationIntelligenceEngine())
    registry.register(SkillIntelligenceEngine())
    registry.register(ExperienceIntelligenceEngine())
    registry.register(ProjectIntelligenceEngine())
    registry.register(CertificationIntelligenceEngine())
    registry.register(LanguageIntelligenceEngine())
    registry.register(CandidateMatchingEngine())
    return registry


# ---------------------------------------------------------------------------
# 1. Resume-only analysis (no job requirement)
# ---------------------------------------------------------------------------


def test_resume_only_runs_all_seven_intelligence_engines(sample_resume_text):
    """When no job_requirement is supplied, all seven intelligence
    engines should run and produce results.  Candidate matching should
    be absent."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            job_requirement=None,
            registry=make_full_registry(),
        )
    )

    assert isinstance(result, ResumeAnalysisData)
    assert result.candidate_profile is not None
    assert result.candidate_profile.personal_info.email == "john.doe@example.com"

    # All seven intelligence engines should have produced output.
    assert isinstance(result.personal_info_intelligence, PersonalInfoIntelligence)
    assert isinstance(result.education_intelligence, EducationIntelligence)
    assert isinstance(result.skill_intelligence, SkillIntelligence)
    assert isinstance(result.experience_intelligence, ExperienceIntelligence)
    assert isinstance(result.project_intelligence, ProjectIntelligence)
    assert isinstance(result.certification_intelligence, CertificationIntelligence)
    assert isinstance(result.language_intelligence, LanguageIntelligence)

    # Matching should NOT have run.
    assert result.candidate_matching is None

    # No engine errors.
    assert result.engine_errors == {}


# ---------------------------------------------------------------------------
# 2. Resume + job requirement (full pipeline)
# ---------------------------------------------------------------------------


def test_full_pipeline_with_job_requirement(
    sample_resume_text, sample_job_requirement
):
    """When a job_requirement is supplied, all seven intelligence engines
    AND candidate matching should run and produce results."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            job_requirement=sample_job_requirement,
            registry=make_full_registry(),
        )
    )

    assert isinstance(result, ResumeAnalysisData)

    # All seven intelligence engines.
    assert isinstance(result.personal_info_intelligence, PersonalInfoIntelligence)
    assert isinstance(result.education_intelligence, EducationIntelligence)
    assert isinstance(result.skill_intelligence, SkillIntelligence)
    assert isinstance(result.experience_intelligence, ExperienceIntelligence)
    assert isinstance(result.project_intelligence, ProjectIntelligence)
    assert isinstance(result.certification_intelligence, CertificationIntelligence)
    assert isinstance(result.language_intelligence, LanguageIntelligence)

    # Candidate matching.
    assert isinstance(result.candidate_matching, CandidateMatching)

    # No engine errors.
    assert result.engine_errors == {}


# ---------------------------------------------------------------------------
# 3. Resume intelligence behavior is preserved
# ---------------------------------------------------------------------------


def test_resume_intelligence_populates_candidate_profile(sample_resume_text):
    """The CandidateProfile built from ResumeIntelligenceEngine's output
    must contain the data extracted from the resume."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            registry=make_full_registry(),
        )
    )

    cp = result.candidate_profile
    assert cp.personal_info.email == "john.doe@example.com"
    assert "Python" in cp.skills.technical_skills
    assert len(cp.education) >= 1
    assert len(cp.experience) >= 1


# ---------------------------------------------------------------------------
# 4. One independent engine fails; others still return results
# ---------------------------------------------------------------------------


class _FailingEducationEngine(BaseEngine):
    """Stand-in engine registered under 'education_intelligence' to
    simulate a single-engine failure."""

    def __init__(self) -> None:
        super().__init__(name="education_intelligence")

    async def execute(self, context: AIContext) -> IntelligenceResult:
        raise EngineExecutionException("Simulated education failure.")


def test_single_engine_failure_returns_partial_results(
    sample_resume_text, sample_job_requirement
):
    """When one intelligence engine fails, the workflow should:
    - still return results from all other engines,
    - set the failing engine's output to None,
    - record the failure in engine_errors."""
    registry = make_full_registry()
    # Replace education_intelligence with a failing engine.
    registry.unregister("education_intelligence")
    registry.register(_FailingEducationEngine())

    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            job_requirement=sample_job_requirement,
            registry=registry,
        )
    )

    assert isinstance(result, ResumeAnalysisData)

    # The failing engine's output should be None.
    assert result.education_intelligence is None

    # Its failure should be recorded.
    assert "education_intelligence" in result.engine_errors
    assert "Simulated education failure" in result.engine_errors["education_intelligence"]

    # All OTHER engines should have succeeded.
    assert isinstance(result.personal_info_intelligence, PersonalInfoIntelligence)
    assert isinstance(result.skill_intelligence, SkillIntelligence)
    assert isinstance(result.experience_intelligence, ExperienceIntelligence)
    assert isinstance(result.project_intelligence, ProjectIntelligence)
    assert isinstance(result.certification_intelligence, CertificationIntelligence)
    assert isinstance(result.language_intelligence, LanguageIntelligence)
    assert isinstance(result.candidate_matching, CandidateMatching)


# ---------------------------------------------------------------------------
# 5. engine_errors identifies failures without losing successes
# ---------------------------------------------------------------------------


def test_engine_errors_maps_names_to_messages(sample_resume_text):
    """engine_errors must map engine names to their error message strings.
    Successful engines must NOT appear in engine_errors."""
    registry = make_full_registry()
    registry.unregister("education_intelligence")
    registry.register(_FailingEducationEngine())

    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            registry=registry,
        )
    )

    # Only the failing engine should appear.
    assert set(result.engine_errors.keys()) == {"education_intelligence"}
    # The error message should be a non-empty string.
    assert len(result.engine_errors["education_intelligence"]) > 0
    # Successful engines should NOT appear.
    assert "skill_intelligence" not in result.engine_errors


# ---------------------------------------------------------------------------
# 6. Invalid resume / parser failure
# ---------------------------------------------------------------------------


def test_parser_failure_propagates_exception():
    """If ResumeIntelligenceEngine (the parser) fails, the exception
    should propagate — this is a fatal error because no CandidateProfile
    can be built."""
    # An empty registry has no resume_intelligence engine, so
    # registry.get() will raise EngineRegistrationException.
    from app.ai.exceptions import EngineRegistrationException

    with pytest.raises(EngineRegistrationException):
        run_async(
            run_resume_analysis(
                resume_text="Some resume",
                registry=EngineRegistry(),
            )
        )


# ---------------------------------------------------------------------------
# 7. Optional fields represented correctly
# ---------------------------------------------------------------------------


def test_response_optional_fields_when_no_job_requirement(sample_resume_text):
    """When no job_requirement is supplied, candidate_matching must be
    None and engine_errors must not contain 'candidate_matching'."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            registry=make_full_registry(),
        )
    )

    assert result.candidate_matching is None
    assert "candidate_matching" not in result.engine_errors


def test_engine_errors_is_empty_dict_on_full_success(
    sample_resume_text, sample_job_requirement
):
    """When all engines succeed, engine_errors must be an empty dict."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            job_requirement=sample_job_requirement,
            registry=make_full_registry(),
        )
    )

    assert result.engine_errors == {}


# ---------------------------------------------------------------------------
# 8. Backward compatibility with job requirement
# ---------------------------------------------------------------------------


def test_backward_compatible_response_with_job_requirement(
    sample_resume_text, sample_job_requirement
):
    """The response when a job_requirement is supplied must still contain
    all four original fields (candidate_profile, skill_intelligence,
    experience_intelligence, candidate_matching) in a shape compatible
    with the pre-unified API contract."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            job_requirement=sample_job_requirement,
            registry=make_full_registry(),
        )
    )

    # Original four fields — all present and typed.
    assert result.candidate_profile is not None
    assert isinstance(result.skill_intelligence, SkillIntelligence)
    assert isinstance(result.experience_intelligence, ExperienceIntelligence)
    assert isinstance(result.candidate_matching, CandidateMatching)

    # Verify that skill_intelligence has the expected nested shape.
    assert result.skill_intelligence.metrics.total_skills >= 1
    # Verify that experience_intelligence has the expected nested shape.
    assert result.experience_intelligence.metrics.total_experience_years >= 0
    # Verify that candidate_matching has the expected nested shape.
    assert hasattr(result.candidate_matching, "skill_match")
    assert hasattr(result.candidate_matching, "overall_score")


# ---------------------------------------------------------------------------
# 9. Default registry (no explicit registry argument)
# ---------------------------------------------------------------------------


def test_default_registry_runs_all_engines(
    sample_resume_text, sample_job_requirement
):
    """Calling without an explicit registry must use the built-in
    9-engine registry and succeed."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            job_requirement=sample_job_requirement,
        )
    )

    assert isinstance(result, ResumeAnalysisData)
    assert isinstance(result.personal_info_intelligence, PersonalInfoIntelligence)
    assert isinstance(result.education_intelligence, EducationIntelligence)
    assert isinstance(result.skill_intelligence, SkillIntelligence)
    assert isinstance(result.experience_intelligence, ExperienceIntelligence)
    assert isinstance(result.project_intelligence, ProjectIntelligence)
    assert isinstance(result.certification_intelligence, CertificationIntelligence)
    assert isinstance(result.language_intelligence, LanguageIntelligence)
    assert isinstance(result.candidate_matching, CandidateMatching)
    assert result.engine_errors == {}


# ---------------------------------------------------------------------------
# 10. Intelligence output correctness (end-to-end)
# ---------------------------------------------------------------------------


def test_intelligence_outputs_are_correct_for_sample_resume(sample_resume_text):
    """End-to-end test with no mocking: real parser, real intelligence
    engines, real resume text.  Verifies that each engine produces
    sensible output for the sample resume in conftest.py."""
    result = run_async(
        run_resume_analysis(
            resume_text=sample_resume_text,
            registry=make_full_registry(),
        )
    )

    # Personal info
    pi = result.personal_info_intelligence
    assert pi is not None
    assert "email" in pi.provided_fields
    assert pi.provided_field_count >= 3  # email, phone, full_name at minimum

    # Education
    edu = result.education_intelligence
    assert edu is not None
    assert edu.education_count >= 1
    assert len(edu.degrees) >= 1

    # Skills
    si = result.skill_intelligence
    assert si is not None
    assert si.metrics.total_skills >= 4  # Python, FastAPI, PostgreSQL, Docker
    assert si.metrics.technical_skill_count >= 4

    # Experience
    ei = result.experience_intelligence
    assert ei is not None
    assert ei.metrics.company_count >= 1

    # Projects
    proj = result.project_intelligence
    assert proj is not None
    assert proj.project_count >= 1
    assert "Resume Analyzer" in proj.project_names or len(proj.project_names) >= 1

    # Certifications
    cert = result.certification_intelligence
    assert cert is not None
    assert cert.certification_count >= 1

    # Languages
    lang = result.language_intelligence
    assert lang is not None
    assert lang.language_count >= 2  # English, Spanish
    assert "English" in lang.languages
    assert "Spanish" in lang.languages
