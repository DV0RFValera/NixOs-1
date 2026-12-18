#!/usr/bin/env bash
# Poll GitHub; when the repo moves, pull and apply configs to the live system.
# Local unpushed edits are preserved (restored after applying), unless they
# touch the same files as the incoming update — then we stop and notify,
# because merging that automatically could silently eat one side.
set -uo pipefail

REPO="${NIXOS_REPO:-$HOME/NixOs-1}"
APPS=(niri kitty fuzzel waybar geany mako swaylock gtk-3.0 gtk-4.0)
SYSFILES=(configuration.nix flake.nix hardware-configuration.nix flake.lock)
STATE="${XDG_RUNTIME_DIR:-/tmp}/auto-update-configs.state"

cd "$REPO" || exit 0

# Same lock as push-configs.sh: the two must never run at once.
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/nixos-config-sync.lock"
flock -n 9 || exit 0

notify() { command -v notify-send >/dev/null && notify-send "Конфиги" "$1" || true; }
# Notify once per upstream commit, not every minute.
notify_once() {
  local key="$1:$2"
  [ -f "$STATE" ] && [ "$(cat "$STATE")" = "$key" ] && return
  echo "$key" >"$STATE"
  notify "$2"
}

# While fuzzel is open, mako config is temporarily mutated by the wrapper.
pgrep -f "(^|/)\.?fuzzel(-wrapped)?( |$)" >/dev/null && exit 0

git fetch -q origin main 2>/dev/null || exit 0   # offline: try again next minute
UPSTREAM="$(git rev-parse origin/main)"
[ "$(git rev-parse HEAD)" = "$UPSTREAM" ] && exit 0

if [ -n "$(git status --porcelain)" ]; then
  notify_once "$UPSTREAM" "В репозитории есть незакоммиченные изменения, автообновление пропущено"
  exit 0
fi

# What the incoming update touches
mapfile -t CHANGED < <(git diff --name-only "HEAD..$UPSTREAM")

# Which live configs differ from the repo right now (local unpushed edits)
declare -A DIRTY_APP=() DIRTY_SYS=()
for app in "${APPS[@]}"; do
  if [ -d "dotfiles/$app" ] && [ -d "$HOME/.config/$app" ]; then
    [ -n "$(rsync -ani --delete "dotfiles/$app/" "$HOME/.config/$app/" 2>/dev/null)" ] && DIRTY_APP[$app]=1
  fi
done
for f in "${SYSFILES[@]}"; do
  [ -f "$f" ] && [ -f "/etc/nixos/$f" ] && ! cmp -s "$f" "/etc/nixos/$f" && DIRTY_SYS[$f]=1
done

# Overlap between local edits and incoming changes -> manual merge needed
for path in "${CHANGED[@]}"; do
  case "$path" in
    dotfiles/*/*)
      app="${path#dotfiles/}"; app="${app%%/*}"
      if [ -n "${DIRTY_APP[$app]:-}" ]; then
        notify_once "$UPSTREAM" "Обновление трогает $app, а у тебя там локальные правки. Разберись вручную: cd ~/NixOs-1 && git pull"
        exit 0
      fi ;;
    configuration.nix|flake.nix|hardware-configuration.nix|flake.lock)
      if [ -n "${DIRTY_SYS[$path]:-}" ]; then
        notify_once "$UPSTREAM" "Обновление трогает $path, а у тебя там локальные правки. Разберись вручную"
        exit 0
      fi ;;
  esac
done

# Snapshot local edits, pull, apply, then put local edits back
SNAP="$(mktemp -d)"
trap 'rm -rf "$SNAP"' EXIT
for app in "${!DIRTY_APP[@]}"; do cp -a "$HOME/.config/$app" "$SNAP/app-$app"; done
for f in "${!DIRTY_SYS[@]}"; do cp -a "/etc/nixos/$f" "$SNAP/sys-$f"; done

if ! git pull -q --ff-only origin main 2>/dev/null; then
  notify_once "$UPSTREAM" "Не удалось подтянуть обновление (истории разошлись), нужен ручной git pull"
  exit 0
fi

# Apply dotfiles to the live system
for app in "${APPS[@]}"; do
  if [ -d "dotfiles/$app" ]; then
    mkdir -p "$HOME/.config/$app"
    rsync -a --delete "dotfiles/$app/" "$HOME/.config/$app/"
  fi
done
for app in "${!DIRTY_APP[@]}"; do
  rsync -a --delete "$SNAP/app-$app/" "$HOME/.config/$app/"
done

# systemd user services may not inherit WAYLAND_DISPLAY from the session;
# without it a restarted waybar/swaybg dies instantly and silently.
if [ -z "${WAYLAND_DISPLAY:-}" ]; then
  for sock in "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"/wayland-*; do
    case "$sock" in *.lock) continue;; esac
    [ -S "$sock" ] && { WAYLAND_DISPLAY="$(basename "$sock")"; break; }
  done
  export WAYLAND_DISPLAY
fi

# Restart what does not reload itself (niri and fuzzel pick changes up alone)
changed() { printf '%s\n' "${CHANGED[@]}" | grep -q "^$1"; }
if changed "dotfiles/waybar/" && pgrep -f "(^|/)\.?waybar(-wrapped)?( |$)" >/dev/null; then
  pkill -f "(^|/)\.?waybar(-wrapped)?( |$)"; sleep 0.3; nohup waybar >/dev/null 2>&1 &
fi
if changed "dotfiles/mako/"; then makoctl reload 2>/dev/null || true; fi
if changed "wallpapers/" && pgrep -f "(^|/)\.?swaybg(-wrapped)?( |$)" >/dev/null; then
  pkill -f "(^|/)\.?swaybg(-wrapped)?( |$)"; sleep 0.3
  nohup swaybg -i "$REPO/wallpapers/wallpaper.jpg" -m fill >/dev/null 2>&1 &
fi

# System config: copy if writable; rebuild only if explicitly opted in
SYS_CHANGED=0
for f in "${SYSFILES[@]}"; do
  if changed "$f\$"; then
    SYS_CHANGED=1
    if [ -w "/etc/nixos/$f" ] || [ -w /etc/nixos ]; then
      cp "$f" "/etc/nixos/$f" 2>/dev/null || true
    fi
  fi
done
for f in "${!DIRTY_SYS[@]}"; do
  [ -w "/etc/nixos/$f" ] && cp "$SNAP/sys-$f" "/etc/nixos/$f" 2>/dev/null || true
done

rm -f "$STATE"
if [ "$SYS_CHANGED" = 1 ]; then
  if [ -f "$HOME/.config/nixos-auto-rebuild" ] && sudo -n true 2>/dev/null; then
    notify "Конфиги обновлены, пересобираю систему"
    sudo -n nixos-rebuild switch --flake /etc/nixos#nixos-optimal >/tmp/auto-rebuild.log 2>&1 \
      && notify "Система пересобрана" \
      || notify "Пересборка упала, лог: /tmp/auto-rebuild.log"
  else
    notify "Конфиги обновлены. Системный конфиг изменился — запусти sns"
  fi
else
  notify "Конфиги обновлены и применены"
fi
