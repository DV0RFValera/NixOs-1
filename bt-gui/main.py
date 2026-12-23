#!/usr/bin/env python3
"""Fast Settings Overlay (bt-gui): Bluetooth, WiFi и быстрые настройки.

Работает поверх bluetoothctl (BlueZ), nmcli (NetworkManager) и
brightnessctl, без своих демонов. Бинарник по-прежнему называется bt-gui,
чтобы не ломать уже настроенный запуск.
"""
import argparse
import datetime
import glob
import json
import os
import select
import signal
import re
import shutil
import subprocess
import sys
import threading
import time

import gi

if "--overlay" in sys.argv:
    try:
        from ctypes import CDLL
        CDLL("libgtk4-layer-shell.so")
    except OSError:
        pass

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, Gtk, GLib  # noqa: E402

VERSION = "0.4.1"

ICONS = {
    "audio-headphones": "🎧",
    "audio-headset": "🎧",
    "audio-card": "🔊",
    "input-gaming": "🎮",
    "input-mouse": "🖱",
    "input-keyboard": "⌨",
    "phone": "📱",
    "computer": "💻",
}
MAC_RE = re.compile(r"^Device ([0-9A-Fa-f:]{17}) (.+)$")


def run(cmd, timeout=20):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=timeout)
        return p.stdout + p.stderr
    except (subprocess.TimeoutExpired, OSError) as e:
        return f"Ошибка: {e}"


# ---------------- Bluetooth ----------------

def bt_powered():
    out = run(["bluetoothctl", "show"], timeout=5)
    return "Powered: yes" in out


def bt_devices():
    """Список устройств: сначала подключённые, потом сопряжённые, потом новые."""
    devices = []
    seen = set()
    for args in (["devices", "Connected"], ["devices", "Paired"], ["devices"]):
        out = run(["bluetoothctl"] + args, timeout=5)
        for line in out.splitlines():
            m = MAC_RE.match(line.strip())
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            mac, name = m.group(1), m.group(2).strip()
            info = run(["bluetoothctl", "info", mac], timeout=5)
            batt = re.search(r"Battery Percentage: .*?\((\d+)\)", info)
            icon = re.search(r"Icon: (\S+)", info)
            rssi = re.search(r"RSSI: .*?\((-?\d+)\)", info)
            # Имя из devices часто мусор: MAC или серийник, пока имя не разрешилось.
            # Настоящее имя лежит в info, поля Alias и Name.
            alias = re.search(r"^\s*Alias: (.+)$", info, re.M)
            real = re.search(r"^\s*Name: (.+)$", info, re.M)
            for cand in (alias, real):
                if cand:
                    cand_name = cand.group(1).strip()
                    if not re.fullmatch(r"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}", cand_name):
                        name = cand_name
                        break
            else:
                if re.fullmatch(r"[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}", name):
                    name = f"Неизвестное устройство · {mac[-5:]}"
            devices.append({
                "mac": mac,
                "name": name,
                "connected": "Connected: yes" in info,
                "paired": "Paired: yes" in info,
                "battery": int(batt.group(1)) if batt else None,
                "rssi": int(rssi.group(1)) if rssi else None,
                "icon": ICONS.get(icon.group(1), "📶") if icon else "📶",
            })
    devices.sort(key=lambda d: (not d["connected"], not d["paired"],
                                -(d["rssi"] if d["rssi"] is not None else -999),
                                d["name"].lower()))
    # Многоканальные мышки вещают с отдельного адреса на каждый канал:
    # в списке это три одинаковые строки, сопрягается только активный канал.
    # Сопряжённые/подключённые не трогаем, из новых дублей оставляем
    # самый сильный сигнал (список уже отсортирован по нему).
    deduped, seen_names = [], set()
    for d in devices:
        if not d["connected"] and not d["paired"]:
            if d["name"] in seen_names:
                continue
            seen_names.add(d["name"])
        deduped.append(d)
    return deduped


