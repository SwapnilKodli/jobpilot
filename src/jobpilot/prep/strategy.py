"""How to pursue a job: the APPLICATION STRATEGY stage (pure, explainable)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from jobpilot.scoring.models import ReasonTag, ScoreResult
from jobpilot.sources.base import AutomationLevel


class StrategyDecision(StrEnum):
    APPLY_DIRECTLY = "APPLY_DIRECTLY"  # an automated channel exists; standard materials
    APPLY_WITH_TAILORED_MATERIALS = "APPLY_WITH_TAILORED_MATERIALS"  # high fit: invest effort
    HUMAN_ASSISTED = "HUMAN_ASSISTED"  # we prepare and open it; you submit
    MANUAL_ONLY = "MANUAL_ONLY"  # we prepare; you do every step
    DO_NOT_APPLY = "DO_NOT_APPLY"


class ResumeChoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    file: str
    reason: str


class ApplicationStrategy(BaseModel):
    model_config = ConfigDict(frozen=True)

    decision: StrategyDecision
    channel: AutomationLevel
    score: float
    reasons: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    resume: ResumeChoice | None = None
    steps: list[str] = Field(default_factory=list)
    outreach: str | None = None  # suggested founder/exec contact, if any

    def render(self) -> str:
        lines = [f"Recommendation: {self.decision.value}  (match {self.score:.0f}/100)"]
        lines += [f"  + {r}" for r in self.reasons]
        lines += [f"  - {c}" for c in self.concerns]
        if self.resume:
            lines.append(f"Resume: {self.resume.label} ({self.resume.reason})")
        lines += [f"  {i}. {s}" for i, s in enumerate(self.steps, start=1)]
        return "\n".join(lines)


_POSITIVE = {ReasonTag.MATCH, ReasonTag.PREFERENCE, ReasonTag.BONUS}
_NEGATIVE = {ReasonTag.MISMATCH, ReasonTag.PARTIAL}


def decide(
    score: ScoreResult,
    channel: AutomationLevel,
    *,
    min_score: float,
    high_fit: float,
    resume: ResumeChoice | None,
    outreach_contact: str | None = None,
    company: str = "the company",
) -> ApplicationStrategy:
    reasons = [r.explanation for r in score.reasons if r.tag in _POSITIVE]
    concerns = [r.explanation for r in score.reasons if r.tag in _NEGATIVE]
    concerns += [b.explanation for b in score.blockers]

    if score.blocked or score.score < min_score:
        why = (
            "blocked: " + "; ".join(b.explanation for b in score.blockers)
            if score.blocked
            else (f"score {score.score} is below your minimum {min_score:g}")
        )
        return ApplicationStrategy(
            decision=StrategyDecision.DO_NOT_APPLY,
            channel=channel,
            score=score.score,
            reasons=reasons,
            concerns=concerns,
            steps=[f"Skip ({why})"],
        )

    if score.score >= high_fit:
        decision = StrategyDecision.APPLY_WITH_TAILORED_MATERIALS
    else:
        decision = {
            AutomationLevel.AUTOMATED: StrategyDecision.APPLY_DIRECTLY,
            AutomationLevel.HUMAN_ASSISTED: StrategyDecision.HUMAN_ASSISTED,
            AutomationLevel.MANUAL_ONLY: StrategyDecision.MANUAL_ONLY,
        }[channel]

    steps = ["Review and approve the application package"]
    steps.append(
        {
            AutomationLevel.AUTOMATED: "JobPilot submits through the platform's API",
            AutomationLevel.HUMAN_ASSISTED: (
                "JobPilot opens the application page with answers ready; you submit"
            ),
            AutomationLevel.MANUAL_ONLY: "Follow the handoff checklist to apply yourself",
        }[channel]
    )
    if outreach_contact:
        steps.append(f"Send the outreach email to {outreach_contact} (separate approval)")
    elif decision == StrategyDecision.APPLY_WITH_TAILORED_MATERIALS:
        steps.append(
            f"High fit: add a sourced founder/CTO contact for {company} to enable direct outreach"
        )
    return ApplicationStrategy(
        decision=decision,
        channel=channel,
        score=score.score,
        reasons=reasons,
        concerns=concerns,
        resume=resume,
        steps=steps,
        outreach=outreach_contact,
    )
