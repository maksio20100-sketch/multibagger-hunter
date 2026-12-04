# Multibagger Hunter: working instructions for Claude Code

Project state lives in the owner's local Obsidian vault (`01 - Projects/Multibagger Hunter`: read only `Current Status` and `Session Handoff` at the start). This repository is authoritative for code and docs.

## Autonomy inside an approved milestone
- Within an approved milestone, work autonomously: implement, debug, test, document, make **local** commits and run independent Codex reviews. Do not ask for approval of work that is already authorized.
- Ask the owner only for: material methodology changes, unresolved serious problems, scope expansion, spending, remote pushes, deployments, production activation (schedules, `PIPELINE_LEDGER`, `PIPELINE_PUBLISH_ENABLED`, rulesets, secrets).
- Never push, deploy, run GitHub workflows, enable schedules or start a new milestone without the owner's approval.
- Every confirmed defect gets a regression test that fails without the fix.

## Codex (OpenAI Codex plugin)
- Claude is the primary developer. Use Codex selectively for independent milestone reviews, hard debugging, methodology challenges and security audits, not after every small change.
- Default model: `gpt-6.2-sol`, reasoning effort `medium` (set in `~/.codex/config.toml`).
- Ask Codex to challenge conclusions (adversarial framing; do not tell it the expected verdict). Treat its findings as claims: verify each against code, tests or data before changing anything.
- At most three review-and-fix cycles per piece of work; escalate unresolved material findings to the owner.
- The automatic stop-time review gate stays **disabled**.

## Standing constraints
- $0 cost; public repository: never commit secrets (`SEC_USER_AGENT` lives in `.streamlit/secrets.toml` / GitHub secrets), evidence or credentials.
- Preserve existing security controls (rulesets, kill switch, read-only dry runs, fenced fast-forward writes).
- Data is reconstructed history: not for backtesting; nothing is investment advice.
- After finishing a piece of work, update the vault (`/handoff`) and tell the owner when a milestone is ready for publication or a real decision is needed.