def bt_session(steps, timeout=45):
    """Интерактивный bluetoothctl: [(команда, [маркеры конца шага]), ...].

    Нужен для сопряжения: обычный `bluetoothctl pair` без агента
    подтверждения падает с AuthenticationFailed на мышках и клавиатурах,
    которым нужен Just Works. Возвращает весь вывод сессии.
    """
    try:
        proc = subprocess.Popen(
            ["bluetoothctl"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, bufsize=0)
    except OSError as e:
        return f"Ошибка: {e}"
    out = ""
    deadline = time.monotonic() + timeout
    try:
        for cmd, markers in steps:
            proc.stdin.write(cmd + "\n")
            proc.stdin.flush()
            step_deadline = min(deadline, time.monotonic() + 30)
            while markers and time.monotonic() < step_deadline:
                ready, _, _ = select.select([proc.stdout], [], [], 0.5)
                if not ready:
                    continue
                chunk = os.read(proc.stdout.fileno(), 4096).decode(
                    "utf-8", "replace")
                if not chunk:
                    break
                out += chunk
                if any(m in out for m in markers):
                    break
            if time.monotonic() >= deadline:
                break
        proc.stdin.write("quit\n")
        proc.stdin.flush()
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        proc.kill()
    return out


def bt_pair_and_connect(mac, name):
    """Сопрячь и подключить, честно проверив результат по info."""
    out = bt_session([
        ("agent NoInputNoOutput", ["Agent registered", "Failed"]),
        ("default-agent", ["Default agent request successful", "Failed"]),
        (f"pair {mac}", ["Pairing successful", "Failed to pair",
                          "AlreadyExists"]),
        (f"trust {mac}", ["trust succeeded", "Failed"]),
        (f"connect {mac}", ["Connection successful", "Failed to connect"]),
    ])
    info = run(["bluetoothctl", "info", mac], timeout=5)
    if "Connected: yes" in info:
        return f"Подключено: {name}"
    if "Paired: yes" in info:
        return (f"Сопряжено, но {name} не подключилась. "
                "Проверь, что она включена и на том же канале.")
    fail = re.search(r"Failed to (?:pair|connect): (\S+)", out)
    reason = fail.group(1) if fail else "устройство не ответило"
    return (f"Не сопряглось ({reason}). Включи на {name} режим сопряжения "
            "ещё раз и сразу жми «Сопрячь».")


def bt_connect(mac, name):
    run(["bluetoothctl", "connect", mac], timeout=25)
    info = run(["bluetoothctl", "info", mac], timeout=5)
    if "Connected: yes" in info:
        return f"Подключено: {name}"
    return f"{name} не подключилась. Проверь, что она включена и рядом."

def brightness_percent():
    if not shutil.which("brightnessctl"):
        return None
    out = run(["brightnessctl", "-m", "info"], timeout=5)
    m = re.search(r",(\d+)%,", out)
    return int(m.group(1)) if m else None


# ---------------- Ночной свет (wlsunset) ----------------
# wlsunset работает только если композитор отдаёт протокол
# wlr-gamma-control-unstable-v1. У DriftWM это публично не задокументировано,
# поэтому не обещаем заранее: запускаем, ждём полсекунды и честно смотрим,
# жив ли процесс. Умер — показываем его последнюю строку из лога.
# Координаты приблизительные (район St. John's), для расчёта заката хватает.
NIGHT_LIGHT_CMD = ["wlsunset", "-l", "47.6", "-L", "-52.7",
                   "-T", "6500", "-t", "4000"]


def _night_light_paths():
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return (os.path.join(runtime, "bt-gui-wlsunset.pid"),
            os.path.join(runtime, "bt-gui-wlsunset.log"))


def night_light_pid():
    pidfile, _log = _night_light_paths()
    try:
        with open(pidfile) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            if b"wlsunset" in f.read():
                return pid
    except (OSError, ValueError):
        pass
    return None


def night_light_on():
    return night_light_pid() is not None


def set_night_light(state):
    """Включить/выключить ночной свет. Возвращает текст для статуса."""
    pidfile, logfile = _night_light_paths()
    pid = night_light_pid()
    if not state:
        if pid is not None:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        try:
            os.unlink(pidfile)
        except OSError:
            pass
        return "Ночной свет выключен."
    if pid is not None:
        return "Ночной свет уже включён."
    if not shutil.which("wlsunset"):
        return "wlsunset не найден, ночной свет включить нечем."
    try:
        with open(logfile, "wb") as log:
            proc = subprocess.Popen(NIGHT_LIGHT_CMD, stdout=log, stderr=log,
                                    start_new_session=True)
    except OSError as e:
        return f"Не удалось запустить wlsunset: {e}"
    with open(pidfile, "w") as f:
        f.write(str(proc.pid))
    time.sleep(0.6)
    if proc.poll() is not None:
        # Процесс умер сразу: скорее всего DriftWM не отдаёт gamma-control.
        try:
            os.unlink(pidfile)
        except OSError:
            pass
        detail = ""
        try:
            with open(logfile, errors="replace") as f:
                lines = [ln.strip() for ln in f if ln.strip()]
            if lines:
                detail = f" wlsunset сказал: {lines[-1]}"
        except OSError:
            pass
        return ("Ночной свет не включился: wlsunset сразу завершился. "
                "Похоже, DriftWM не отдаёт gamma-control." + detail)
    return "Ночной свет включён: экран потеплеет к вечеру по солнцу."


# ---------------- WiFi (nmcli) ----------------

def split_nmcli(line):
    """nmcli -t разделяет поля двоеточием, а двоеточие внутри значения
    экранирует обратным слешем. Обычный split(':') тут сломается на SSID
    вида 'Home:5G'."""
    fields, cur, i = [], "", 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
        elif ch == ":":
            fields.append(cur)
            cur = ""
            i += 1
        else:
            cur += ch
            i += 1
    fields.append(cur)
    return fields


def parse_wifi_list(out):
    """Разбор `nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY device wifi list`."""
    nets = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = split_nmcli(line)
        if len(parts) < 4:
            continue
        in_use, ssid, signal, security = parts[0], parts[1], parts[2], parts[3]
        if not ssid:
            continue  # скрытая сеть без имени, подключаться к ней вслепую не будем
        try:
            signal = int(signal)
        except ValueError:
            signal = 0
        net = {
            "ssid": ssid,
            "signal": signal,
            "security": security.strip(),
            "connected": in_use.strip() == "*",
        }
        old = nets.get(ssid)
        # Одна сеть может светиться с нескольких точек: оставляем самую сильную,
        # а подключённую не теряем никогда.
        if old is None or net["connected"] or (
                not old["connected"] and net["signal"] > old["signal"]):
            nets[ssid] = net
    return sorted(nets.values(),
                  key=lambda n: (not n["connected"], -n["signal"], n["ssid"].lower()))


def wifi_available():
    return shutil.which("nmcli") is not None


def wifi_radio_on():
    """True/False, а None = nmcli есть, но NetworkManager не отвечает."""
    if not wifi_available():
        return None
    out = run(["nmcli", "radio", "wifi"], timeout=5).strip()
    if out == "enabled":
        return True
    if out == "disabled":
        return False
    return None


def wifi_networks(rescan=False):
    if not wifi_available():
        return []
    out = run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
               "device", "wifi", "list", "--rescan", "yes" if rescan else "no"],
              timeout=20)
    return parse_wifi_list(out)


def wifi_saved_ssids():
    """Имена уже сохранённых подключений: к ним пароль спрашивать не надо."""
    if not wifi_available():
        return set()
    out = run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"], timeout=5)
    saved = set()
    for line in out.splitlines():
        parts = split_nmcli(line)
        if len(parts) >= 2 and "wireless" in parts[1]:
            saved.add(parts[0])
    return saved


def wifi_iface():
    if not wifi_available():
        return None
    out = run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"], timeout=5)
    for line in out.splitlines():
        parts = split_nmcli(line)
        if len(parts) >= 2 and parts[1] == "wifi":
            return parts[0]
    return None


def signal_bars(pct):
    if pct >= 75:
        return "▂▄▆█"
    if pct >= 50:
        return "▂▄▆"
    if pct >= 25:
        return "▂▄"
    return "▂"


# ---------------- быстрые настройки ----------------

def parse_volume(out):
    """`wpctl get-volume @DEFAULT_AUDIO_SINK@` -> 'Volume: 0.65 [MUTED]'."""
    m = re.search(r"Volume:\s*([0-9.]+)", out)
    if not m:
        return None
    return {"percent": round(float(m.group(1)) * 100),
            "muted": "[MUTED]" in out}


def volume_state(target="@DEFAULT_AUDIO_SINK@"):
    if not shutil.which("wpctl"):
        return None
    return parse_volume(run(["wpctl", "get-volume", target], timeout=5))


def parse_wpctl_sinks(out):
    """Разбор секции Sinks из `wpctl status`.

    Выглядит это примерно так:
         ├─ Sinks:
         │  *   51. Built-in Audio Analog Stereo [vol: 0.65]
         │      67. WH-1000XM4 [vol: 0.50]
    Звёздочка — текущий выход по умолчанию.
    """
    sinks = []
    in_sinks = False
    for line in out.splitlines():
        stripped = line.strip(" │├└─")
        if stripped == "Sinks:":
            in_sinks = True
            continue
        if in_sinks and stripped.endswith(":") and not stripped[0].isdigit():
            break  # началась следующая секция: Sources, Filters и т.д.
        if not in_sinks:
            continue
        m = re.match(r"^\s*[│├└─ ]*(\*)?\s*(\d+)\.\s+(.+?)"
                     r"(?:\s+\[vol:[^\]]*\])?\s*$", line)
        if m:
            sinks.append({"id": int(m.group(2)),
                          "name": m.group(3).strip(),
                          "default": m.group(1) == "*"})
    return sinks


def audio_sinks():
    if not shutil.which("wpctl"):
        return []
    return parse_wpctl_sinks(run(["wpctl", "status"], timeout=5))


def parse_rfkill(out):
    """Режим полёта = все радиомодули программно заблокированы."""
    soft = re.findall(r"Soft blocked:\s*(yes|no)", out)
    if not soft:
        return None
    return all(v == "yes" for v in soft)


