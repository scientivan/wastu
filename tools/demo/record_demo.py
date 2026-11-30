"""Drive the real Wastu WPF app through the demo story and record the screen.

Output (in DEMO_OUT):
  demo.mp4        continuous screen recording (1920x1080, 30 fps, real cursor)
  markers.json    scene start/end times in seconds from the start of demo.mp4
  facts.json      values read from the app UI, used to write the narration
  shots/*.png     one screenshot per step, plus UIA tree dumps when a step fails
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import time
import traceback
from datetime import date, timedelta
from pathlib import Path

from PIL import ImageGrab
from pywinauto import Application, Desktop, mouse, keyboard

OUT = Path(os.environ["DEMO_OUT"])
SHOTS = OUT / "shots"
SHOTS.mkdir(parents=True, exist_ok=True)
EXE = os.environ["WASTU_EXE"]

T0 = 0.0
markers: list[dict] = []
facts: dict = {}
log_lines: list[str] = []
step_no = 0
win = None  # main window wrapper
cursor = [960, 540]


def log(msg: str) -> None:
    line = f"{time.time() - T0:7.2f}s {msg}"
    print(line, flush=True)
    log_lines.append(line)


def now() -> float:
    return round(time.time() - T0, 2)


def shot(name: str) -> None:
    global step_no
    step_no += 1
    ImageGrab.grab().save(SHOTS / f"{step_no:03d}-{name}.png")


def dump(name: str) -> None:
    lines = []
    try:
        for el in win.descendants():
            info = el.element_info
            r = info.rectangle
            lines.append(f"{info.control_type}\t{info.automation_id}\t{info.name!r}\t{r.left},{r.top},{r.right},{r.bottom}")
    except Exception as exc:  # noqa: BLE001
        lines.append(f"dump failed: {exc}")
    (SHOTS / f"{step_no:03d}-{name}.tree.txt").write_text("\n".join(lines), encoding="utf-8")


# ---------- human-paced input ----------

def glide(x: int, y: int, duration: float = 0.55) -> None:
    """Move the real cursor along an eased path so viewers can follow it."""
    sx, sy = cursor
    steps = max(8, int(duration * 60))
    for i in range(1, steps + 1):
        t = i / steps
        e = 0.5 - 0.5 * math.cos(math.pi * t)
        mouse.move(coords=(int(sx + (x - sx) * e), int(sy + (y - sy) * e)))
        time.sleep(duration / steps)
    cursor[0], cursor[1] = x, y


def center(el) -> tuple[int, int]:
    r = el.rectangle()
    return (r.left + r.right) // 2, (r.top + r.bottom) // 2


SCREEN_TOP, SCREEN_BOTTOM = 40, 1030
SCROLL_X = 1640  # right margin of the content column: scrolls the page, never the map


def ensure_visible(el) -> None:
    """Scroll the page with the real mouse wheel until the element is fully on screen."""
    for _ in range(25):
        r = el.rectangle()
        if r.top >= SCREEN_TOP + 60 and r.bottom <= SCREEN_BOTTOM - 20:
            return
        direction = -1 if r.bottom > SCREEN_BOTTOM - 20 else 1
        glide(SCROLL_X, 560, 0.25)
        mouse.scroll(coords=(SCROLL_X, 560), wheel_dist=direction)
        time.sleep(0.12)
    time.sleep(0.3)


def click(el, pause: float = 0.5, dx: int = 0, dy: int = 0) -> None:
    ensure_visible(el)
    x, y = center(el)
    glide(x + dx, y + dy)
    time.sleep(0.12)
    mouse.click(coords=(x + dx, y + dy))
    time.sleep(pause)


def click_xy(x: int, y: int, pause: float = 0.5) -> None:
    glide(x, y)
    time.sleep(0.12)
    mouse.click(coords=(x, y))
    time.sleep(pause)


def type_text(text: str, per_char: float = 0.07) -> None:
    for ch in text:
        keyboard.send_keys(ch if ch != " " else "{SPACE}", pause=0, with_spaces=True)
        time.sleep(per_char)


def clear_and_type(el, text: str) -> None:
    click(el, pause=0.2)
    keyboard.send_keys("^a{BACKSPACE}", pause=0.05)
    type_text(text)
    time.sleep(0.3)


def wheel(x: int, y: int, clicks: int) -> None:
    glide(x, y, 0.3)
    step = 1 if clicks > 0 else -1
    for _ in range(abs(clicks)):
        mouse.scroll(coords=(x, y), wheel_dist=step)
        time.sleep(0.09)
    time.sleep(0.4)


# ---------- element lookup ----------

def find(timeout: float = 15, **kw):
    spec = win.child_window(**kw)
    spec.wait("exists", timeout=timeout)  # may be below the fold; click() scrolls it into view
    return spec.wrapper_object()


def find_all(**kw):
    return [e for e in win.descendants(**kw) if e.rectangle().width() > 0]


def by_id(aid: str, timeout: float = 15):
    return find(auto_id=aid, timeout=timeout, found_index=0)


def by_name(name: str, ctype: str | None = None, timeout: float = 15):
    kw = {"title": name, "found_index": 0}
    if ctype:
        kw["control_type"] = ctype
    return find(timeout=timeout, **kw)


def wait_for(predicate, timeout: float, poll: float = 0.5) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            if predicate():
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(poll)
    return False


def texts() -> list[str]:
    out = []
    for el in win.descendants(control_type="Text"):
        try:
            out.append(el.window_text())
        except Exception:  # noqa: BLE001
            pass
    return out


def nav(label: str) -> None:
    click(by_name(label, "RadioButton"), pause=1.4)


def choose(combo, wanted: str) -> str:
    """Open a ComboBox like a user and pick the first item containing `wanted`."""
    click(combo, pause=0.8)
    items = Desktop(backend="uia").window(process=APP.process).descendants(control_type="ListItem")
    names = [i.window_text() for i in items]
    log(f"combo items: {names[:40]}")
    for item in items:
        label = item.window_text()
        if wanted.lower() in label.lower():
            try:
                item.scroll_into_view()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.3)
            click(item, pause=0.8)
            return label
    keyboard.send_keys("{ESC}")
    raise RuntimeError(f"combo item not found: {wanted}")


def scene(name: str):
    class _Scene:
        def __enter__(self):
            self.start = now()
            log(f"== scene {name}")
            return self

        def __exit__(self, exc_type, exc, tb):
            entry = {"scene": name, "start": self.start, "end": now(), "ok": exc is None}
            if exc is not None:
                entry["error"] = "".join(traceback.format_exception(exc_type, exc, tb))[-2000:]
                log(f"!! scene {name} failed: {exc}")
                shot(f"{name}-fail")
                dump(f"{name}-fail")
            markers.append(entry)
            return True  # keep recording the next scenes

    return _Scene()


# ---------- the story ----------

def s4_project() -> None:
    with scene("S4_project"):
        shot("welcome")
        time.sleep(1.5)
        click(by_name("Buat proyek baru", "Button"), pause=1.2)
        clear_and_type(by_id("NameBox"), "Rumah Bu Wulan")
        shot("name")
        click(by_id("NextButton"), pause=1.4)
        facts["city"] = choose(by_id("CityBox"), "Semarang")
        time.sleep(3.5)  # map tiles and coastline distance
        facts["create_location_texts"] = texts()
        shot("location")
        click(by_id("NextButton"), pause=1.4)
        wall_check, roof_check = by_id("WallCheck"), by_id("RoofCheck")
        for check, box, value in ((wall_check, "WallBox", "120"), (roof_check, "RoofBox", "80")):
            if check.get_toggle_state() != 1:
                click(check, pause=0.6)
            clear_and_type(by_id(box), value)
        shot("area")
        click(by_id("NextButton"), pause=1.0)
        # Creating a project fetches ten years of climate data from Open-Meteo.
        ok = wait_for(lambda: by_name("Beranda", "RadioButton", timeout=1) is not None, 90)
        log(f"workspace ready: {ok}")
        wait_for(lambda: not any("Mengambil" in t for t in texts()), 75, 1)
        time.sleep(2)
        facts["home_texts"] = texts()
        shot("home")


def s5_climate() -> None:
    with scene("S5_climate"):
        nav("Profil Proyek")
        time.sleep(1)
        shot("project-top")
        wheel(1100, 650, -6)
        time.sleep(1.5)
        facts["project_texts"] = texts()
        shot("project-climate")


def s6_materials() -> None:
    with scene("S6_materials"):
        nav("Eksplor material")
        tab = by_id("WallTab")
        if tab.get_toggle_state() != 1:
            click(tab, pause=1)
        time.sleep(1)
        shot("materials")
        wheel(1100, 650, -5)
        time.sleep(1)
        wheel(1100, 650, 5)
        clear_and_type(by_id("SearchBox"), "bata merah")
        time.sleep(1.5)
        facts["materials_texts"] = texts()
        shot("materials-search")
        details = find_all(title="Detail bahan", control_type="Button")
        target = None
        for d in details:
            # Pick the card for "Bata merah tanpa plester" when it is visible.
            target = d
            break
        if target is not None:
            click(target, pause=1.6)
            facts["detail_texts"] = texts()
            shot("detail")
            wheel(1000, 600, -4)
            time.sleep(1.2)
            shot("detail-reasons")
            click(by_name("Tutup", "Button"), pause=1.0)
        clear_and_type(by_id("SearchBox"), "")


def s7_compare() -> None:
    with scene("S7_compare"):
        nav("Bandingkan material")
        tab = by_id("WallTab")
        if tab.get_toggle_state() != 1:
            click(tab, pause=1)
        facts["compare_a"] = choose(by_id("SelectA"), "Bata merah tanpa plester")
        facts["compare_b"] = choose(by_id("SelectB"), "Bata beton")
        time.sleep(1.5)
        facts["compare_texts"] = texts()
        shot("compare")
        weights = {"ThermalWeightBox": "20", "MoistureWeightBox": "30",
                   "CorrosionWeightBox": "35", "LifespanWeightBox": "15"}
        first = by_id("ThermalWeightBox")
        x, y = center(first)
        if y > 900:
            wheel(1100, 600, -4)
        for aid, value in weights.items():
            clear_and_type(by_id(aid), value)
        shot("weights")
        click(by_id("ApplyWeightsBtn"), pause=2)
        facts["compare_weighted_texts"] = texts()
        shot("weights-applied")
        wheel(1100, 650, -6)
        time.sleep(1.5)
        shot("ranking")
        wheel(1100, 650, 12)


def s8_simulation() -> None:
    with scene("S8_simulation"):
        nav("Simulasi Emisi")
        time.sleep(1)
        facts["sim_label"] = choose(by_id("HorizonBox"), "50")
        time.sleep(2.5)
        facts["sim_texts"] = texts()
        shot("sim-50")
        wheel(1100, 650, -5)
        time.sleep(1.5)
        shot("sim-50-detail")
        wheel(1100, 650, 10)


def s9_schedule() -> None:
    with scene("S9_schedule"):
        nav("Jadwal Pekerjaan")
        time.sleep(1)
        refresh = find_all(title="Perbarui prakiraan", control_type="Button")
        if refresh:
            click(refresh[0], pause=1)
            wait_for(lambda: len(find_all(control_type="Button")) > 20, 30, 1)
        time.sleep(2)
        click(by_id("CastTab"), pause=1.5)
        facts["schedule_texts"] = texts()
        shot("forecast")
        clear_and_type(by_id("JobName"), "Pengecoran lantai")
        facts["job_kind"] = choose(by_id("JobKind"), "Pengecoran")
        today = date.today()
        for aid, d in (("JobStart", today), ("JobEnd", today + timedelta(days=13))):
            picker = by_id(aid)
            edits = [e for e in picker.descendants(control_type="Edit")]
            target = edits[0] if edits else picker
            clear_and_type(target, d.strftime("%d/%m/%Y"))
            keyboard.send_keys("{TAB}")
            time.sleep(0.4)
        shot("job-form")
        click(by_name("Tambahkan pekerjaan", "Button"), pause=2)
        # Pick a day card. Prefer one the app marks as not suitable, to show the risk confirmation.
        cells = [b for b in find_all(control_type="Button") if any(k in b.window_text() for k in ("Tidak layak", "Layak", "Waspada"))]
        if not cells:
            cells = [b for b in find_all(control_type="Button")
                     if b.rectangle().width() < 140 and b.rectangle().height() > 90]
        risky = [c for c in cells if "Tidak layak" in c.window_text()]
        facts["day_cells"] = [c.window_text() for c in cells]
        pick = (risky or cells)[min(2, len(risky or cells) - 1)] if cells else None
        if pick is not None:
            click(pick, pause=1.5)
            facts["day_detail_texts"] = texts()
            shot("day")
        lock = find_all(title="Kunci tanggal", control_type="Button")
        if lock:
            click(lock[0], pause=2.5)
            dialog = None
            for w in Desktop(backend="uia").windows(process=APP.process):
                if w.window_text() == "Wastu" and w.class_name() == "#32770":
                    dialog = w
            if dialog is None:
                for w in Desktop(backend="win32").windows(process=APP.process):
                    if w.class_name() == "#32770":
                        dialog = w
            if dialog is not None:
                facts["risk_dialog"] = dialog.window_text() + " | " + " ".join(
                    t.window_text() for t in dialog.descendants() if t.window_text())
                shot("risk-dialog")
                time.sleep(3.5)
                cancel = [b for b in dialog.descendants() if b.window_text() in ("Cancel", "Batal")]
                if cancel:
                    click(cancel[0], pause=1.5)
                else:
                    keyboard.send_keys("{ESC}")
                    time.sleep(1.5)
            else:
                facts["risk_dialog"] = None
                shot("after-lock")
        facts["schedule_after_texts"] = texts()


def s10_report() -> None:
    with scene("S10_report"):
        nav("Laporan")
        time.sleep(1)
        for aid in ("CompBothRadio", "Hor50Radio"):
            try:
                click(by_id(aid, timeout=4), pause=0.8)
            except Exception as exc:  # noqa: BLE001
                log(f"{aid} not available: {exc}")
        facts["report_texts"] = texts()
        shot("report-options")
        click(by_name("Simpan PDF", "Button"), pause=2)
        pdf = OUT / "Laporan-Rumah-Bu-Wulan.pdf"
        dialog = None
        for _ in range(20):
            for w in Desktop(backend="uia").windows(process=APP.process):
                if w.class_name() == "#32770":
                    dialog = w
            if dialog:
                break
            time.sleep(0.5)
        if dialog is not None:
            shot("save-dialog")
            edit = [e for e in dialog.descendants(control_type="Edit") if e.automation_id() == "1001"]
            if edit:
                click(edit[0], pause=0.3)
            keyboard.send_keys("^a{BACKSPACE}")
            type_text(str(pdf), 0.02)
            time.sleep(0.6)
            keyboard.send_keys("{ENTER}")
            time.sleep(3)
            for w in Desktop(backend="uia").windows(process=APP.process):
                if w.class_name() == "#32770":
                    facts["report_done_dialog"] = " ".join(t.window_text() for t in w.descendants() if t.window_text())
                    shot("saved-dialog")
                    time.sleep(2.5)
                    ok = [b for b in w.descendants(control_type="Button") if b.window_text() == "OK"]
                    if ok:
                        click(ok[0], pause=1.2)
                    else:
                        keyboard.send_keys("{ENTER}")
        time.sleep(1.5)
        wheel(1100, 650, -6)
        time.sleep(1.5)
        facts["report_history_texts"] = texts()
        shot("history")
        facts["pdf_exists"] = pdf.exists()


APP = None


def main() -> None:
    global T0, win, APP
    rec = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "gdigrab", "-framerate", "30", "-draw_mouse", "1",
         "-i", "desktop", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
         str(OUT / "demo.mp4")],
        stdin=subprocess.PIPE,
    )
    T0 = time.time()  # ffmpeg starts now; markers are relative to the first recorded frame
    time.sleep(1.0)
    APP = Application(backend="uia").start(EXE)
    win = APP.window(title_re=".*Wastu.*")
    win.wait("visible", timeout=60)
    time.sleep(3)
    win.maximize()
    win = APP.top_window()
    time.sleep(3)
    mouse.move(coords=tuple(cursor))
    try:
        s4_project()
        s5_climate()
        s6_materials()
        s7_compare()
        s8_simulation()
        s9_schedule()
        s10_report()
        time.sleep(2)
    finally:
        markers.append({"scene": "END", "start": now(), "end": now(), "ok": True})
        rec.stdin.write(b"q")
        rec.stdin.flush()
        try:
            rec.wait(timeout=60)
        except subprocess.TimeoutExpired:
            rec.kill()
        (OUT / "markers.json").write_text(json.dumps(markers, indent=2, ensure_ascii=False), encoding="utf-8")
        (OUT / "facts.json").write_text(json.dumps(facts, indent=2, ensure_ascii=False), encoding="utf-8")
        (OUT / "log.txt").write_text("\n".join(log_lines), encoding="utf-8")
        try:
            APP.kill()
        except Exception:  # noqa: BLE001
            pass


if __name__ == "__main__":
    main()
