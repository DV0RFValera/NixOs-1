#!/usr/bin/env python3
"""APK + OBB установщик с GUI (Python + GTK4), v0.2.0.

Вкладка «APK + OBB»: выбираешь устройство, APK и OBB (файл .obb,
.zip архив или папку), жмёшь «Установить» - программа ставит APK
через adb и копирует OBB в /sdcard/Android/obb/<пакет>/.

Вкладка «Части архива»: безопасно склеивает части .001, .002, ...
(готовый архив не перезаписывает, проверяет размер и CRC),
распаковывает zip и заливает папку игры (например game для
Alyx Jailbreak) на устройство. Работает с телефоном и с Quest,
всем, что видит adb.
"""

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

APP_ID = "local.apk-installer-gui"
OBB_NAME_RE = re.compile(r"^(main|patch)\.(\d+)\.(.+)\.obb$", re.IGNORECASE)


# ---------- логика без GUI (можно тестировать отдельно) ----------

def list_devices():
    """Список устройств adb: [(serial, описание), ...] только в состоянии device."""
    try:
        out = subprocess.run(
            ["adb", "devices", "-l"], capture_output=True, text=True, timeout=15
        ).stdout
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    devices = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            serial = parts[0]
            model = ""
            for p in parts[2:]:
                if p.startswith("model:"):
                    model = p[len("model:"):].replace("_", " ")
            devices.append((serial, model or serial))
    return devices


def collect_obb_files(source):
    """Из .obb файла, .zip архива или папки достаёт список .obb файлов.

    Возвращает (список_путей, временная_папка_или_None).
    Временную папку вызывающий должен удалить после копирования.
    """
    src = Path(source)
    if src.is_dir():
        return sorted(p for p in src.rglob("*") if p.is_file() and p.suffix.lower() == ".obb"), None
    if src.suffix.lower() == ".zip":
        tmp = tempfile.mkdtemp(prefix="obb-unpack-")
        with zipfile.ZipFile(src) as zf:
            zf.extractall(tmp)
        files = sorted(p for p in Path(tmp).rglob("*") if p.is_file() and p.suffix.lower() == ".obb")
        return files, tmp
    if src.suffix.lower() == ".obb":
        return [src], None
    return [], None


def detect_package(apk_path, obb_files):
    """Пакет игры: aapt2/aapt, если есть, иначе из имени OBB."""
    if apk_path:
        if shutil.which("aapt2"):
            try:
                out = subprocess.run(
                    ["aapt2", "dump", "packagename", apk_path],
                    capture_output=True, text=True, timeout=20,
                ).stdout.strip()
                if out:
                    return out.splitlines()[0].strip()
            except subprocess.TimeoutExpired:
                pass
        if shutil.which("aapt"):
            try:
                out = subprocess.run(
                    ["aapt", "dump", "badging", apk_path],
                    capture_output=True, text=True, timeout=20,
                ).stdout
                m = re.search(r"package: name='([^']+)'", out)
                if m:
                    return m.group(1)
            except subprocess.TimeoutExpired:
                pass
    for f in obb_files:
        m = OBB_NAME_RE.match(Path(f).name)
        if m:
            return m.group(3)
    return ""


BATTERY_LEVEL_RE = re.compile(r"^\s*level:\s*(\d+)\s*$", re.MULTILINE)


def parse_battery_level(dumpsys_text):
    """Уровень заряда из `adb shell dumpsys battery`, или None."""
    m = BATTERY_LEVEL_RE.search(dumpsys_text or "")
    if not m:
        return None
    level = int(m.group(1))
    return level if 0 <= level <= 100 else None


def battery_block_reason(level, total_bytes):
    """Причина остановить установку до копирования, или None.

    Quest на USB-порту ноутбука может разряжаться прямо на проводе,
    поэтому большой OBB на низком заряде лучше не начинать.
    """
    if level is None:
        return None
    gb = total_bytes / (1024 ** 3)
    if level < 15:
        return (f"заряд устройства {level}%, это слишком мало даже для небольшой "
                "установки. Заряди от розетки хотя бы до 30% и попробуй снова")
    if total_bytes >= 1024 ** 3 and level < 30:
        return (f"заряд устройства {level}%, а копировать надо {gb:.1f} ГБ. "
                "Остановил до установки, чтобы устройство не умерло посреди копирования. "
                "Заряди от розетки хотя бы до 30-40%: USB-порт ноутбука Quest может не держать")
    if total_bytes >= 200 * 1024 ** 2 and level < 20:
        return (f"заряд устройства {level}%, а копировать надо {gb:.1f} ГБ. "
                "Заряди от розетки хотя бы до 30% и попробуй снова")
    return None


def payload_size(apk, obb_files, extracted_dir):
    """Сколько байт предстоит поставить и скопировать."""
    total = 0
    try:
        total += Path(apk).stat().st_size
    except OSError:
        pass
    for f in obb_files:
        try:
            total += Path(f).stat().st_size
        except OSError:
            pass
    if extracted_dir:
        for p in Path(extracted_dir).rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    return total


# ---------- части архива: безопасная склейка, распаковка, папка игры ----------

