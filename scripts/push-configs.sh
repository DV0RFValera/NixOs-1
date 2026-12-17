#!/usr/bin/env bash
# Sync live configs into this repo and push if anything changed.
# Whitelist only: ~/.config as a whole contains browser profiles,
# caches and secrets, and must never be pushed wholesale.
set -euo pipefail

REPO="$HOME/NixOs-1"
cd "$REPO"

# Pull first so we never commit on top of a stale tree.
git pull --rebase --autostash -q || true

# System config
cp /etc/nixos/configuration.nix /etc/nixos/flake.nix \
   /etc/nixos/hardware-configuration.nix . 2>/dev/null || true
[ -f /etc/nixos/flake.lock ] && cp /etc/nixos/flake.lock . || true

# Dotfiles whitelist: add a name here when you start using a new program.
for app in niri kitty fuzzel waybar geany mako swaylock gtk-3.0 gtk-4.0; do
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