def airplane_on():
    if not shutil.which("rfkill"):
        return None
    return parse_rfkill(run(["rfkill", "list"], timeout=5))


def laptop_battery():
    for base in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        try:
            with open(f"{base}/capacity") as f:
                pct = int(f.read().strip())
            with open(f"{base}/status") as f:
                status = f.read().strip()
        except (OSError, ValueError):
            continue
        return {"percent": pct, "status": status}
    return None



# ---------------- overlay и Waybar ----------------


# ---------------- новые функции 0.4.0 ----------------

def dnd_on():
    """Не беспокоить: DND в swaync."""
    out = run(["swaync-client", "-D"], timeout=5)
    if out.startswith("Ошибка"):
        return None
    return out.strip().lower() == "true"


def set_dnd(state):
    # swaync-client умеет только toggle: переключаем лишь если надо
    if dnd_on() == state:
        return "Уже так"
    return run(["swaync-client", "-d"], timeout=5)


def _caffeine_pidfile():
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(runtime, "bt-gui-caffeine.pid")


def caffeine_on():
    try:
        with open(_caffeine_pidfile()) as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def set_caffeine(state):
    """Не давать ноутбуку засыпать: systemd-inhibit держит сон, пока жив."""
    if state:
        if caffeine_on():
            return "Уже включён"
        try:
            proc = subprocess.Popen(
                ["systemd-inhibit", "--what=sleep:idle",
                 "--who=bt-gui", "--why=Не засыпать (bt-gui)",
                 "sleep", "infinity"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True)
        except OSError as e:
            return f"Ошибка: {e}"
        with open(_caffeine_pidfile(), "w") as f:
            f.write(str(proc.pid))
        return "Ноутбук не заснёт, пока тумблер включён"
    try:
        with open(_caffeine_pidfile()) as f:
            os.kill(int(f.read().strip()), signal.SIGTERM)
        os.unlink(_caffeine_pidfile())
    except (OSError, ValueError):
        pass
    return "Сон снова разрешён"


def keyboard_layout():
    """Текущая раскладка из niri, например 'English (US)'."""
    out = run(["niri", "msg", "-j", "keyboard-layouts"], timeout=5)
    try:
        data = json.loads(out)
        return data["names"][data["current_idx"]]
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def config_sync(action):
    """Ручная синхронизация конфигов: push своих или pull чужих."""
    repo = os.path.expanduser("~/NixOs-1")
    script = os.path.join(repo, "scripts",
                          "push-configs.sh" if action == "push"
                          else "auto-update-configs.sh")
    if not os.path.exists(script):
        return f"Не нашёл {script}"
    out = run([script], timeout=120)
    return out.strip().splitlines()[-1] if out.strip() else (
        "Конфиги отправлены в GitHub" if action == "push"
        else "Обновления проверены")


def pidfile_path():
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return os.path.join(runtime, "bt-gui.pid")


def running_pid():
    """PID уже открытой панели или None. Чужие и мёртвые PID не трогаем."""
    try:
        with open(pidfile_path()) as f:
            pid = int(f.read().strip())
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            cmdline = f.read().decode(errors="ignore")
    except (OSError, ValueError):
        return None
    if pid == os.getpid() or ("bt-gui" not in cmdline and "main.py" not in cmdline):
        return None
    return pid


def write_pidfile():
    try:
        with open(pidfile_path(), "w") as f:
            f.write(str(os.getpid()))
    except OSError:
        pass


def remove_pidfile():
    if running_pid() is None:
        try:
            with open(pidfile_path()) as f:
                if int(f.read().strip()) == os.getpid():
                    os.unlink(pidfile_path())
        except (OSError, ValueError):
            pass


def setup_layer_shell(window, anchor="bottom-left", margin_top=0):
    """Панель поверх окон у края экрана. False = библиотека недоступна,
    тогда окно откроется обычным, а не overlay."""
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell as LayerShell
    except (ValueError, ImportError) as e:
        print(f"gtk4-layer-shell недоступна ({e}), открываю обычное окно",
              file=sys.stderr)
        return False
    LayerShell.init_for_window(window)
    LayerShell.set_layer(window, LayerShell.Layer.OVERLAY)
    LayerShell.set_keyboard_mode(window, LayerShell.KeyboardMode.ON_DEMAND)
    vertical, _, horizontal = anchor.partition("-")
    LayerShell.set_anchor(window, LayerShell.Edge.TOP, vertical == "top")
    LayerShell.set_anchor(window, LayerShell.Edge.BOTTOM, vertical == "bottom")
    LayerShell.set_anchor(window, LayerShell.Edge.LEFT, horizontal == "left")
    LayerShell.set_anchor(window, LayerShell.Edge.RIGHT, horizontal == "right")
    LayerShell.set_margin(window, LayerShell.Edge.TOP if vertical == "top"
                          else LayerShell.Edge.BOTTOM, margin_top)
    LayerShell.set_margin(window, LayerShell.Edge.LEFT if horizontal == "left"
                          else LayerShell.Edge.RIGHT, 46 if horizontal == "left" else 8)
    return True


def waybar_status():
    """JSON для custom-модуля Waybar: иконка в баре, детали в подсказке."""
    lines = []
    radio = wifi_radio_on()
    if radio:
        ssid = None
        out = run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show",
                   "--active"], timeout=5)
        for line in out.splitlines():
            parts = split_nmcli(line)
            if len(parts) >= 2 and "wireless" in parts[1]:
                ssid = parts[0]
                break
        lines.append(f"WiFi: {ssid}" if ssid else "WiFi: включён, сети нет")
    elif radio is False:
        lines.append("WiFi: выключен")
    if bt_powered():
        out = run(["bluetoothctl", "devices", "Connected"], timeout=5)
        count = sum(1 for line in out.splitlines() if MAC_RE.match(line.strip()))
        lines.append(f"Bluetooth: включён, подключено устройств: {count}")
    else:
        lines.append("Bluetooth: выключен")
    vol = volume_state()
    if vol:
        lines.append("Громкость: заглушено" if vol["muted"]
                     else f"Громкость: {vol['percent']}%")
    batt = laptop_battery()
    if batt:
        lines.append(f"Батарея: {batt['percent']}%")
    airplane = airplane_on()
    if airplane:
        lines.append("Режим полёта: включён")
    print(json.dumps({
        "text": "✈ ⚙" if airplane else "⚙",
        "tooltip": "\n".join(lines),
        "class": ["airplane"] if airplane else [],
    }, ensure_ascii=False))
    return 0



