"""
Resume Analysis workflow (HIRE-AI-106 / Unified Candidate Intelligence).

This module contains AI application-layer orchestration ONLY. It
coordinates existing, unmodified AI framework components and engines
to fulfil `POST /api/v1/resume/analyze`. It contains:

    - no parsing logic (delegated to ResumeIntelligenceEngine)
    - no intelligence/matching logic (delegated to their engines)
    - no database logic
    - no new AIContext, BaseEngine, AIOrchestrator, or EngineRegistry
      behavior

Per CTO architectural decision: BaseEngine and AIOrchestrator remain
generic and are never modified to auto-propagate data between engines.
Bridging ResumeIntelligenceEngine's output into
`context.data["candidate_profile"]`, and supplying
`context.data["job_requirement"]`, are explicit application-layer
responsibilities performed here — not inside the framework or inside
any engine.

Resilient execution: the seven candidate intelligence engines are
independent of each other and each reads only
`context.data["candidate_profile"]`.  If one engine fails, the others
still run and their outputs are returned.  Parser failure
(ResumeIntelligenceEngine) is fatal — without a CandidateProfile no
downstream engine can run, so that exception propagates to the caller.

Consuming engine outputs: engines do NOT share one output shape, so
this workflow reads each one according to its own actual contract
rather than assuming a single dict/model convention:

    - ResumeIntelligenceEngine returns `profile.model_dump()` as
      `output` (see resume_intelligence.py). Reconstructing a
      CandidateProfile from it here is required, because downstream
      engines `isinstance()`-check `context.data["candidate_profile"]`
      against CandidateProfile in their own `validate_context`.
    - The seven intelligence engines each return
      `intelligence.model_dump()` as `output`.  These are terminal
      outputs consumed only by ResumeAnalysisData, so they are passed
      through as-is and left for Pydantic to validate at that model
      boundary.
    - CandidateMatchingEngine's contract is different: it returns the
      live CandidateMatching *instance* directly under
      `output["candidate_matching"]` (not a dumped dict), so it is
      consumed as-is.

Orchestration sequence:
    1. Build a fresh AIContext for this request.
    2. Populate context.data["resume_text"].
    3. Run ResumeIntelligenceEngine directly (fatal on failure).
    4. Reconstruct a CandidateProfile from its output and write it to
       context.data["candidate_profile"].
    5. Run all seven intelligence engines resiliently (per-engine
       try/except).
    6. If a job_requirement was supplied, run CandidateMatchingEngine
       resiliently.
    7. Aggregate each engine's output into a single
       ResumeAnalysisData for the API layer to return.
"""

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
from app.ai.registry import EngineRegistry
from app.ai.result import IntelligenceResult
from app.core.logging import get_logger
from app.models.candidate import CandidateProfile
from app.models.job_requirement import JobRequirement
from app.schemas.resume_analysis import ResumeAnalysisData

logger = get_logger(__name__)

# The seven candidate intelligence engines, run independently against
# the same CandidateProfile.  Order is fixed for determinism but
# engines do not depend on each other's output.
_INTELLIGENCE_ENGINE_NAMES: list[str] = [
    "personal_info_intelligence",
    "education_intelligence",
    "skill_intelligence",
    "experience_intelligence",
    "project_intelligence",
    "certification_intelligence",
    "language_intelligence",
]


def _build_registry() -> EngineRegistry:
    """
    Build a fresh EngineRegistry populated with all nine engines.

    A new registry is constructed on every call rather than cached as
    module-level shared state.  EngineRegistry carries no documented
    singleton contract in the framework itself — every existing test
    constructs its own fresh ``EngineRegistry()`` per case — so this
    workflow introduces no shared state beyond what the framework
    already provides.  Engines are cheap, stateless algorithm holders
    (the only instance attribute BaseEngine defines is ``name``), so
    building nine of them per call has no meaningful cost.
    """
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


