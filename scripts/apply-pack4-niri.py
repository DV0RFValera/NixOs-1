#!/usr/bin/env python3
"""Pack 4 Niri edits, idempotent: SwayOSD spawn/media keys + wlogout bind."""
import pathlib, sys
cfg = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path.home() / ".config/niri/config.kdl"
t = cfg.read_text()
orig = t
if 'spawn-at-startup "swayosd-server"' not in t:
    t = t.replace('spawn-at-startup "walker" "--gapplication-service"\n',
                  'spawn-at-startup "walker" "--gapplication-service"\nspawn-at-startup "swayosd-server"\n', 1)
if 'Super+Alt+Q' not in t:
    t = t.replace('Super+Alt+C {spawn "geany";}',
                  'Super+Alt+C {spawn "geany";}\n    Super+Alt+Q hotkey-overlay-title="Power menu: wlogout" { spawn "wlogout" "-b" "5"; }', 1)
repls = [
 ('spawn-sh "wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.1+ -l 1.0"',
  'spawn "swayosd-client" "--output-volume" "raise" "--max-volume" "100"'),
 ('spawn-sh "wpctl set-volume @DEFAULT_AUDIO_SINK@ 0.1-"',
  'spawn "swayosd-client" "--output-volume" "lower"'),
 ('spawn-sh "wpctl set-mute @DEFAULT_AUDIO_SINK@ toggle"',
  'spawn "swayosd-client" "--output-volume" "mute-toggle"'),
 ('spawn-sh "wpctl set-mute @DEFAULT_AUDIO_SOURCE@ toggle"',
  'spawn "swayosd-client" "--input-volume" "mute-toggle"'),
 ('spawn "brightnessctl" "--class=backlight" "set" "+10%"',
  'spawn "swayosd-client" "--brightness" "raise"'),
 ('spawn "brightnessctl" "--class=backlight" "set" "10%-"',
  'spawn "swayosd-client" "--brightness" "lower"'),
]
for a, b in repls:
    t = t.replace(a, b)
assert 'swayosd-server' in t and 'Super+Alt+Q' in t, 'anchors not found, config untouched'
if t != orig:
    cfg.write_text(t)
    print('pack4 niri edits applied')
else:
    print('already applied')