THEME_CSS = """
@keyframes panel-in {
  from { opacity: 0; margin-left: -30px; }
  to   { opacity: 1; margin-left: 0; }
}
window {
  animation: panel-in 300ms cubic-bezier(0.22, 1.0, 0.36, 1.0);
  background-color: rgba(14, 14, 18, 0.97);
  color: #d8d8dc;
  border: 4px solid #b01212;
  border-radius: 14px;
  font-family: "JetBrainsMono Nerd Font", monospace;
  font-size: 13px;
}
label.dim-label { color: #8a8a92; }
button {
  background-color: #16161d;
  background-image: none;
  color: #f2f2f5;
  border: 2px solid #b01212;
  border-radius: 8px;
  padding: 6px 10px;
  box-shadow: none;
}
button label { color: #f2f2f5; }
button { transition: all 160ms ease; }
button:hover { background-color: #2a1218; border-color: #ff2a2a; }
button:active, button:checked { background-color: #b01212; color: #ffffff; }
button:active label, button:checked label { color: #ffffff; }
button:disabled { background-color: #101014; border-color: #3a2020; }
button:disabled label { color: #6a6a72; }
button.suggested-action { background-color: #b01212; color: #ffffff; }
button.destructive-action { background-color: #4a0d0d; color: #ff8a8a; }
switch { background-color: #2a2a32; border-radius: 999px; }
switch:checked { background-color: #b01212; }
switch slider { background-color: #d8d8dc; border-radius: 999px; }
scale trough { background-color: #2a2a32; border-radius: 999px; min-height: 6px; }
scale highlight { background-color: #b01212; border-radius: 999px; }
scale slider { background-color: #d8d8dc; border-radius: 999px; }
list.boxed-list { background-color: #121218; border: 1px solid #3a2020; border-radius: 10px; }
list.boxed-list row { padding: 4px; background-color: transparent; }
progressbar trough { background-color: #2a2a32; border-radius: 999px; min-height: 8px; }
progressbar progress { background-color: #b01212; border-radius: 999px; }
stackswitcher button { border: 2px solid #b01212; }
stackswitcher button:checked { background-color: #b01212; color: #ffffff; }
stackswitcher button:checked label { color: #ffffff; }
entry {
  background-color: #121218; color: #d8d8dc;
  border: 1px solid #3a2020; border-radius: 8px;
}
separator { background-color: #3a2020; min-height: 1px; }
scrollbar { background-color: transparent; }
scrollbar slider { background-color: #b01212; border-radius: 999px; min-width: 6px; }
scrollbar slider:hover { background-color: #ff2a2a; }
"""


def apply_theme():
    provider = Gtk.CssProvider()
    provider.load_from_data(THEME_CSS.encode())
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


# ---------------- окно ----------------