VERSION = "0.2.0"
PART_RE = re.compile(r"^(.+)\.(\d{3})$")
DEFAULT_GAME_TARGET = "/sdcard/AlyxJailbreak/game/"


def human_size(num):
    for unit in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if num < 1024 or unit == "ТБ":
            return f"{num:.1f} {unit}" if unit != "Б" else f"{int(num)} Б"
        num /= 1024


def find_split_parts(source):
    """Находит все части .001, .002, ... по первой части или папке с ними.

    Возвращает (путь_готового_архива, [части по порядку]).
    Падает с понятной ошибкой, если части не хватает или она пустая.
    """
    src = Path(source)
    if src.is_dir():
        firsts = sorted(p for p in src.iterdir()
                        if p.is_file() and p.name.endswith(".001"))
        if not firsts:
            raise RuntimeError(f"В папке {src} нет файла вида имя.zip.001. "
                               "Выбери папку, где лежат части архива.")
        if len(firsts) > 1:
            names = ", ".join(p.name for p in firsts)
            raise RuntimeError(f"В папке несколько архивов ({names}). "
                               "Выбери первую часть нужного кнопкой «Первая часть…».")
        src = firsts[0]
    m = PART_RE.match(src.name)
    if not m:
        raise RuntimeError(f"Это не часть архива вида имя.zip.001: {src.name}")
    base, first_idx = m.group(1), int(m.group(2))
    if first_idx != 1:
        raise RuntimeError(f"Выбери первую часть (.001), а не .{first_idx:03d}: "
                           "по ней находятся остальные.")
    found = {}
    for p in src.parent.iterdir():
        mm = PART_RE.match(p.name)
        if mm and mm.group(1) == base and p.is_file():
            found[int(mm.group(2))] = p
    if 1 not in found:
        raise RuntimeError(f"Первая часть не найдена рядом с {src.name}.")
    last = max(found)
    missing = [i for i in range(1, last + 1) if i not in found]
    if missing:
        names = ", ".join(f".{i:03d}" for i in missing)
        raise RuntimeError(f"Не хватает частей: {names}. Докачай их в ту же папку "
                           "и попробуй снова. Ничего не трогал.")
    parts = [found[i] for i in range(1, last + 1)]
    empty = [p.name for p in parts if p.stat().st_size == 0]
    if empty:
        raise RuntimeError(f"Пустые части (0 байт): {', '.join(empty)}. "
                           "Перекачай их. Ничего не трогал.")
    return src.parent / base, parts


def verify_zip(path, log, archive_name=None):
    """Проверяет zip целиком (CRC всех файлов). True, если проверил.

    archive_name - настоящее имя архива, когда проверяем временный
    файл склейки (у него имя вида архив.zip.tmp-123, по нему zip
    не распознать).
    """
    path = Path(path)
    name = archive_name or path.name
    if not zipfile.is_zipfile(path):
        if name.lower().endswith(".zip"):
            raise RuntimeError(
                f"{name} не похож на целый zip архив. Скорее всего, "
                "не хватает последних частей или какая-то часть битая. "
                "Части не трогал.")
        log(f"{name} не zip, проверку CRC пропускаю "
            "(распаковывать программа умеет только zip).")
        return False
    log("Проверяю архив целиком (CRC всех файлов, это займёт время)...")
    with zipfile.ZipFile(path) as zf:
        bad = zf.testzip()
    if bad:
        raise RuntimeError(f"Архив битый: CRC не сошёлся у файла {bad}. "
                           "Скорее всего, какая-то часть скачалась с ошибкой, "
                           "перекачай части. Сами части не трогал.")
    log("Архив целый, CRC сошёлся.")
    return True


