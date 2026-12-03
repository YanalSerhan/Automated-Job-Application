MUST HAVE
- Remote, or hybrid or in-office [Israel]

TARGET TITLES
- [Software Engineer], [Software Developer], [AI/ML Engineer/Developer]
- Also match on: [Related Positions]
- Experience: Entry level, No Experience, junior.

HARD EXCLUDE
- Industries: [non-high-tech]
- More than 2 years of required experience (0-2 years is in scope;
  judge on the MINIMUM stated, so "2+ years" passes and "3+" does not)
- Roles whose CORE DISCIPLINE is outside the profile. Match on the TITLE
  first; a description mentions everything, a title says what the job IS:
  - mobile (iOS, Android, Swift, Kotlin, React Native, Flutter)
  - embedded, firmware, FPGA, RTL, Verilog/VHDL, hardware bring-up,
    silicon-level drivers                        <- the original "Hardware"
  - binary reverse engineering, malware analysis, disassembly, ARM64 asm
  - DevOps, SRE, platform, infrastructure, cloud engineering
  - MLOps, ML platform, model serving, distributed training
  - primary language Go, Rust, C#, Swift, Kotlin, MATLAB, R, or bare C
  - non-engineering (sales, marketing, HR, support, manual QA)

SOFT SIGNALS (score up)
- [stack: python, C++, java and skills from my CV / domain: doesn't matter]
SOFT SIGNALS (score down)
- Unclaimed technologies listed as requirements but NOT the role's core:
  AWS/Azure/GCP, Kubernetes, Terraform, TensorFlow/Keras/JAX, CNN-based
  computer vision on real images, multi-GPU or distributed training,
  ONNX/TensorRT, production model serving.
  These are scored down and surfaced as a gap. They are NEVER an
  automatic rejection — see the note below.

NOTE 2026-12-03 — why "jobs I have no experience in" is not a hard filter.
Three tiers, because the question is one of degree, not a binary:

  Tier 1  HARD EXCLUDE (stage 3, rule-based, free). Only when the role's
          core discipline IS the gap. Not "mentions a tool I lack" but
          "the job is the thing I lack". The list above. Keyed on title.

  Tier 2  SCORE DOWN (stage 5, LLM). The role is in-profile but lists
          technologies that cv.md says cannot be claimed. Penalty
          proportional to how central the technology is to the role.

  Tier 3  SURFACE AS A GAP (stage 8 queue). Every unmet requirement is
          listed so the decision to apply is mine, per HARD RULE 1.

Reasoning. I have no industry experience of any kind, so a filter reading
"exclude what I have no experience in" literally rejects every posting.
Taken as "exclude unmatched skills" it still collapses the funnel, because
nearly every junior posting lists some technology I have not used, and the
first roles it would discard are the most winnable ones. Over-filtering is
the larger risk here than under-filtering: the 20-30/week target needs a
wide funnel narrowed by judgement, not a narrow one widened by hope.