class Window(Gtk.ApplicationWindow):
    def __init__(self, app, start_tab="bluetooth", overlay=False,
                 anchor="bottom-left", margin_top=0):
        super().__init__(application=app, title="Fast Settings")
        apply_theme()
        # четверть экрана в ширину, половина в высоту
        width, height = 420, 360
        try:
            monitor = Gdk.Display.get_default().get_monitors()[0]
            geo = monitor.get_geometry()
            width, height = geo.width // 4, geo.height // 2
        except Exception:
            pass
        self.set_default_size(width, height)
        if overlay:
            setup_layer_shell(self, anchor, margin_top)
        self.busy = False
        self._action_buttons = []

        # Esc закрывает панель, как и положено overlay
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self.on_key)
        self.add_controller(keys)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(16)
        root.set_margin_bottom(16)
        root.set_margin_start(16)
        root.set_margin_end(16)
        self.set_child(root)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.add_titled(self.build_bt_page(), "bluetooth", "Bluetooth")
        self.stack.add_titled(self.build_wifi_page(), "wifi", "WiFi")
        self.stack.add_titled(self.build_quick_page(), "quick", "Быстрые")

        switcher = Gtk.StackSwitcher(stack=self.stack)
        switcher.set_halign(Gtk.Align.CENTER)
        root.append(switcher)
        root.append(self.stack)

        if start_tab in ("bluetooth", "wifi", "quick"):
            self.stack.set_visible_child_name(start_tab)
        self.refresh_bt()
        self.refresh_wifi()
        self.refresh_quick()

    def on_key(self, _ctrl, keyval, _keycode, _state):
        if keyval == 65307:  # Escape
            self.close()
            return True
        return False

    # ---------- страницы ----------
    def build_bt_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title = Gtk.Label(label="<b><big>Bluetooth</big></b>", use_markup=True, xalign=0)
        title.set_hexpand(True)
        self.switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.switch.connect("state-set", self.on_power)
        refresh_btn = Gtk.Button(label="↻", valign=Gtk.Align.CENTER)
        refresh_btn.set_tooltip_text("Обновить список")
        refresh_btn.connect("clicked", lambda _b: self.refresh_bt())
        head.append(title)
        head.append(refresh_btn)
        head.append(self.switch)
        page.append(head)

        self.status = Gtk.Label(label="", xalign=0)
        self.status.add_css_class("dim-label")
        page.append(self.status)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.listbox.add_css_class("boxed-list")
        scroll.set_child(self.listbox)
        page.append(scroll)

        self.scan_btn = Gtk.Button(label="Найти устройства")
        self.scan_btn.connect("clicked", self.on_scan)
        self._action_buttons.append(self.scan_btn)
        page.append(self.scan_btn)

        return page

    def build_wifi_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title = Gtk.Label(label="<b><big>WiFi</big></b>", use_markup=True, xalign=0)
        title.set_hexpand(True)
        self.wifi_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.wifi_switch.connect("state-set", self.on_wifi_power)
        refresh_btn = Gtk.Button(label="↻", valign=Gtk.Align.CENTER)
        refresh_btn.set_tooltip_text("Обновить список")
        refresh_btn.connect("clicked", lambda _b: self.refresh_wifi())
        head.append(title)
        head.append(refresh_btn)
        head.append(self.wifi_switch)
        page.append(head)

        self.wifi_status = Gtk.Label(label="", xalign=0)
        self.wifi_status.add_css_class("dim-label")
        self.wifi_status.set_wrap(True)
        page.append(self.wifi_status)

        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.wifi_list = Gtk.ListBox()
        self.wifi_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.wifi_list.add_css_class("boxed-list")
        scroll.set_child(self.wifi_list)
        page.append(scroll)

        self.wifi_scan_btn = Gtk.Button(label="Найти сети")
        self.wifi_scan_btn.connect("clicked", self.on_wifi_scan)
        self._action_buttons.append(self.wifi_scan_btn)
        page.append(self.wifi_scan_btn)
        return page


    def build_quick_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        title = Gtk.Label(label="<b><big>Быстрые настройки</big></b>",
                          use_markup=True, xalign=0)
        page.append(title)

        self.quick_status = Gtk.Label(label="", xalign=0)
        self.quick_status.add_css_class("dim-label")
        self.quick_status.set_wrap(True)
        page.append(self.quick_status)

        # Громкость
        vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        vol_row.append(Gtk.Label(label="🔊 Громкость"))
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume.set_hexpand(True)
        self.volume.set_draw_value(True)
        self.volume.connect("value-changed", self.on_volume)
        vol_row.append(self.volume)
        self.mute_btn = Gtk.Button(label="Заглушить")
        self.mute_btn.connect("clicked", lambda _b: self.on_mute("@DEFAULT_AUDIO_SINK@"))
        vol_row.append(self.mute_btn)
        page.append(vol_row)

        # Выход звука: динамики, наушники, HDMI и т.д.
        sink_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sink_label = Gtk.Label(label="🎧 Выход звука", xalign=0)
        sink_label.set_hexpand(True)
        sink_head.append(sink_label)
        sink_refresh = Gtk.Button(label="↻", valign=Gtk.Align.CENTER)
        sink_refresh.set_tooltip_text("Обновить список устройств")
        sink_refresh.connect("clicked", lambda _b: self.refresh_quick())
        sink_head.append(sink_refresh)
        page.append(sink_head)
        sink_scroll = Gtk.ScrolledWindow()
        sink_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sink_scroll.set_max_content_height(150)
        sink_scroll.set_propagate_natural_height(True)
        self.sink_list = Gtk.ListBox()
        self.sink_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.sink_list.add_css_class("boxed-list")
        sink_scroll.set_child(self.sink_list)
        page.append(sink_scroll)

        # Микрофон
        mic_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        mic_label = Gtk.Label(label="🎙 Микрофон", xalign=0)
        mic_label.set_hexpand(True)
        mic_row.append(mic_label)
        self.mic_btn = Gtk.Button(label="Заглушить")
        self.mic_btn.connect("clicked", lambda _b: self.on_mute("@DEFAULT_AUDIO_SOURCE@"))
        mic_row.append(self.mic_btn)
        page.append(mic_row)

        # Яркость
        bright_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bright_row.append(Gtk.Label(label="☀ Яркость"))
        self.bright = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        self.bright.set_hexpand(True)
        self.bright.set_draw_value(True)
        self.bright.connect("value-changed", self.on_brightness)
        bright_row.append(self.bright)
        page.append(bright_row)

        # Ночной свет (wlsunset, если DriftWM отдаёт gamma-control)
        night_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        night_label = Gtk.Label(label="🌓 Ночной свет", xalign=0)
        night_label.set_hexpand(True)
        night_row.append(night_label)
        self.night_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.night_switch.connect("state-set", self.on_night_light)
        night_row.append(self.night_switch)
        page.append(night_row)
        night_hint = Gtk.Label(
            label="Тёплый экран вечером, по солнцу.",
            xalign=0)
        night_hint.add_css_class("dim-label")
        night_hint.set_wrap(True)
        page.append(night_hint)

        # Режим полёта
        air_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        air_label = Gtk.Label(label="✈ Режим полёта", xalign=0)
        air_label.set_hexpand(True)
        air_row.append(air_label)
        self.airplane_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.airplane_switch.connect("state-set", self.on_airplane)
        air_row.append(self.airplane_switch)
        page.append(air_row)
        hint = Gtk.Label(label="Выключает сразу WiFi и Bluetooth.", xalign=0)
        hint.add_css_class("dim-label")
        page.append(hint)


        # Не беспокоить (swaync)
        dnd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        dnd_label = Gtk.Label(label="🔕 Не беспокоить", xalign=0)
        dnd_label.set_hexpand(True)
        dnd_row.append(dnd_label)
        self.dnd_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.dnd_switch.connect("state-set", self.on_dnd)
        dnd_row.append(self.dnd_switch)
        page.append(dnd_row)

        # Не засыпать (caffeine)
        caf_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        caf_label = Gtk.Label(label="☕ Не засыпать", xalign=0)
        caf_label.set_hexpand(True)
        caf_row.append(caf_label)
        self.caffeine_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.caffeine_switch.connect("state-set", self.on_caffeine)
        caf_row.append(self.caffeine_switch)
        page.append(caf_row)

        # Раскладка клавиатуры
        layout_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.layout_label = Gtk.Label(label="⌨ Раскладка: ?", xalign=0)
        self.layout_label.set_hexpand(True)
        layout_row.append(self.layout_label)
        layout_btn = Gtk.Button(label="Сменить (Super+Space)")
        layout_btn.connect("clicked", lambda _b: self.on_layout())
        layout_row.append(layout_btn)
        page.append(layout_row)

        # Синхронизация конфигов
        sync_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sync_push = Gtk.Button(label="⬆ Конфиги в GitHub")
        sync_push.set_hexpand(True)
        sync_push.connect("clicked", lambda _b: self.on_config_sync("push"))
        sync_pull = Gtk.Button(label="⬇ Проверить обновления")
        sync_pull.set_hexpand(True)
        sync_pull.connect("clicked", lambda _b: self.on_config_sync("pull"))
        sync_row.append(sync_push)
        sync_row.append(sync_pull)
        page.append(sync_row)

        # Батарея ноутбука
        self.battery_label = Gtk.Label(label="", xalign=0)
        page.append(self.battery_label)
        self.battery_bar = Gtk.ProgressBar()
        page.append(self.battery_bar)

        page.append(Gtk.Separator())
        shot_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        shot_all = Gtk.Button(label="📷 Скриншот экрана")
        shot_all.set_hexpand(True)
        shot_all.connect("clicked", lambda _b: self.on_screenshot(region=False))
        shot_region = Gtk.Button(label="✂ Скриншот области")
        shot_region.set_hexpand(True)
        shot_region.connect("clicked", lambda _b: self.on_screenshot(region=True))
        shot_row.append(shot_all)
        shot_row.append(shot_region)
        page.append(shot_row)

        power_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        for label, action in (("🔒 Блокировка", "lock"), ("🌙 Сон", "suspend"),
                              ("↻ Перезагрузка", "reboot"), ("⏻ Выключение", "poweroff")):
            btn = Gtk.Button(label=label)
            btn.set_hexpand(True)
            if action in ("reboot", "poweroff"):
                btn.add_css_class("destructive-action")
            btn.connect("clicked", lambda _b, a=action: self.on_power_action(a))
            power_row.append(btn)
        page.append(power_row)
        scroll = Gtk.ScrolledWindow(vexpand=True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(page)
        return scroll

    # ---------- фоновая работа ----------
    def bg(self, work, done=None, refresh="bt"):
        if self.busy:
            return
        self.busy = True
        for btn in self._action_buttons:
            btn.set_sensitive(False)

        def target():
            result = work()
            GLib.idle_add(finish, result)

        def finish(result):
            self.busy = False
            for btn in self._action_buttons:
                btn.set_sensitive(True)
            if done:
                done(result)
            if refresh in ("bt", "all"):
                self.refresh_bt()
            if refresh in ("wifi", "all"):
                self.refresh_wifi()
            if refresh in ("quick", "all"):
                self.refresh_quick()
            return False

        threading.Thread(target=target, daemon=True).start()

    # ---------- Bluetooth: действия ----------
    def on_power(self, _switch, state):
        def work():
            if state:
                run(["rfkill", "unblock", "bluetooth"], timeout=5)
            return run(["bluetoothctl", "power", "on" if state else "off"], timeout=10)
        self.bg(work)
        return False

    def on_scan(self, _btn):
        self.status.set_text("Ищу устройства, 8 секунд…")

        def done(_result):
            # Имена часто разрешаются с задержкой, перечитаем список ещё пару раз
            for delay in (3000, 7000):
                GLib.timeout_add(delay, lambda: (self.refresh_bt(), False)[1])

        self.bg(lambda: run(["bluetoothctl", "--timeout", "8", "scan", "on"], timeout=15), done)

    def on_device(self, dev):
        mac, name = dev["mac"], dev["name"]
        self._bt_notice = None
        if dev["connected"]:
            self.status.set_text(f"Отключаю {name}…")
            self.bg(lambda: run(["bluetoothctl", "disconnect", mac], timeout=15),
                    refresh="all")
        elif dev["paired"]:
            self.status.set_text(f"Подключаю {name}…")
            self.bg(lambda: bt_connect(mac, name),
                    done=lambda msg: setattr(self, "_bt_notice", msg),
                    refresh="all")
        else:
            self.status.set_text(f"Сопрягаю {name}…")
            self.bg(lambda: bt_pair_and_connect(mac, name),
                    done=lambda msg: setattr(self, "_bt_notice", msg),
                    refresh="all")

    def on_brightness(self, scale):
        value = int(scale.get_value())
        if getattr(self, "_bright_timer", None):
            GLib.source_remove(self._bright_timer)
        self._bright_timer = GLib.timeout_add(
            120, lambda: (run(["brightnessctl", "set", f"{value}%"], timeout=5), False)[1]
        )

    # ---------- WiFi: действия ----------
    def on_wifi_power(self, _switch, state):
        self.wifi_status.set_text("Включаю WiFi…" if state else "Выключаю WiFi…")
        self.bg(lambda: run(["nmcli", "radio", "wifi", "on" if state else "off"], timeout=10),
                refresh="wifi")
        return False

    def on_wifi_scan(self, _btn):
        self.wifi_status.set_text("Ищу сети…")
        self.bg(lambda: wifi_networks(rescan=True), refresh="wifi")

    def on_wifi_network(self, net):
        ssid = net["ssid"]
        if net["connected"]:
            iface = wifi_iface()
            if not iface:
                self.wifi_status.set_text("Не нашёл WiFi-адаптер, отключать нечего.")
                return
            self.wifi_status.set_text(f"Отключаюсь от {ssid}…")
            self.bg(lambda: run(["nmcli", "device", "disconnect", iface], timeout=15),
                    refresh="wifi")
            return

        open_net = net["security"] in ("", "--")
        if open_net or ssid in wifi_saved_ssids():
            self.wifi_status.set_text(f"Подключаюсь к {ssid}…")
            self.bg(lambda: run(["nmcli", "device", "wifi", "connect", ssid], timeout=40),
                    done=lambda out: self.wifi_result(ssid, out), refresh="wifi")
        else:
            self.ask_password(net)

    def wifi_result(self, ssid, out):
        if "successfully" in out.lower() or "успешно" in out.lower():
            self.wifi_status.set_text(f"Подключено к {ssid}")
        elif out.strip():
            # nmcli честно пишет причину: неверный пароль, сеть пропала и т.д.
            self.wifi_status.set_text(out.strip().splitlines()[-1])

    def ask_password(self, net):
        win = Gtk.Window(title=f"Пароль от {net['ssid']}", transient_for=self, modal=True)
        win.set_default_size(340, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        box.append(Gtk.Label(label=f"Сеть «{net['ssid']}» защищена паролем.", xalign=0))
        entry = Gtk.Entry(visibility=False, placeholder_text="Пароль")
        entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        box.append(entry)
        show = Gtk.CheckButton(label="Показать пароль")
        show.connect("toggled", lambda b: entry.set_visibility(b.get_active()))
        box.append(show)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="Отмена")
        cancel.connect("clicked", lambda _b: win.close())
        ok = Gtk.Button(label="Подключиться")
        ok.add_css_class("suggested-action")

        def connect(_b=None):
            password = entry.get_text()
            win.close()
            if not password:
                return
            ssid = net["ssid"]
            self.wifi_status.set_text(f"Подключаюсь к {ssid}…")
            self.bg(lambda: run(["nmcli", "device", "wifi", "connect", ssid,
                                 "password", password], timeout=40),
                    done=lambda out: self.wifi_result(ssid, out), refresh="wifi")

        ok.connect("clicked", connect)
        entry.connect("activate", connect)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        win.set_child(box)
        win.present()
        entry.grab_focus()


    # ---------- быстрые настройки: действия ----------
    def on_volume(self, scale):
        if getattr(self, "_updating_quick", False):
            return
        value = int(scale.get_value())
        if getattr(self, "_vol_timer", None):
            GLib.source_remove(self._vol_timer)
        self._vol_timer = GLib.timeout_add(
            120,
            lambda: (run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@",
                          f"{value}%"], timeout=5), False)[1])

    def on_sink(self, sink):
        self.quick_status.set_text(f"Переключаю звук на {sink['name']}…")
        self.bg(lambda: run(["wpctl", "set-default", str(sink["id"])], timeout=5),
                done=lambda out: self.quick_status.set_text(
                    out.strip() or f"Звук теперь идёт на {sink['name']}"),
                refresh="quick")

    def refresh_sinks(self):
        while True:
            row = self.sink_list.get_row_at_index(0)
            if row is None:
                break
            self.sink_list.remove(row)
        sinks = audio_sinks()
        if not sinks:
            label = Gtk.Label(label="Устройства вывода не найдены. "
                                    "Подключи наушники и нажми ↻.")
            label.set_margin_top(8)
            label.set_margin_bottom(8)
            label.set_margin_start(10)
            label.set_xalign(0)
            self.sink_list.append(label)
            return
        for sink in sinks:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            box.set_margin_start(10)
            box.set_margin_end(10)
            dot = "🟢 " if sink["default"] else ""
            name = Gtk.Label(
                label=f"{dot}{GLib.markup_escape_text(sink['name'])}",
                use_markup=True, xalign=0)
            name.set_hexpand(True)
            name.set_wrap(True)
            box.append(name)
            btn = Gtk.Button(label="Текущий" if sink["default"] else "Выбрать",
                             valign=Gtk.Align.CENTER)
            btn.set_sensitive(not sink["default"])
            if not sink["default"]:
                btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda _b, sk=sink: self.on_sink(sk))
            box.append(btn)
            self.sink_list.append(box)

    def on_mute(self, target):
        self.bg(lambda: run(["wpctl", "set-mute", target, "toggle"], timeout=5),
                refresh="quick")

    def on_night_light(self, _switch, state):
        self.quick_status.set_text("Включаю ночной свет…" if state
                                   else "Выключаю ночной свет…")
        self.bg(lambda: set_night_light(state),
                done=lambda out: self.quick_status.set_text(out),
                refresh="quick")
        return False

    def on_airplane(self, _switch, state):
        self.quick_status.set_text("Включаю режим полёта…" if state
                                   else "Выключаю режим полёта…")

        def done(out):
            if out.strip():
                self.quick_status.set_text(out.strip().splitlines()[-1])

        self.bg(lambda: run(["rfkill", "block" if state else "unblock", "all"],
                            timeout=10),
                done=done, refresh="all")
        return False


    def on_dnd(self, _switch, state):
        self.bg(lambda: set_dnd(state),
                done=lambda out: self.quick_status.set_text(
                    "Уведомления заглушены" if state else "Уведомления снова видны"),
                refresh="quick")
        return False

    def on_caffeine(self, _switch, state):
        self.bg(lambda: set_caffeine(state),
                done=lambda out: self.quick_status.set_text(out),
                refresh="quick")
        return False

    def on_layout(self):
        self.bg(lambda: run(["niri", "msg", "action", "switch-layout", "next"],
                            timeout=5),
                refresh="quick")

    def on_config_sync(self, action):
        self.quick_status.set_text("Синхронизирую конфиги…")
        self.bg(lambda: config_sync(action),
                done=lambda out: self.quick_status.set_text(out),
                refresh="quick")

    def refresh_quick(self):
        self.refresh_sinks()
        self._updating_quick = True
        try:
            vol = volume_state()
            if vol is None:
                self.volume.set_sensitive(False)
                self.mute_btn.set_sensitive(False)
                self.quick_status.set_text("wpctl не найден, громкостью управлять нечем.")
            else:
                self.volume.set_value(min(vol["percent"], 100))
                self.mute_btn.set_label("Включить звук" if vol["muted"] else "Заглушить")
            mic = volume_state("@DEFAULT_AUDIO_SOURCE@")
            if mic is None:
                self.mic_btn.set_sensitive(False)
            else:
                self.mic_btn.set_label("Включить микрофон" if mic["muted"]
                                       else "Заглушить микрофон")
            pct = brightness_percent()
            if pct is None:
                self.bright.set_sensitive(False)
            else:
                self.bright.set_value(pct)
            air = airplane_on()
            if air is None:
                self.airplane_switch.set_sensitive(False)
            else:
                self.airplane_switch.set_active(air)
            self.night_switch.set_sensitive(bool(shutil.which("wlsunset")))
            self.night_switch.set_active(night_light_on())
            dnd = dnd_on()
            self.dnd_switch.set_sensitive(dnd is not None)
            if dnd is not None:
                self.dnd_switch.set_active(dnd)
            self.caffeine_switch.set_active(caffeine_on())
            layout = keyboard_layout()
            self.layout_label.set_text(
                f"⌨ Раскладка: {layout}" if layout else "⌨ Раскладка: ?")
            batt = laptop_battery()
            if batt is None:
                self.battery_label.set_text("🔋 Батарея ноутбука не найдена")
                self.battery_bar.set_fraction(0)
            else:
                states = {"Charging": "заряжается", "Discharging": "разряжается",
                          "Full": "полная", "Not charging": "не заряжается"}
                state = states.get(batt["status"], batt["status"])
                self.battery_label.set_text(
                    f"🔋 Батарея ноутбука: {batt['percent']}% · {state}")
                self.battery_bar.set_fraction(batt["percent"] / 100)
        finally:
            self._updating_quick = False


    # ---------- подтверждение, скриншот, питание ----------
    def confirm(self, title, text, action_label, work, destructive=False):
        win = Gtk.Window(title=title, transient_for=self, modal=True)
        win.set_default_size(340, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)
        label = Gtk.Label(label=text, xalign=0)
        label.set_wrap(True)
        box.append(label)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="Отмена")
        cancel.connect("clicked", lambda _b: win.close())
        ok = Gtk.Button(label=action_label)
        ok.add_css_class("destructive-action" if destructive else "suggested-action")

        def go(_b):
            win.close()
            work()

        ok.connect("clicked", go)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        win.set_child(box)
        win.present()

    def on_screenshot(self, region=False):
        if not shutil.which("grim") or (region and not shutil.which("slurp")):
            self.quick_status.set_text("grim/slurp не найдены, скриншот сделать нечем.")
            return
        pictures = os.path.expanduser("~/Pictures")
        os.makedirs(pictures, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        path = os.path.join(pictures, f"screenshot-{stamp}.png")
        # Панель прячется, чтобы не попасть в кадр и не мешать выбору области
        self.set_visible(False)

        def work():
            if region:
                geom = run(["slurp"], timeout=120).strip()
                if not geom or geom.startswith("Ошибка"):
                    return "Скриншот отменён"
                out = run(["grim", "-g", geom, path], timeout=15)
            else:
                out = run(["grim", path], timeout=15)
            if os.path.exists(path):
                return f"Скриншот сохранён: {path}"
            return out.strip() or "Не получилось сделать скриншот"

        def done(result):
            self.set_visible(True)
            self.present()
            self.quick_status.set_text(result)

        # Небольшая пауза, чтобы окно успело исчезнуть с экрана
        GLib.timeout_add(350, lambda: (self.bg(work, done=done, refresh="none"), False)[1])

    def on_power_action(self, action):
        if action == "lock":
            # Сработает, только если в DriftWM настроен локер экрана
            self.set_visible(False)
            self.bg(lambda: run(["swaylock"], timeout=3600),
                    done=lambda out: (self.set_visible(True), self.present()),
                    refresh="quick")
        elif action == "suspend":
            self.confirm("Сон", "Отправить ноутбук в сон? Несохранённое не потеряется, "
                                "но сеть и Bluetooth на время сна отвалятся.",
                         "В сон",
                         lambda: self.bg(
                             lambda: run(["systemctl", "suspend"], timeout=15),
                             refresh="all"))
        elif action == "reboot":
            self.confirm("Перезагрузка", "Перезагрузить ноутбук сейчас? "
                                         "Несохранённая работа пропадёт.",
                         "Перезагрузить",
                         lambda: run(["systemctl", "reboot"], timeout=15),
                         destructive=True)
        elif action == "poweroff":
            self.confirm("Выключение", "Выключить ноутбук сейчас? "
                                       "Несохранённая работа пропадёт.",
                         "Выключить",
                         lambda: run(["systemctl", "poweroff"], timeout=15),
                         destructive=True)

    def on_forget_device(self, dev):
        self.confirm(
            "Забыть устройство",
            f"Удалить «{dev['name']}» из сопряжённых? Потом придётся сопрягать заново.",
            "Забыть",
            lambda: self.bg(
                lambda: run(["bluetoothctl", "remove", dev["mac"]], timeout=15)),
            destructive=True)

    # ---------- отрисовка: Bluetooth ----------
    def refresh_bt(self):
        powered = bt_powered()
        self.switch.set_active(powered)
        if not powered:
            self.status.set_text("Bluetooth выключен")
        elif not self.busy:
            self.status.set_text(getattr(self, "_bt_notice", None) or "Включён")

        while True:
            row = self.listbox.get_row_at_index(0)
            if row is None:
                break
            self.listbox.remove(row)

        if not powered:
            return

        devices = bt_devices()
        if not devices:
            label = Gtk.Label(label="Устройств пока нет. Нажми «Найти устройства».")
            label.set_margin_top(12)
            label.set_margin_bottom(12)
            self.listbox.append(label)
            return

        for dev in devices:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(10)
            box.set_margin_end(10)

            box.append(Gtk.Label(label=f"<big>{dev['icon']}</big>", use_markup=True))

            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            texts.set_hexpand(True)
            dot = "🟢 " if dev["connected"] else ""
            texts.append(Gtk.Label(label=f"{dot}<b>{GLib.markup_escape_text(dev['name'])}</b>",
                                   use_markup=True, xalign=0))
            if dev["connected"]:
                meta = "Подключено"
                if dev["battery"] is not None:
                    meta += f" · заряд {dev['battery']}%"
            elif dev["paired"]:
                meta = "Сопряжено · не подключено"
            else:
                meta = "Новое устройство рядом"
                if dev["rssi"] is not None:
                    # RSSI ближе к нулю = устройство ближе. -40 рядом, -90 далеко.
                    bars = "▂▄▆█" if dev["rssi"] > -55 else "▂▄▆" if dev["rssi"] > -70 \
                        else "▂▄" if dev["rssi"] > -85 else "▂"
                    meta += f" · сигнал {bars} {dev['rssi']} dBm"
            meta_label = Gtk.Label(label=meta, xalign=0)
            meta_label.add_css_class("dim-label")
            texts.append(meta_label)
            if dev["connected"] and dev["battery"] is not None:
                bar = Gtk.ProgressBar(fraction=dev["battery"] / 100)
                texts.append(bar)
            box.append(texts)

            btn = Gtk.Button(
                label="Отключить" if dev["connected"]
                else "Подключить" if dev["paired"] else "Сопрячь",
                valign=Gtk.Align.CENTER,
            )
            if not dev["connected"]:
                btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda _b, d=dev: self.on_device(d))
            box.append(btn)
            if dev["paired"]:
                forget = Gtk.Button(label="Забыть", valign=Gtk.Align.CENTER)
                forget.connect("clicked", lambda _b, d=dev: self.on_forget_device(d))
                box.append(forget)

            self.listbox.append(box)

    # ---------- отрисовка: WiFi ----------
    def refresh_wifi(self):
        while True:
            row = self.wifi_list.get_row_at_index(0)
            if row is None:
                break
            self.wifi_list.remove(row)

        if not wifi_available():
            self.wifi_switch.set_sensitive(False)
            self.wifi_scan_btn.set_sensitive(False)
            self.wifi_status.set_text("nmcli не найден. WiFi тут управляется через "
                                      "NetworkManager, его надо включить в конфиге NixOS.")
            return

        on = wifi_radio_on()
        if on is None:
            self.wifi_switch.set_sensitive(False)
            self.wifi_scan_btn.set_sensitive(False)
            self.wifi_status.set_text(
                "NetworkManager не отвечает. Включи его в конфиге NixOS: "
                "networking.networkmanager.enable = true; потом sns и перезагрузка.")
            return
        self.wifi_switch.set_active(on)
        if not on:
            self.wifi_status.set_text("WiFi выключен")
            return
        if not self.busy:
            self.wifi_status.set_text("Включён")

        nets = wifi_networks(rescan=False)
        if not nets:
            label = Gtk.Label(label="Сетей пока не видно. Нажми «Найти сети».")
            label.set_margin_top(12)
            label.set_margin_bottom(12)
            self.wifi_list.append(label)
            return

        for net in nets:
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(8)
            box.set_margin_bottom(8)
            box.set_margin_start(10)
            box.set_margin_end(10)

            lock = "🔒" if net["security"] not in ("", "--") else "🔓"
            box.append(Gtk.Label(label=f"<big>{lock}</big>", use_markup=True))

            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            texts.set_hexpand(True)
            dot = "🟢 " if net["connected"] else ""
            texts.append(Gtk.Label(
                label=f"{dot}<b>{GLib.markup_escape_text(net['ssid'])}</b>",
                use_markup=True, xalign=0))
            meta = f"Сигнал {signal_bars(net['signal'])} {net['signal']}%"
            if net["connected"]:
                meta = "Подключено · " + meta.lower()
            elif net["security"] not in ("", "--"):
                meta += f" · {net['security']}"
            else:
                meta += " · открытая"
            meta_label = Gtk.Label(label=meta, xalign=0)
            meta_label.add_css_class("dim-label")
            texts.append(meta_label)
            box.append(texts)

            btn = Gtk.Button(label="Отключить" if net["connected"] else "Подключить",
                             valign=Gtk.Align.CENTER)
            if not net["connected"]:
                btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda _b, n=net: self.on_wifi_network(n))
            box.append(btn)

            self.wifi_list.append(box)



