"""Cold email writer (deterministic V0; an LLM writer can replace the wording later and
must pass the same quality gate).

Structures (chosen by the brief, not forced):
  A  observation -> relevance -> proof -> CTA          (a product/website observation)
  B  company signal -> opportunity -> why me -> CTA     (a relevant hiring signal)
  C  problem/opportunity -> evidence -> proposal -> CTA (a sourced problem note)
  D  "I noticed X -> I've done Y -> could help Z -> worth a conversation?"

Every sentence about the company comes from cited evidence; every sentence about you from
verified facts or verbatim proof points.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from jobpilot.outreach.brief import ResearchBrief
from jobpilot.outreach.config import OutreachConfig
from jobpilot.prep.proof import Phrase, introduction, proof_sentence
from jobpilot.profile.models import CandidateProfile


@dataclass(frozen=True, slots=True)
class EmailDraft:
    subject: str
    body: str
    structure: str
    cta: str
    cited_fact_ids: tuple[str, ...]
    cited_evidence_ids: tuple[str, ...]
    sequence_step: int = 0


_ACRONYMS = frozenset({"ai", "ml", "llm", "llms", "api", "apis", "fde", "gtm", "rag", "b2b"})


def display_tag(tag: str) -> str:
    """'voice ai' -> 'voice AI' (tags are stored folded)."""
    return " ".join(w.upper() if w in _ACRONYMS else w for w in tag.split())


def _pick(options: tuple[str, ...], key: str) -> str:
    """Deterministic rotation, so the CTA used is reproducible and measurable."""
    if not options:
        return "Worth a conversation?"
    digest = int(hashlib.sha256(key.encode()).hexdigest(), 16)
    return options[digest % len(options)]


def _signature(profile: CandidateProfile) -> tuple[str, tuple[str, ...]]:
    ident = profile.identity
    lines = [ident.full_name or ""]
    if ident.links.portfolio and ident.provenance_of("portfolio").usable:
        lines.append(str(ident.links.portfolio).rstrip("/"))
    return "\n".join(line for line in lines if line), ()


def compose_initial(
    profile: CandidateProfile, brief: ResearchBrief, config: OutreachConfig
) -> EmailDraft:
    if not brief.sufficient or brief.person is None or brief.signal is None:
        raise ValueError("brief is insufficient: " + "; ".join(brief.insufficiency))
    person, signal = brief.person, brief.signal
    angle = display_tag(brief.angle[0]) if brief.angle else "product"
    facts: list[str] = []

    if brief.structure == "B":
        opening = f"I saw that {signal.text}."
        subject = f"{signal.text.split(' is hiring a ', 1)[-1].split(' (')[0]} at {brief.company}"
        bridge = (
            f"That is close to what I have been building, and I think I could be useful to "
            f"{brief.company} even beyond that exact role."
        )
    elif brief.structure == "A":
        opening = f"{signal.text.rstrip('.')}."
        subject = f"{angle} at {brief.company}"
        bridge = (
            "That overlaps closely with what I have been building, "
            f"so I think I could help with {angle} at {brief.company}."
        )
    elif brief.structure == "C":
        opening = f"{signal.text.rstrip('.')}."
        subject = f"{angle} at {brief.company}"
        bridge = "I think I could help with exactly this."
    else:
        opening = f"I came across {brief.company} ({signal.text.rstrip('.')})."
        subject = f"{angle} at {brief.company}"
        bridge = f"I think I could help with {angle} at {brief.company}."

    intro = introduction(profile)
    proofs = [proof_sentence(profile, p) for p in brief.proofs[:1]]
    for phrase in [intro, *proofs]:
        if phrase:
            facts.extend(phrase.fact_ids)
    cta = _pick(config.ctas.get(brief.structure, ()), f"{brief.company}:{person.full_name}")
    signature, _ = _signature(profile)
    body_parts = [
        f"Hi {person.first_name},",
        "",
        opening,
        "",
        " ".join(
            p.text if p.text.endswith(".") else p.text + "."
            for p in [x for x in [intro, *proofs] if x is not None]
        ),
        "",
        bridge,
        cta,
        "",
        signature,
    ]
    return EmailDraft(
        subject=subject[:1].upper() + subject[1:],
        body="\n".join(body_parts).strip() + "\n",
        structure=brief.structure,
        cta=cta,
        cited_fact_ids=tuple(dict.fromkeys(facts)),
        cited_evidence_ids=(signal.id,),
    )


def compose_follow_up(
    profile: CandidateProfile,
    brief: ResearchBrief,
    previous_subject: str,
    step: int,
    config: OutreachConfig,
) -> EmailDraft:
    """Step 1: short bump with a second proof. Step 2: final note, then stop."""
    if brief.person is None:
        raise ValueError("no person")
    proofs = [proof_sentence(profile, p) for p in brief.proofs]
    extra: Phrase | None = proofs[1] if len(proofs) > 1 else (proofs[0] if proofs else None)
    cta = _pick(config.ctas.get("follow_up", ()), f"{brief.company}:{step}")
    if step == 1:
        lead = "Following up on my note below in case it got buried."
        close = cta
    else:
        lead = "One last note from me, then I will leave you be."
        close = f"If the timing is not right, no problem at all. {cta}"
    body = "\n".join(
        [
            f"Hi {brief.person.first_name},",
            "",
            lead,
            extra.text if extra else "",
            close,
            "",
            profile.identity.full_name or "",
        ]
    )
    subject = (
        previous_subject
        if previous_subject.lower().startswith("re:")
        else f"Re: {previous_subject}"
    )
    return EmailDraft(
        subject=subject,
        body=body.strip() + "\n",
        structure=f"follow_up_{step}",
        cta=cta,
        cited_fact_ids=tuple(extra.fact_ids) if extra else (),
        cited_evidence_ids=(),
        sequence_step=step,
    )
