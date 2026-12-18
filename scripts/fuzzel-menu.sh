#!/usr/bin/env bash
# Notifications slide under fuzzel while it is open
CFG="$HOME/.config/mako/config"
set_margin() {
  sed -i "s/^margin=.*/margin=$1/" "$CFG"
  makoctl reload 2>/dev/null
}
set_margin "340,0,0,0"
fuzzel
set_margin "0,0,0,0"
