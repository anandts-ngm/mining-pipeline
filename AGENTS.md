# AGENTS.md

- All significant changes must be tested. Add or update focused tests for semantic changes when existing coverage does not already establish the intended behavior.

- Before writing significant amounts of new code, look for existing utilities or mechanisms that could solve the problem. Avoid expanding the task to unrelated issues, but do not confuse keeping the task focused with minimizing the size of the implementation. Prefer addressing the underlying architectural problem over adding a localized workaround, even when doing so requires a substantial refactor or rearchitecture. Ask the user for guidance if in doubt about whether to attempt a larger refactor or not.

- Don't use comments to narrate code, but do use them to explain invariants and why something unusual was done a particular way. Make sure that a comment will make sense to somebody who's reading the code for the first time. Prefer plain language, avoid jargon, and don't be afraid to be more verbose if it's necessary to explain something well. Prefer not to comment code, as the code should speak for itself.

- Do not attribute work to yourself or to any AI assistant (for example Claude, ChatGPT, Codex, Copilot, or similar) anywhere in the repository. Do not add the assistant as an author, co-author, contributor, committer, reviewer, or collaborator. In particular, do not add Co-authored-by, Signed-off-by, or similar Git trailers for the assistant, and do not use an AI identity in Git author or committer metadata. Do not add AI attribution to commit messages, pull requests, changelogs, release notes, README, AUTHORS, CONTRIBUTORS, or other repository files unless the user explicitly requests it. Git and GitHub attribution should reflect the actual human contributors only.

## Repository workflow

- Read and follow [architecture.md](architecture.md) before changing source adapters, data contracts, scientific processing, module boundaries or shared interfaces. It defines the general-purpose design, canonical data flow and module extension rules. Keep it updated when those architectural decisions change.

- For code changes, run linting, formatting checks and type checking using the project's pinned development environment. Fix diagnostics introduced by the change and report any remaining failures; do not weaken checks merely to make them pass. Use focused checks during development and run these repository checks before completion:

  ```text
  uv run --no-sync ruff check .
  uv run --no-sync ruff format --check .
  uv run --no-sync ty check
  ```

- Run the tests required by the changed behavior in addition to static checks. For documentation-only changes, verify the affected instructions, links and `git diff --check`; code checks are required if the documented change also modifies code, dependencies or tooling configuration.
