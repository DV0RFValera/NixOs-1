#!/usr/bin/env bash
# Notifications slide under fuzzel while it is open.
# outer-margin shifts the whole notification list; plain margin would
# add the offset above every single notification.
CFG="$HOME/.config/mako/config"

# One wrapper at a time, so a second press cannot race the restore.
exec 9>"${XDG_RUNTIME_DIR:-/tmp}/fuzzel-menu.lock"
flock -n 9 || exit 0

set_outer_margin() {
  if grep -q '^outer-margin=' "$CFG"; then
    sed -i "s/^outer-margin=.*/outer-margin=$1/" "$CFG"
  else
    printf 'outer-margin=%s\n' "$1" >>"$CFG"
  fi
  makoctl reload 2>/dev/null
}

restore() { set_outer_margin "0,0,0,0"; }
trap restore EXIT INT TERM

set_outer_margin "340,0,0,0"
fuzzel 9>&-
