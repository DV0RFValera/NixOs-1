#!/usr/bin/env bash
# Animated wallpaper via awww: daemon once, then a wipe transition.
IMG="${1:-$HOME/NixOs-1/wallpapers/wallpaper.jpg}"
if ! awww query >/dev/null 2>&1; then
  awww-daemon >/dev/null 2>&1 &
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    awww query >/dev/null 2>&1 && break
    sleep 0.2
  done
fi
exec awww img "$IMG" \
  --transition-type wipe \
  --transition-angle 30 \
  --transition-duration 1.2 \
  --transition-fps 60 \
  --resize crop
