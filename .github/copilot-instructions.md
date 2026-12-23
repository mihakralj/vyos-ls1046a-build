# Copilot instructions

Work autonomously on the requested scope, but do not infer permission for side
effects. The root and applicable nested `AGENTS.md` files, plus task-specific
skills, are the source of truth; consult them rather than duplicating their
rules here.

- Before editing, confirm the repository root and exact target paths, then
  inspect relevant code, call sites, and tests. After a partial patch failure,
  inspect `git status` and the diff before retrying.
- Prefer the smallest failing check and focused validation that proves the
  change. Report what actually passed and what remains unverified. For long
  tasks, give concise milestone updates with current progress and blockers.
- Never dispatch CI, invoke paid CodeRabbit, publish, merge, commit, push, or
  change live hardware unless explicitly requested. Use the `paired-builds`
  skill for an authorized candidate pair; it builds pushed `rolling` and
  `trixie` refs with one stamp. `main` promotes candidates; it does not build
  ISOs.
- For release status, verify current branch tips and exact run/artifact state.
  Distinguish a CI-ready candidate from a qualified, promoted, or published
  release.
- Follow the repository's Qdrant gate for silicon-facing changes. Never
  delegate DUT, serial-console, or relay operations.