def check():
    """bt-gui --check: что из внешних команд на месте. Удобно скинуть вывод сюда."""
    tools = ["bluetoothctl", "brightnessctl", "nmcli", "wpctl", "rfkill",
             "grim", "slurp", "loginctl", "systemctl", "wlsunset",
             "swaync-client", "niri", "swaylock", "systemd-inhibit"]
    print(f"bt-gui {VERSION}")
    for tool in tools:
        print(f"{tool}: {shutil.which(tool) or 'НЕ НАЙДЕН'}")
    print(f"Bluetooth включён: {bt_powered()}")
    radio = wifi_radio_on()
    print("WiFi:", {True: "включён", False: "выключен",
                    None: "NetworkManager не отвечает"}[radio])
    print(f"Громкость: {volume_state()}")
    print(f"Выходы звука: {audio_sinks()}")
    print(f"Режим полёта: {airplane_on()}")
    print(f"Ночной свет (wlsunset): {'включён' if night_light_on() else 'выключен'}")
    print(f"Батарея ноутбука: {laptop_battery()}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="bt-gui",
        description="Fast Settings Overlay: Bluetooth, WiFi и быстрые настройки")
    parser.add_argument("--tab", choices=["bluetooth", "bt", "wifi", "quick", "settings"],
                        default="bluetooth",
                        help="какую вкладку открыть сразу (для хоткеев)")
    parser.add_argument("--version", action="version", version=f"bt-gui {VERSION}")
    parser.add_argument("--check", action="store_true",
                        help="проверить внешние команды и выйти, без окна")
    parser.add_argument("--overlay", action="store_true",
                        help="открыть поверх окон у края экрана (gtk4-layer-shell)")
    parser.add_argument("--toggle", action="store_true",
                        help="если панель уже открыта, закрыть её, иначе открыть")
    parser.add_argument("--anchor", default="bottom-left",
                        choices=["top-right", "top-left",
                                 "bottom-right", "bottom-left"],
                        help="угол экрана для overlay")
    parser.add_argument("--margin-top", type=int, default=0,
                        help="отступ overlay от верхнего/нижнего края, под высоту бара")
    parser.add_argument("--waybar-status", action="store_true",
                        help="напечатать JSON для custom-модуля Waybar и выйти")
    args = parser.parse_args(argv)
    if args.check:
        return check()
    if args.waybar_status:
        return waybar_status()
    if args.toggle:
        pid = running_pid()
        if pid is not None:
            os.kill(pid, signal.SIGTERM)
            return 0
    start_tab = {"bt": "bluetooth", "settings": "quick"}.get(args.tab, args.tab)

    # NON_UNIQUE: каждый запуск по хоткею открывает своё окно, а не будит старое
    app = Gtk.Application(application_id="local.bt-gui",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda a: Window(
        a, start_tab, overlay=args.overlay, anchor=args.anchor,
        margin_top=args.margin_top).present())
    write_pidfile()
    try:
        return app.run(None)
    finally:
        remove_pidfile()


if __name__ == "__main__":
    sys.exit(main())
