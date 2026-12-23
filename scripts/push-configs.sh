#!/usr/bin/env bash
# Sync live configs into this repo and push if anything changed.
# Whitelist only: ~/.config as a whole contains browser profiles,
# caches and secrets, and must never be pushed wholesale.
set -euo pipefail

REPO="$HOME/NixOs-1"
cd "$REPO"

# Same lock as auto-update-configs.sh: never run at the same time.
if [ -z "${CONFIG_SYNC_LOCKED:-}" ]; then
  exec 9>"${XDG_RUNTIME_DIR:-/tmp}/nixos-config-sync.lock"
  flock -n 9 || exit 0
fi

# If GitHub has commits we have not applied yet, copying live configs over
# them would silently revert the update. auto-update-configs.sh applies
# remote changes; until it does, pushing waits.
git fetch -q origin main 2>/dev/null || true
if git rev-parse -q --verify origin/main >/dev/null; then
  if ! git merge-base --is-ancestor origin/main HEAD; then
    echo "remote update not applied yet, push skipped"
    exit 0
  fi
fi

# System config. A live file that exactly matches an older committed
# version is behind the repo (manual git pull without cp to /etc/nixos),
# not a local edit: copying it back would silently revert the update.
is_stale() { # repo-path live-path
  local h c
  h="$(git hash-object "$2" 2>/dev/null)" || return 1
  [ "$h" = "$(git rev-parse -q --verify "HEAD:$1" 2>/dev/null)" ] && return 1
  for c in $(git rev-list -30 HEAD -- "$1" 2>/dev/null); do
    [ "$h" = "$(git rev-parse -q --verify "$c:$1" 2>/dev/null)" ] && return 0
  done
  return 1
}
for f in configuration.nix flake.nix hardware-configuration.nix flake.lock; do
  if [ -f "/etc/nixos/$f" ] && ! is_stale "$f" "/etc/nixos/$f"; then
    cp "/etc/nixos/$f" . 2>/dev/null || true
  fi
done

# bt-gui lives in /etc/nixos for the flake; copy it back so local edits
# there are pushed instead of being overwritten by the next auto-update.
if [ -f /etc/nixos/bt-gui/main.py ]; then
  mkdir -p bt-gui
  cp /etc/nixos/bt-gui/main.py /etc/nixos/bt-gui/default.nix bt-gui/ 2>/dev/null || true
fi
if [ -f /etc/nixos/apk-installer-gui/main.py ]; then
  mkdir -p apk-installer-gui
  cp /etc/nixos/apk-installer-gui/main.py /etc/nixos/apk-installer-gui/default.nix apk-installer-gui/ 2>/dev/null || true
fi

# Dotfiles whitelist: add a name here when you start using a new program.
for app in niri kitty fuzzel waybar geany mako swaylock walker swaync swayosd wlogout zsh gtk-3.0 gtk-4.0; do
  if [ -d "$HOME/.config/$app" ]; then
    mkdir -p "dotfiles/$app"
    rsync -a --delete "$HOME/.config/$app/" "dotfiles/$app/"
  fi
done

git add -A
if git diff --cached --quiet; then
  echo "nothing changed"
  exit 0
fi

git commit -q -m "config sync $(date '+%Y-%m-%d %H:%M')"
git push -q
echo "pushed"
