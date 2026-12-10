# Remove the bell (master notification switch) from the notifications profile page

Session: 2026-12-10-stemcell-agora-82-claude

Lineage: issue junglestem/stemcell-agora#82 (owner ruling, Dec 10, 2026); sibling pattern stemcell-canopy #133 / PR #134; a fresh session, no parent session. Claude Sonnet 5.5 through T3 Code, worktree `agora-82-remove-bell`.

Cost: not measured. The session has no usage meter. About 25 tool calls, one full local suite run.

Outcome: PR opened against `main`, not merged (the owner merges). Local: 673 tests passing, 7 import contracts kept, `makemigrations --check` clean. CI is read back on the PR.

One line: the bell, its POST action, `set_bell`/`bell_paused`, `Panel.silenced` and the stored `NotificationProfile` table are gone; the Notifications page and the per-site subscriptions are unchanged.
