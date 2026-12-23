#!/usr/bin/env bash
# Live video wallpaper via mpvpaper (loop, no audio).
VID="${1:-$HOME/NixOs-1/wallpapers/wallpaper-scanline.mp4}"
pkill mpvpaper 2>/dev/null
awww kill 2>/dev/null
exec mpvpaper -o "no-audio loop hwdec=auto" '*' "$VID"
