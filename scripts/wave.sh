#!/usr/bin/env bash
# Run a wave's chunks as separate Claude Code sessions, all on screen at once in tmux.
#
#   scripts/wave.sh 12 15        # Chunks 12 and 15, each in ../warden-chunk-<N> on branch chunk-<N>
#
# Window "agents" of tmux session "warden-wave" is tiled: one pane per chunk running an
# interactive `claude` primed with that chunk's task, in chunk order, then an orchestrator
# pane (a shell in the main repo) last. Each pane's top border names it. Click a pane to type in it (answer a
# prompt, steer the agent); prefix + z zooms the pane and back. When an agent exits, its
# pane drops to a shell in its worktree. Running the script again adds chunks to the same
# window; a chunk that already has a pane is skipped. Run from a terminal, it attaches (or
# switches to the session if you are inside tmux already).
#
# Merging stays with the orchestrator, one branch at a time, as in docs/BUILD_RUNBOOK.md.
# Afterwards: tmux kill-session -t warden-wave; git worktree remove ../warden-chunk-<N>.
#
# Environment:
#   WARDEN_TMUX_SESSION   tmux session name (default: warden-wave)
#   WARDEN_CLAUDE         the agent command (default: claude)
#   WARDEN_CLAUDE_FLAGS   flags before the prompt (default: --permission-mode auto;
#                         set it empty to be asked about every tool call instead)
set -euo pipefail

usage() {
  echo "usage: $0 <chunk> [chunk...]" >&2
  exit 2
}
[[ $# -ge 1 ]] || usage
for n in "$@"; do
  [[ $n =~ ^[0-9]+$ ]] || { echo "$0: not a chunk number: $n" >&2; usage; }
done

# Run by an orchestrator Claude Code session, this shell carries that session's variables
# (CLAUDECODE, its session id, its messaging socket and token). The agents are sessions of
# their own: `claude` refuses to start under CLAUDECODE, and the token is not theirs. Drop
# them here, so a tmux server started below starts clean, and again in each agent's pane in
# case the server was started from such a shell before.
while IFS= read -r var; do unset "$var"; done < <(compgen -e | grep -E '^(CLAUDE.*|AI_AGENT)$' || true)

repo=$(git rev-parse --show-toplevel)
session=${WARDEN_TMUX_SESSION:-warden-wave}
agent=${WARDEN_CLAUDE:-claude}
default_flags="--permission-mode auto"
read -ra flags <<<"${WARDEN_CLAUDE_FLAGS-$default_flags}"
command -v tmux >/dev/null || { echo "$0: tmux is not installed" >&2; exit 1; }
command -v "$agent" >/dev/null || { echo "$0: $agent not found" >&2; exit 1; }

# The one window every agent shares, made with the orchestrator pane in it.
window=""
if tmux has-session -t "=$session" 2>/dev/null; then
  window=$(tmux list-windows -t "=$session" -F '#{window_id} #{window_name}' |
    awk '$2 == "agents" { print $1; exit }')
fi
if [[ -z $window ]]; then
  if tmux has-session -t "=$session" 2>/dev/null; then
    orchestrator=$(tmux new-window -d -P -F '#{pane_id}' -t "=$session:" -n agents -c "$repo")
  else
    orchestrator=$(tmux new-session -d -P -F '#{pane_id}' -s "$session" -n agents -c "$repo" -x 240 -y 60)
  fi
  tmux set-option -p -t "$orchestrator" @agent orchestrator
  window=$(tmux display-message -p -t "$orchestrator" '#{window_id}')
  tmux set-option -w -t "$window" pane-border-status top
  tmux set-option -w -t "$window" pane-border-format ' #{?pane_active,#[bold],}#{@agent}#[default] '
fi

for n in "$@"; do
  name="chunk-$n"
  if tmux list-panes -t "$window" -F '#{@agent}' | grep -qx "$name"; then
    echo "$name already has a pane: skipped"
    continue
  fi

  wt="$(dirname "$repo")/warden-$name"
  if [[ ! -d $wt ]]; then
    if git -C "$repo" show-ref --quiet "refs/heads/$name"; then
      git -C "$repo" worktree add "$wt" "$name"
    else
      git -C "$repo" worktree add -b "$name" "$wt" main
    fi
  fi
  if [[ $(git -C "$wt" rev-parse --abbrev-ref HEAD 2>/dev/null) != "$name" ]]; then
    echo "$0: $wt exists but is not a worktree on branch $name" >&2
    exit 1
  fi

  prompt="You are the coding agent for Warden's Chunk $n, working alone in this git worktree on branch $name; other agents work on other chunks in their own worktrees at the same time. Read AGENTS.md, docs/BUILD_PLAN.md §1 and Chunk $n in §2, and the open notes in docs/HANDOFF.md that mention your chunk. Implement Chunk $n only. Respect the interfaces in §1.3 and the chunk's Interface section exactly. src/warden/models.py is frozen at tag models-v1: if you need it changed, stop and report the change instead. Write the tests listed under \"Done when\" first, then the code. Don't modify other chunks' modules except to fix a bug you can show with a test. Stay inside this worktree, keep dry_run on, and leave the installed warden service alone. Finish with uv run ruff format, then uv run ruff check && uv run pytest green, append 3 lines to docs/log.md, and make one commit on $name. Do not merge: the orchestrator does that. End with DONE and a short summary of what you built and anything the orchestrator must know."

  # New chunk panes go in just before the orchestrator, which stays last.
  orchestrator=$(tmux list-panes -t "$window" -F '#{pane_id} #{@agent}' |
    awk '$2 == "orchestrator" { print $1; exit }')
  if [[ -n $orchestrator ]]; then
    where=(-b -t "$orchestrator")
  else
    where=(-t "$(tmux list-panes -t "$window" -F '#{pane_id}' | tail -n 1)")
  fi
  # tmux runs a multi-word command without a shell, so nothing here is re-quoted.
  tmux select-layout -t "$window" tiled # room for the next split
  pane=$(tmux split-window -d -P -F '#{pane_id}' "${where[@]}" -c "$wt" \
    bash -c 'for v in $(compgen -e); do case $v in CLAUDE* | AI_AGENT) unset "$v" ;; esac; done
      "$@"; exec "${SHELL:-bash}"' wave "$agent" "${flags[@]}" -n "$name" "$prompt")
  tmux set-option -p -t "$pane" @agent "$name"
  tmux select-layout -t "$window" tiled
  echo "$name: $wt"
done

tmux select-window -t "$window"
if [[ -t 0 && -t 1 ]]; then
  if [[ -n ${TMUX:-} ]]; then
    exec tmux switch-client -t "=$session"
  fi
  exec tmux attach-session -t "=$session"
fi
echo "Watch them with: tmux attach -t $session"