async def run_resume_analysis(
    resume_text: str,
    job_requirement: JobRequirement | None = None,
    *,
    registry: EngineRegistry | None = None,
) -> ResumeAnalysisData:
    """
    Run the full resume analysis pipeline and return the aggregated
    result.

    Args:
        resume_text: Raw resume text to analyze.
        job_requirement: Optional job posting to match the parsed
            candidate against.  When omitted, the seven candidate
            intelligence engines still run; only candidate matching
            is skipped.
        registry: Optional EngineRegistry to use instead of building a
            fresh default one.  Exists so tests can inject a registry
            with substitute/failing engines to exercise error handling,
            without this workflow containing any test-specific
            branching.

    Returns:
        A ResumeAnalysisData bundling the CandidateProfile, each
        intelligence engine's output (or None on failure), optional
        matching, and any engine error details.

    Raises:
        AIException: Propagated as-is from ResumeIntelligenceEngine
            if resume parsing fails.  Parser failure is fatal —
            without a CandidateProfile, no downstream engine can run.
    """
    active_registry = registry if registry is not None else _build_registry()
    context = AIContext(workflow_name="resume_analysis")

    # ── Step 1-4: Resume parsing (fatal on failure) ──────────────────
    # ResumeIntelligenceEngine has no upstream dependency, so it is run
    # directly.  Its failure is not caught here because without a
    # CandidateProfile none of the downstream engines can execute.
    context.data["resume_text"] = resume_text
    resume_engine = active_registry.get("resume_intelligence")
    resume_result = await resume_engine.run(context)

    # Explicit application-layer bridge: reconstruct a CandidateProfile
    # from the resume engine's dict output.  Required because downstream
    # engines isinstance-check candidate_profile against CandidateProfile.
    candidate_profile = CandidateProfile(**resume_result.output)
    context.data["candidate_profile"] = candidate_profile

    # ── Step 5: Run intelligence engines resiliently ─────────────────
    # Each engine is independent — failure in one must not prevent the
    # others from running.  Successful outputs are stored by engine
    # name; failures are recorded in engine_errors.
    intelligence_outputs: dict[str, dict] = {}
    engine_errors: dict[str, str] = {}

    for engine_name in _INTELLIGENCE_ENGINE_NAMES:
        try:
            engine = active_registry.get(engine_name)
            result: IntelligenceResult = await engine.run(context)
            intelligence_outputs[engine_name] = result.output
        except Exception as exc:
            logger.warning(
                "Engine '%s' failed (non-fatal): %s", engine_name, exc
            )
            engine_errors[engine_name] = str(exc)

    # ── Step 6: Candidate matching (only with job requirement) ───────
    # CandidateMatchingEngine requires both candidate_profile and
    # job_requirement.  When no job_requirement is supplied, matching
    # is simply not attempted — not an error.
    matching_output = None
    if job_requirement is not None:
        context.data["job_requirement"] = job_requirement
        try:
            matching_engine = active_registry.get("candidate_matching")
            matching_result: IntelligenceResult = await matching_engine.run(
                context
            )
            matching_output = matching_result.output["candidate_matching"]
        except Exception as exc:
            logger.warning(
                "Engine 'candidate_matching' failed (non-fatal): %s", exc
            )
            engine_errors["candidate_matching"] = str(exc)

    # ── Step 7: Aggregate response ───────────────────────────────────
    # Each intelligence engine's output is a dict (model_dump()) that
    # Pydantic will coerce into the typed field on construction.
    # Missing outputs (engine failed or not registered) become None.
    return ResumeAnalysisData(
        candidate_profile=candidate_profile,
        personal_info_intelligence=intelligence_outputs.get(
            "personal_info_intelligence"
        ),
        education_intelligence=intelligence_outputs.get(
            "education_intelligence"
        ),
        skill_intelligence=intelligence_outputs.get("skill_intelligence"),
        experience_intelligence=intelligence_outputs.get(
            "experience_intelligence"
        ),
        project_intelligence=intelligence_outputs.get(
            "project_intelligence"
        ),
        certification_intelligence=intelligence_outputs.get(
            "certification_intelligence"
        ),
        language_intelligence=intelligence_outputs.get(
            "language_intelligence"
        ),
        candidate_matching=matching_output,
        engine_errors=engine_errors,
    )