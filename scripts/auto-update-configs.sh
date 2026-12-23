#!/usr/bin/env bash
# Poll GitHub; when the repo moves, pull and apply configs to the live system.
# Local unpushed edits are preserved (restored after applying), unless they
# touch the same files as the incoming update — then we stop and notify,
# because merging that automatically could silently eat one side.
set -uo pipefail

REPO="${NIXOS_REPO:-$HOME/NixOs-1}"
APPS=(niri kitty fuzzel waybar geany mako swaylock walker swaync swayosd wlogout zsh gtk-3.0 gtk-4.0)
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

# A live file that exactly matches an older committed version is not a
# local edit, it is just behind the repo (manual git pull without the cp
# to /etc/nixos). Treating it as an edit deadlocked auto-update forever:
# every incoming change to that file was "overlapping" and skipped.
is_stale() { # repo-path live-path
  local h c
  h="$(git hash-object "$2" 2>/dev/null)" || return 1
  [ "$h" = "$(git rev-parse -q --verify "HEAD:$1" 2>/dev/null)" ] && return 1
  for c in $(git rev-list -30 HEAD -- "$1" 2>/dev/null); do
    [ "$h" = "$(git rev-parse -q --verify "$c:$1" 2>/dev/null)" ] && return 0
  done
  return 1
}

# Which live configs differ from the repo right now (local unpushed edits)
# --checksum plus dropping ".f..t" lines: a manual cp changes mtime
# only, and mtime alone must not count as a local edit or the next
# update to that app is blocked.
declare -A DIRTY_APP=() DIRTY_SYS=()
for app in "${APPS[@]}"; do
  if [ -d "dotfiles/$app" ] && [ -d "$HOME/.config/$app" ]; then
    [ -n "$(rsync -ani --checksum --delete "dotfiles/$app/" "$HOME/.config/$app/" 2>/dev/null | grep -v '^\.[fd]')" ] && DIRTY_APP[$app]=1
  fi
done
for f in "${SYSFILES[@]}"; do
  if [ -f "$f" ] && [ -f "/etc/nixos/$f" ] && ! cmp -s "$f" "/etc/nixos/$f" \
     && ! is_stale "$f" "/etc/nixos/$f"; then
    DIRTY_SYS[$f]=1
  fi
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

# This script runs as a Type=oneshot user service. A plain `nohup ... &`
# child stays in the service's cgroup, and systemd's default
# KillMode=control-group can kill it when the service finishes — the old
# bar dies, the new one dies with the script. Launch through systemd-run
# so the replacement lives in its own scope, outside this service.
launch_detached() {
  local runner=""
  [ -x /run/current-system/sw/bin/systemd-run ] && runner=/run/current-system/sw/bin/systemd-run
  [ -z "$runner" ] && command -v systemd-run >/dev/null && runner=systemd-run
  if [ -n "$runner" ]; then
    # --no-block: otherwise systemd-run waits for waybar/swaybg to exit
    # and this script (and its lock) would hang until the bar dies.
    "$runner" --user --collect --no-block -q \
      --setenv=WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-}" \
      --setenv=XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" \
      -- "$@" >/dev/null 2>&1 && return 0
  fi
  nohup "$@" >/dev/null 2>&1 &
}

# Kill the old process and wait until it is really gone, so the new one
# does not race it for the layer-shell surface.
restart_app() {
  local pattern="$1"; shift
  pgrep -f "$pattern" >/dev/null || return 0
  pkill -f "$pattern" || true
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f "$pattern" >/dev/null || break
    sleep 0.2
  done
  launch_detached "$@"
}

if changed "dotfiles/waybar/"; then
  restart_app "(^|/)\.?waybar(-wrapped)?( |$)" waybar
fi
if changed "dotfiles/mako/"; then makoctl reload 2>/dev/null || true; fi
if changed "dotfiles/swaync/"; then
  restart_app "(^|/)\.?swaync(-wrapped)?( |$)" swaync
fi
if changed "wallpapers/" || changed "scripts/wallpaper.sh"; then
  launch_detached "$REPO/scripts/wallpaper.sh"
fi
if changed "wallpapers/"; then
  restart_app "(^|/)\.?swaybg(-wrapped)?( |$)" \
    swaybg -i "$REPO/wallpapers/wallpaper.jpg" -m fill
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
if changed "bt-gui/" && [ -w /etc/nixos ]; then
  SYS_CHANGED=1
  mkdir -p /etc/nixos/bt-gui
  cp bt-gui/main.py bt-gui/default.nix /etc/nixos/bt-gui/ 2>/dev/null || true
fi
if changed "apk-installer-gui/" && [ -w /etc/nixos ]; then
  SYS_CHANGED=1
  mkdir -p /etc/nixos/apk-installer-gui
  cp apk-installer-gui/main.py apk-installer-gui/default.nix /etc/nixos/apk-installer-gui/ 2>/dev/null || true
fi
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