def merge_split_archive(source, log=print):
    """Безопасно склеивает части .001, .002, ... в готовый архив.

    Правила, чтобы история с обнулённым архивом не повторилась:
    готовый непустой архив никогда не перезаписывается, склейка идёт
    во временный файл, размер сверяется с суммой частей, zip
    проверяется по CRC, и только потом временный файл становится
    архивом. Возвращает (путь_архива, True_если_склеил_сейчас).
    """
    target, parts = find_split_parts(source)
    total = sum(p.stat().st_size for p in parts)
    log(f"Частей нашлось: {len(parts)}, суммарно {human_size(total)}.")
    for p in parts:
        log(f"  - {p.name} ({human_size(p.stat().st_size)})")
    if len(parts) == 1:
        log("Внимание: нашлась только одна часть. Если частей должно быть "
            "больше, докачай остальные: проверка архива ниже это поймает.")

    if target.exists() and target.stat().st_size > 0:
        log(f"Готовый архив уже существует и не пустой: {target}")
        log("Не перезаписываю его, чтобы не угробить. Проверю, что он целый.")
        verify_zip(target, log)
        return target, False
    if target.exists():
        log(f"На месте архива лежит пустой файл-заглушка {target.name} "
            "(0 байт), его заменю готовым архивом.")

    free = shutil.disk_usage(target.parent).free
    reserve = min(2 * 1024 ** 3, max(64 * 1024 ** 2, total // 20))
    if free < total + reserve:
        raise RuntimeError(
            f"Мало места на диске: свободно {human_size(free)}, а на склейку "
            f"надо {human_size(total)} плюс запас. Освободи место и попробуй "
            "снова. Ничего не трогал.")

    tmp = target.with_name(target.name + f".tmp-{os.getpid()}")
    if tmp.exists():
        raise RuntimeError(f"Временный файл уже существует: {tmp}. "
                           "Удали его вручную, если это остаток старой склейки.")
    try:
        log("Склеиваю во временный файл (готовый архив пока не трогаю)...")
        with open(tmp, "xb") as out:
            for i, part in enumerate(parts, 1):
                log(f"  добавляю часть {i} из {len(parts)}: {part.name}")
                with open(part, "rb") as inp:
                    shutil.copyfileobj(inp, out, 8 * 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        got = tmp.stat().st_size
        if got != total:
            raise RuntimeError(f"Размер не сошёлся: получилось {got} байт, "
                               f"ожидалось {total}. Временный файл удаляю, "
                               "части целы.")
        log("Размер сошёлся байт в байт.")
        verify_zip(tmp, log, target.name)
        if target.exists() and target.stat().st_size > 0:
            raise RuntimeError("Готовый архив появился, пока шла склейка. "
                               "Не трогаю его, временный файл удаляю.")
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise

    if os.name == "posix":
        try:
            target.chmod(0o444)
            log("Архиву поставил read-only: случайная повторная склейка "
                "через > его теперь не обнулит.")
        except OSError:
            pass
    log(f"Готово, архив собран: {target} ({human_size(total)}).")
    log("Части .001, .002, ... теперь можно удалять, но лучше сначала "
        "залей игру на устройство.")
    return target, True


def extract_archive(archive, log=print):
    """Распаковывает zip рядом с архивом, в папку <имя>-extracted.

    Существующую непустую папку не перезаписывает: если рядом лежит
    метка готовой распаковки, использует её, иначе останавливается.
    """
    archive = Path(archive)
    if archive.suffix.lower() != ".zip":
        raise RuntimeError(f"Распаковывать умею только .zip, а тут {archive.name}. "
                           "Склейка готова, распакуй вручную.")
    dest = archive.parent / (archive.stem + "-extracted")
    marker = archive.parent / (dest.name + ".extract-complete")
    if dest.is_dir() and marker.exists():
        log(f"Папка с распакованной игрой уже есть, использую её: {dest}")
        return dest
    if dest.exists() and any(dest.iterdir()):
        raise RuntimeError(
            f"Папка {dest} уже существует и не пустая, но метки готовой "
            "распаковки рядом нет. Не перезаписываю: переименуй или удали "
            "её вручную, если это остаток старой распаковки, и попробуй снова.")

    with zipfile.ZipFile(archive) as zf:
        infos = zf.infolist()
        need = sum(i.file_size for i in infos)
        free = shutil.disk_usage(archive.parent).free
        reserve = min(2 * 1024 ** 3, max(64 * 1024 ** 2, need // 20))
        if free < need + reserve:
            raise RuntimeError(
                f"Мало места для распаковки: свободно {human_size(free)}, "
                f"а распаковано будет {human_size(need)} плюс запас. "
                "Освободи место и попробуй снова.")
        tmp = dest.with_name(dest.name + f".tmp-{os.getpid()}")
        if tmp.exists():
            raise RuntimeError(f"Временная папка уже существует: {tmp}. "
                               "Удали её вручную, если это остаток старой распаковки.")
        log(f"Распаковываю {archive.name} ({len(infos)} файлов, "
            f"{human_size(need)}) во временную папку...")
        try:
            tmp.mkdir(parents=True)
            tmp_resolved = tmp.resolve()
            for info in infos:
                out_path = (tmp / info.filename).resolve()
                if os.path.commonpath([str(tmp_resolved), str(out_path)]) != str(tmp_resolved):
                    raise RuntimeError(f"Подозрительный путь в архиве: {info.filename}")
                if info.is_dir():
                    out_path.mkdir(parents=True, exist_ok=True)
                    continue
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src_f, open(out_path, "wb") as dst_f:
                    shutil.copyfileobj(src_f, dst_f, 8 * 1024 * 1024)
            if dest.exists():
                dest.rmdir()  # пустая, проверяли выше
            os.replace(tmp, dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise
    marker.write_text(f"Распаковано из {archive.name}\n", encoding="utf-8")
    log(f"Распаковано в: {dest}")
    return dest


def find_game_folder(root):
    """Папка game внутри распакованного архива, или None.

    Ищет неглубоко: сама папка, её дети и внуки. Для Alyx Jailbreak
    нужна именно папка game, её содержимое заливается на устройство.
    """
    root = Path(root)
    if root.name.lower() == "game" and root.is_dir():
        return root
    candidates = []
    for depth in (1, 2, 3):
        for p in root.glob("/".join(["*"] * depth)):
            if p.is_dir() and p.name.lower() == "game":
                candidates.append(p)
        if candidates:
            return sorted(candidates)[0]
    return None


def dir_size(path):
    total = 0
    for p in Path(path).rglob("*"):
        if p.is_file() and not p.is_symlink():
            try:
                total += p.stat().st_size
            except OSError:
                pass
    return total


def parse_df_free(df_text):
    """Свободные байты из вывода `adb shell df -k /sdcard`, или None."""
    for line in reversed((df_text or "").splitlines()):
        cols = line.split()
        if len(cols) < 4 or cols[0] == "Filesystem":
            continue
        avail = cols[3]
        m = re.fullmatch(r"([\d.]+)([KMGT])?", avail)
        if not m:
            continue
        value = float(m.group(1))
        mult = {None: 1024, "K": 1024, "M": 1024 ** 2,
                "G": 1024 ** 3, "T": 1024 ** 4}[m.group(2)]
        return int(value * mult)
    return None


def default_target_for(folder):
    """Куда заливать папку по умолчанию."""
    name = Path(folder).name
    if name.lower() == "game":
        return DEFAULT_GAME_TARGET
    return f"/sdcard/{name}/"


# ---------- GUI ----------

class InstallerWindow(Gtk.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title=f"APK + OBB установщик v{VERSION}")
        self.set_default_size(660, 640)

        self.apk_path = ""
        self.obb_path = ""
        self.parts_path = ""
        self.game_dir_path = ""
        self.devices = []  # [(serial, model)]

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(14)
        root.set_margin_bottom(14)
        root.set_margin_start(14)
        root.set_margin_end(14)
        self.set_child(root)

        # --- устройство ---
        root.append(self._label("Устройство"))
        dev_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.device_dropdown = Gtk.DropDown()
        self.device_dropdown.set_hexpand(True)
        dev_row.append(self.device_dropdown)
        refresh_btn = Gtk.Button(label="Обновить")
        refresh_btn.connect("clicked", lambda *_: self.refresh_devices())
        dev_row.append(refresh_btn)
        root.append(dev_row)

        notebook = Gtk.Notebook()
        apk_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        apk_box.set_margin_top(10)
        apk_box.set_margin_bottom(10)
        apk_box.set_margin_start(10)
        apk_box.set_margin_end(10)
        notebook.append_page(apk_box, Gtk.Label(label="APK + OBB"))
        archive_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        archive_box.set_margin_top(10)
        archive_box.set_margin_bottom(10)
        archive_box.set_margin_start(10)
        archive_box.set_margin_end(10)
        notebook.append_page(archive_box, Gtk.Label(label="Части архива / папка игры"))
        root.append(notebook)

        # --- APK ---
        apk_box.append(self._label("APK файл"))
        apk_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.apk_label = Gtk.Label(label="не выбран", xalign=0)
        self.apk_label.set_hexpand(True)
        self.apk_label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        apk_row.append(self.apk_label)
        apk_btn = Gtk.Button(label="Выбрать APK…")
        apk_btn.connect("clicked", self.on_pick_apk)
        apk_row.append(apk_btn)
        apk_box.append(apk_row)

        # --- OBB ---
        apk_box.append(self._label("OBB (необязательно): файл .obb, архив .zip или папка"))
        obb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.obb_label = Gtk.Label(label="не выбран", xalign=0)
        self.obb_label.set_hexpand(True)
        self.obb_label.set_ellipsize(3)
        obb_row.append(self.obb_label)
        obb_file_btn = Gtk.Button(label="Файл…")
        obb_file_btn.connect("clicked", self.on_pick_obb_file)
        obb_row.append(obb_file_btn)
        obb_dir_btn = Gtk.Button(label="Папка…")
        obb_dir_btn.connect("clicked", self.on_pick_obb_dir)
        obb_row.append(obb_dir_btn)
        obb_clear_btn = Gtk.Button(label="Сбросить")
        obb_clear_btn.connect("clicked", self.on_clear_obb)
        obb_row.append(obb_clear_btn)
        apk_box.append(obb_row)

        # --- пакет ---
        apk_box.append(self._label("Пакет игры (определяется сам, можно поправить)"))
        self.package_entry = Gtk.Entry()
        self.package_entry.set_placeholder_text("com.example.game")
        apk_box.append(self.package_entry)

        # --- опции ---
        opt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self.grant_check = Gtk.CheckButton(label="Выдать доступ к файлам")
        self.launch_check = Gtk.CheckButton(label="Запустить после установки")
        opt_row.append(self.grant_check)
        opt_row.append(self.launch_check)
        apk_box.append(opt_row)

        # --- кнопка установки ---
        self.install_btn = Gtk.Button(label="Установить")
        self.install_btn.add_css_class("suggested-action")
        self.install_btn.connect("clicked", self.on_install)
        apk_box.append(self.install_btn)

        # --- вкладка частей архива ---
        archive_box.append(self._label(
            "Части архива (.001, .002, ...): первая часть или папка с частями"))
        parts_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.parts_label = Gtk.Label(label="не выбраны", xalign=0)
        self.parts_label.set_hexpand(True)
        self.parts_label.set_ellipsize(3)
        parts_row.append(self.parts_label)
        parts_file_btn = Gtk.Button(label="Первая часть…")
        parts_file_btn.connect("clicked", self.on_pick_parts_file)
        parts_row.append(parts_file_btn)
        parts_dir_btn = Gtk.Button(label="Папка…")
        parts_dir_btn.connect("clicked", self.on_pick_parts_dir)
        parts_row.append(parts_dir_btn)
        parts_clear_btn = Gtk.Button(label="Сбросить")
        parts_clear_btn.connect("clicked", self.on_clear_parts)
        parts_row.append(parts_clear_btn)
        archive_box.append(parts_row)

        archive_box.append(self._label(
            "Или готовая папка игры (например game), если архив уже распакован"))
        game_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.game_dir_label = Gtk.Label(label="не выбрана", xalign=0)
        self.game_dir_label.set_hexpand(True)
        self.game_dir_label.set_ellipsize(3)
        game_row.append(self.game_dir_label)
        game_dir_btn = Gtk.Button(label="Папка…")
        game_dir_btn.connect("clicked", self.on_pick_game_dir)
        game_row.append(game_dir_btn)
        game_clear_btn = Gtk.Button(label="Сбросить")
        game_clear_btn.connect("clicked", self.on_clear_game_dir)
        game_row.append(game_clear_btn)
        archive_box.append(game_row)

        archive_box.append(self._label("Куда заливать на устройстве"))
        self.target_entry = Gtk.Entry()
        self.target_entry.set_text(DEFAULT_GAME_TARGET)
        archive_box.append(self.target_entry)

        merge_opt_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self.extract_check = Gtk.CheckButton(label="Распаковать после склейки")
        self.extract_check.set_active(True)
        self.push_check = Gtk.CheckButton(label="Залить папку игры на устройство")
        self.push_check.set_active(True)
        merge_opt_row.append(self.extract_check)
        merge_opt_row.append(self.push_check)
        archive_box.append(merge_opt_row)

        self.merge_btn = Gtk.Button(label="Склеить и залить")
        self.merge_btn.add_css_class("suggested-action")
        self.merge_btn.connect("clicked", self.on_merge)
        archive_box.append(self.merge_btn)

        hint = Gtk.Label(
            label="Готовый архив программа не перезаписывает: склейка идёт во "
                  "временный файл, размер и CRC проверяются. Перед заливкой "
                  "проверяются заряд и свободное место на устройстве.",
            xalign=0, wrap=True)
        archive_box.append(hint)

        # --- лог ---
        root.append(self._label("Лог"))
        self.log_view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_child(self.log_view)
        scrolled.set_vexpand(True)
        root.append(scrolled)

        self.refresh_devices()
        if not shutil.which("adb"):
            self.log("adb не найден. На NixOS поставь android-tools или запусти через nix-shell -p android-tools.")

    @staticmethod
    def _label(text):
        lbl = Gtk.Label(label=text, xalign=0)
        lbl.add_css_class("heading")
        return lbl

    # --- лог из любого потока ---
    def log(self, text):
        def append():
            buf = self.log_view.get_buffer()
            buf.insert(buf.get_end_iter(), text.rstrip() + "\n")
            mark = buf.create_mark(None, buf.get_end_iter(), False)
            self.log_view.scroll_mark_onscreen(mark)
            return False
        GLib.idle_add(append)

    # --- устройства ---
    def refresh_devices(self):
        self.devices = list_devices()
        if self.devices:
            labels = [f"{model}  ({serial})" if model != serial else serial
                      for serial, model in self.devices]
        else:
            labels = ["устройства не найдены - проверь кабель и отладку по USB"]
        self.device_dropdown.set_model(Gtk.StringList.new(labels))
        self.device_dropdown.set_selected(0)

    def selected_serial(self):
        idx = self.device_dropdown.get_selected()
        if 0 <= idx < len(self.devices):
            return self.devices[idx][0]
        return ""

    # --- выбор файлов ---
    def _open_dialog(self, title, filters, callback, folder=False):
        # KDE-диалог через kdialog, если он установлен: привычнее тем,
        # кто живёт в KDE/Dolphin. Ark для этого не подходит, он
        # архиватор, а не выбор файлов.
        if shutil.which("kdialog"):
            def run_kdialog():
                if folder:
                    cmd = ["kdialog", "--title", title,
                           "--getexistingdirectory", os.path.expanduser("~")]
                else:
                    pattern = ""
                    if filters:
                        name, patterns = filters[0]
                        pattern = f"{' '.join(patterns)}|{name}"
                    cmd = ["kdialog", "--title", title,
                           "--getopenfilename", os.path.expanduser("~"), pattern]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                path = proc.stdout.strip()
                if proc.returncode == 0 and path:
                    GLib.idle_add(callback, path)
            threading.Thread(target=run_kdialog, daemon=True).start()
            return

        dialog = Gtk.FileDialog(title=title, modal=True)
        # явная подпись кнопки подтверждения: без неё в диалоге папки
        # кнопка может называться просто "Open" или теряться
        dialog.set_accept_label("Выбрать папку" if folder else "Выбрать")
        if filters:
            store = Gio.ListStore.new(Gtk.FileFilter)
            for name, patterns in filters:
                f = Gtk.FileFilter(name=name)
                for pat in patterns:
                    f.add_pattern(pat)
                store.append(f)
            dialog.set_filters(store)

        def done(dlg, result):
            try:
                if folder:
                    gfile = dlg.select_folder_finish(result)
                else:
                    gfile = dlg.open_finish(result)
            except GLib.Error:
                return  # пользователь отменил
            path = gfile.get_path() if gfile else None
            if path:
                callback(path)

        if folder:
            dialog.select_folder(self, None, done)
        else:
            dialog.open(self, None, done)

    def on_pick_apk(self, *_):
        def picked(path):
            self.apk_path = path
            self.apk_label.set_text(path)
            self._auto_package()
        self._open_dialog("Выбери APK", [("APK файлы", ["*.apk"]), ("Все файлы", ["*"])], picked)

    def on_pick_obb_file(self, *_):
        def picked(path):
            self.obb_path = path
            self.obb_label.set_text(path)
            self._auto_package()
        self._open_dialog(
            "Выбери OBB файл или zip архив",
            [("OBB и zip", ["*.obb", "*.zip"]), ("Все файлы", ["*"])],
            picked,
        )

    def on_pick_obb_dir(self, *_):
        def picked(path):
            self.obb_path = path
            self.obb_label.set_text(path + "  (папка)")
            self._auto_package()
        self._open_dialog("Выбери папку с OBB", None, picked, folder=True)

    def on_clear_obb(self, *_):
        self.obb_path = ""
        self.obb_label.set_text("не выбран")

    def _auto_package(self):
        # не затираем пакет, который пользователь уже ввёл руками
        if self.package_entry.get_text().strip():
            return
        obb_files = []
        tmp = None
        try:
            if self.obb_path:
                obb_files, tmp = collect_obb_files(self.obb_path)
            pkg = detect_package(self.apk_path, obb_files)
            if not pkg:
                # имя папки OBB или файла APK часто и есть пакет:
                # mr.com.rustltd.h3vr2 (папка) или mr.com.rustltd.h3vr2.apk
                candidates = []
                if self.obb_path:
                    candidates.append(Path(self.obb_path).name)
                if self.apk_path:
                    candidates.append(Path(self.apk_path).stem)
                for cand in candidates:
                    if re.fullmatch(r"[A-Za-z][\w]*(\.[A-Za-z][\w]*){2,}", cand):
                        pkg = cand
                        break
            if pkg:
                self.package_entry.set_text(pkg)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Не смог определить пакет сам: {exc}")
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    # --- вкладка частей архива: выбор ---
    def on_pick_parts_file(self, *_):
        def picked(path):
            self.parts_path = path
            self.parts_label.set_text(path)
        self._open_dialog("Выбери первую часть (.001)",
                          [("Части архива", ["*.001"]), ("Все файлы", ["*"])],
                          picked)

    def on_pick_parts_dir(self, *_):
        def picked(path):
            self.parts_path = path
            self.parts_label.set_text(path + "  (папка)")
        self._open_dialog("Выбери папку с частями архива", None, picked, folder=True)

    def on_clear_parts(self, *_):
        self.parts_path = ""
        self.parts_label.set_text("не выбраны")

    def on_pick_game_dir(self, *_):
        def picked(path):
            self.game_dir_path = path
            self.game_dir_label.set_text(path + "  (папка)")
            # папка game -> путь Alyx Jailbreak, другая папка -> /sdcard/<имя>/
            if self.target_entry.get_text().strip() in ("", DEFAULT_GAME_TARGET):
                self.target_entry.set_text(default_target_for(path))
        self._open_dialog("Выбери папку игры (например game)", None, picked, folder=True)

    def on_clear_game_dir(self, *_):
        self.game_dir_path = ""
        self.game_dir_label.set_text("не выбрана")

    def _set_busy(self, busy):
        def apply():
            self.install_btn.set_sensitive(not busy)
            self.merge_btn.set_sensitive(not busy)
            return False
        GLib.idle_add(apply)

    def on_merge(self, *_):
        if not self.parts_path and not self.game_dir_path:
            self.log("Сначала выбери первую часть архива (.001), папку с частями "
                     "или готовую папку игры.")
            return
        push = self.push_check.get_active()
        serial = self.selected_serial()
        if push and not serial:
            self.log("Заливка на устройство включена, но устройство не выбрано. "
                     "Подключи его и нажми «Обновить», или сними галочку заливки.")
            return
        target = self.target_entry.get_text().strip()
        if push and not target.startswith("/"):
            self.log("Путь на устройстве должен начинаться с /, например "
                     + DEFAULT_GAME_TARGET)
            return
        self._set_busy(True)
        thread = threading.Thread(
            target=self._merge_worker,
            args=(serial, self.parts_path, self.game_dir_path, target,
                  self.extract_check.get_active(), push),
            daemon=True,
        )
        thread.start()

    def _run_streaming(self, cmd):
        """Команда с живым выводом в лог (для долгого adb push)."""
        self.log("$ " + " ".join(cmd))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        buf = ""
        last_percent = -10
        while True:
            chunk = proc.stdout.read(1)
            if not chunk:
                break
            if chunk in "\r\n":
                line, buf = buf.strip(), ""
                if not line:
                    continue
                m = re.search(r"(\d+)%", line)
                if m and "files pushed" not in line:
                    percent = int(m.group(1))
                    if percent - last_percent >= 5 or percent >= 100:
                        last_percent = percent
                        self.log(f"  залито {percent}%")
                else:
                    self.log("  " + line)
            else:
                buf += chunk
        if buf.strip():
            self.log("  " + buf.strip())
        proc.wait()
        if proc.returncode != 0:
            raise RuntimeError(f"команда упала с кодом {proc.returncode}: "
                               + " ".join(cmd))
        return proc

    def _check_battery_and_space(self, adb, total_bytes):
        """Заряд и свободное место на устройстве перед большой заливкой."""
        try:
            battery_out = subprocess.run(
                adb + ["shell", "dumpsys", "battery"],
                capture_output=True, text=True, timeout=15,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            battery_out = ""
        level = parse_battery_level(battery_out)
        if level is None:
            self.log("Заряд устройства проверить не удалось, продолжаю без проверки.")
        else:
            self.log(f"Заряд устройства: {level}%, к заливке: "
                     f"{human_size(total_bytes)}.")
            reason = battery_block_reason(level, total_bytes)
            if reason:
                raise RuntimeError("Заливка не начата: " + reason + ".")
            if level < 40 and total_bytes >= 1024 ** 3:
                self.log("Предупреждение: заряд невысокий для большой заливки, "
                         "не отключай кабель до конца.")
        try:
            df_out = subprocess.run(
                adb + ["shell", "df", "-k", "/sdcard"],
                capture_output=True, text=True, timeout=15,
            ).stdout
        except (OSError, subprocess.TimeoutExpired):
            df_out = ""
        free = parse_df_free(df_out)
        if free is None:
            self.log("Свободное место на устройстве проверить не удалось, "
                     "продолжаю без проверки.")
        else:
            self.log(f"Свободно на устройстве: {human_size(free)}, "
                     f"надо: {human_size(total_bytes)}.")
            if free < total_bytes + 256 * 1024 ** 2:
                raise RuntimeError(
                    f"На устройстве мало места: свободно {human_size(free)}, "
                    f"а залить надо {human_size(total_bytes)} плюс запас. "
                    "Освободи место и попробуй снова.")

    def _merge_worker(self, serial, parts_src, game_dir, target, extract, push):
        try:
            folder = None
            if parts_src:
                archive, _created = merge_split_archive(parts_src, self.log)
                if extract or (push and not game_dir):
                    if push and not extract:
                        self.log("Для заливки нужна распакованная папка, "
                                 "распаковываю несмотря на снятую галочку.")
                    folder = extract_archive(archive, self.log)
            if game_dir:
                folder = Path(game_dir)

            if push:
                if folder is None:
                    raise RuntimeError("Нечего заливать: выбери части архива "
                                       "или готовую папку игры.")
                game = find_game_folder(folder)
                if game is not None:
                    folder = game
                    self.log(f"Папка игры: {folder}")
                else:
                    self.log(f"Папку game внутри {folder} не нашёл, заливаю "
                             "содержимое выбранной папки как есть.")
                if not target.endswith("/"):
                    target += "/"
                total = dir_size(folder)
                adb = ["adb", "-s", serial]
                self.log(f"Устройство: {serial}")
                self._check_battery_and_space(adb, total)
                self.log(f"Заливаю содержимое {folder} в {target} ...")
                self.log("Это долго, не отключай кабель и не давай шлему уснуть.")
                self._run(adb + ["shell", f"mkdir -p {shlex.quote(target)}"],
                          check=False)
                self._run_streaming(
                    adb + ["push", "--sync", str(folder).rstrip("/") + "/.", target])
                self.log("Проверка папки на устройстве:")
                self._run(adb + ["shell", f"ls {shlex.quote(target)} | head -20"],
                          check=False)
            self.log("Всё готово.")
        except Exception as exc:  # noqa: BLE001
            self.log(f"ОШИБКА: {exc}")
        finally:
            self._set_busy(False)

    # --- установка ---
    def on_install(self, *_):
        serial = self.selected_serial()
        if not serial:
            self.log("Сначала подключи устройство и нажми «Обновить».")
            return
        if not self.apk_path:
            self.log("Сначала выбери APK файл.")
            return
        package = self.package_entry.get_text().strip()
        if self.obb_path and not package:
            self.log("OBB выбран, но пакет игры не определён. Введи пакет вручную, например com.example.game")
            return
        self._set_busy(True)
        thread = threading.Thread(
            target=self._install_worker,
            args=(serial, self.apk_path, self.obb_path, package,
                  self.grant_check.get_active(), self.launch_check.get_active()),
            daemon=True,
        )
        thread.start()

    def _run(self, cmd, check=True):
        self.log("$ " + " ".join(cmd))
        proc = subprocess.run(cmd, capture_output=True, text=True)
        out = (proc.stdout or "") + (proc.stderr or "")
        for line in out.strip().splitlines():
            if line.strip():
                self.log("  " + line.strip())
        if check and proc.returncode != 0:
            raise RuntimeError(f"команда упала с кодом {proc.returncode}: {' '.join(cmd)}")
        return proc

    def _install_worker(self, serial, apk, obb_src, package, grant, launch):
        tmp = None
        try:
            adb = ["adb", "-s", serial]
            self.log(f"Устройство: {serial}")
            self.log(f"APK: {apk}")

            obb_files = []
            extracted_dir = ""
            if obb_src:
                obb_files, tmp = collect_obb_files(obb_src)
                if not obb_files and Path(obb_src).is_dir() and any(Path(obb_src).iterdir()):
                    # папка с уже распакованным содержимым OBB, без .obb файлов
                    extracted_dir = obb_src
                    self.log("OBB файлов нет, но папка не пустая: копирую её содержимое как распакованный OBB.")
                elif not obb_files:
                    raise RuntimeError(f"В {obb_src} не нашлось ни одного .obb файла.")
                self.log(f"OBB файлов: {len(obb_files)}")
                for f in obb_files:
                    self.log(f"  - {Path(f).name} ({Path(f).stat().st_size // (1024 * 1024)} МБ)")
                    m = OBB_NAME_RE.match(Path(f).name)
                    if m and package and m.group(3) != package:
                        self.log(f"ВНИМАНИЕ: {Path(f).name} принадлежит пакету {m.group(3)}, "
                                 f"а игра - {package}. Игра такой OBB, скорее всего, не увидит.")

            total_bytes = payload_size(apk, obb_files, extracted_dir)
            try:
                battery_out = subprocess.run(
                    adb + ["shell", "dumpsys", "battery"],
                    capture_output=True, text=True, timeout=15,
                ).stdout
            except (OSError, subprocess.TimeoutExpired):
                battery_out = ""
            level = parse_battery_level(battery_out)
            if level is None:
                self.log("Заряд устройства проверить не удалось, продолжаю без проверки.")
            else:
                self.log(f"Заряд устройства: {level}%, к установке и копированию: "
                         f"{total_bytes / (1024 ** 3):.2f} ГБ.")
                reason = battery_block_reason(level, total_bytes)
                if reason:
                    raise RuntimeError("Установка не начата: " + reason + ".")
                if level < 40 and total_bytes >= 1024 ** 3:
                    self.log("Предупреждение: заряд невысокий для большого копирования, "
                             "не отключай кабель до конца.")

            self.log("Устанавливаю APK...")
            self._run(adb + ["install", "-r", "-g", apk])

            if extracted_dir:
                dest = f"/sdcard/Android/obb/{package}"
                self.log(f"Копирую содержимое папки в {dest} ...")
                self._run(adb + ["shell", "mkdir", "-p", dest], check=False)
                proc = self._run(adb + ["push", extracted_dir.rstrip("/") + "/.", dest + "/"],
                                 check=False)
                if proc.returncode != 0:
                    self.log("Прямой push не прошёл, копирую папку через Download...")
                    self._run(adb + ["push", extracted_dir, "/sdcard/Download/obb-extracted"])
                    self._run(adb + ["shell",
                                     f"mkdir -p {dest} && cp -r /sdcard/Download/obb-extracted/. "
                                     f"{dest}/ && rm -rf /sdcard/Download/obb-extracted"])
                self.log("Проверка содержимого папки OBB:")
                self._run(adb + ["shell", "ls", "-lh", dest], check=False)

            if obb_files:
                dest = f"/sdcard/Android/obb/{package}"
                self.log(f"Копирую OBB в {dest} ...")
                self._run(adb + ["shell", "mkdir", "-p", dest], check=False)
                for f in obb_files:
                    base = Path(f).name
                    proc = self._run(adb + ["push", str(f), f"{dest}/{base}"], check=False)
                    if proc.returncode != 0:
                        self.log("Прямой push не прошёл (scoped storage), копирую через Download...")
                        self._run(adb + ["push", str(f), f"/sdcard/Download/{base}"])
                        self._run(adb + ["shell",
                                         f"mkdir -p {dest} && cp /sdcard/Download/{base} "
                                         f"{dest}/{base} && rm /sdcard/Download/{base}"])
                self.log("Проверка содержимого папки OBB:")
                self._run(adb + ["shell", "ls", "-lh", dest], check=False)

            if grant and package:
                self.log("Выдаю доступ к файлам...")
                self._run(adb + ["shell", "pm", "grant", package,
                                 "android.permission.READ_EXTERNAL_STORAGE"], check=False)
                self._run(adb + ["shell", "pm", "grant", package,
                                 "android.permission.WRITE_EXTERNAL_STORAGE"], check=False)
                self._run(adb + ["shell", "appops", "set", "--uid", package,
                                 "MANAGE_EXTERNAL_STORAGE", "allow"], check=False)

            if launch and package:
                self.log(f"Запускаю {package} ...")
                self._run(adb + ["shell", "monkey", "-p", package,
                                 "-c", "android.intent.category.LAUNCHER", "1"], check=False)

            self.log("Всё готово.")
        except Exception as exc:  # noqa: BLE001
            self.log(f"ОШИБКА: {exc}")
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
            self._set_busy(False)


class InstallerApp(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_activate(self):
        win = InstallerWindow(self)
        win.present()


def main():
    app = InstallerApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
