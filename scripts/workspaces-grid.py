#!/usr/bin/env python3
"""Print niri workspaces as a 2x2 dot grid for waybar (pango markup)."""
import json, subprocess, sys

try:
    out = subprocess.run(["niri", "msg", "-j", "workspaces"],
                         capture_output=True, text=True, timeout=2).stdout
    ws = sorted(json.loads(out), key=lambda w: w.get("idx", 0))
except Exception:
    ws = []

dots = []
for w in ws[:4]:
    if w.get("is_focused") or w.get("is_active"):
        dots.append('<span foreground="#b01212">●</span>')
    elif w.get("active_window_id"):
        dots.append('<span foreground="#b8b8c0">●</span>')
    else:
        dots.append('<span foreground="#5a4a4a">○</span>')
while len(dots) < 4:
    dots.append('<span foreground="#5a4a4a">○</span>')

text = f"{dots[0]} {dots[1]}\n{dots[2]} {dots[3]}"
print(json.dumps({"text": text, "tooltip": "Workspaces"}))
