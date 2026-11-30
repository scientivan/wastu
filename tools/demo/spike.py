"""Spike: check that the runner can show, drive, and record the real Wastu window."""
import os
import subprocess
import time
from pathlib import Path

from PIL import ImageGrab
from pywinauto import Application, Desktop

OUT = Path(os.environ["DEMO_OUT"])
EXE = os.environ["WASTU_EXE"]


def shot(name: str) -> None:
    ImageGrab.grab().save(OUT / f"{name}.png")


def dump(window, name: str) -> None:
    lines = []
    for el in window.descendants():
        info = el.element_info
        r = info.rectangle
        lines.append(f"{info.control_type}\t{info.automation_id}\t{info.name!r}\t{r.left},{r.top},{r.right},{r.bottom}")
    (OUT / f"{name}.tree.txt").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    rec = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "gdigrab", "-framerate", "30", "-draw_mouse", "1",
         "-i", "desktop", "-t", "60", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
         str(OUT / "spike.mp4")],
        stdin=subprocess.PIPE,
    )
    app = Application(backend="uia").start(EXE)
    time.sleep(8)
    win = app.top_window()
    win.wait("visible", timeout=30)
    win.maximize()
    time.sleep(2)
    shot("01-start")
    dump(win, "01-start")
    for w in Desktop(backend="uia").windows():
        print("window:", w.window_text(), w.rectangle())
    try:
        win.child_window(title="Buat proyek baru", control_type="Button").click_input()
        time.sleep(3)
        shot("02-create")
        dump(win, "02-create")
    except Exception as exc:  # noqa: BLE001
        print("create click failed:", exc)
    time.sleep(3)
    rec.stdin.write(b"q")
    rec.stdin.flush()
    rec.wait(timeout=30)
    app.kill()


if __name__ == "__main__":
    main()
