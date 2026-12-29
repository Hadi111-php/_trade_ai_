#!/usr/bin/env python3
"""Touch-friendly, vertical two-pane file copier for Termux; standard library only."""
import curses
import shutil
from pathlib import Path


def transfer(source, destination_folder, move=False):
    """Copy or move one item into destination_folder; never overwrite existing data."""
    source = Path(source)
    destination_folder = Path(destination_folder)
    if not source.exists():
        raise FileNotFoundError(f"مبدا پیدا نشد: {source}")
    if not destination_folder.is_dir():
        raise NotADirectoryError(f"مقصد پوشه نیست یا در دسترس نیست: {destination_folder}")

    destination = destination_folder / source.name
    if destination.exists():
        raise FileExistsError(f"هم‌نامش از قبل هست؛ برای جلوگیری از پاک‌شدن چیزی رد شد: {destination.name}")

    source_real = source.resolve()
    destination_real = destination.resolve(strict=False)
    if source.is_dir():
        try:
            destination_real.relative_to(source_real)
        except ValueError:
            pass
        else:
            raise ValueError("نمی‌شود یک پوشه را داخل خودش کپی یا منتقل کرد.")

    if move:
        shutil.move(str(source), str(destination))
    elif source.is_dir():
        shutil.copytree(source, destination, copy_function=shutil.copy2)
    else:
        shutil.copy2(source, destination)
    return destination


class Pane:
    def __init__(self, path, label):
        self.path = Path(path).expanduser()
        self.label = label
        self.entries = []
        self.index = 0
        self.offset = 0
        self.error = ""
        self.refresh()

    def refresh(self):
        self.error = ""
        try:
            self.entries = sorted(self.path.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold()))
        except OSError as exc:
            self.entries = []
            self.error = str(exc)
        self.index = min(self.index, max(0, len(self.entries) - 1))
        self.offset = min(self.offset, self.index)

    def enter(self):
        if self.entries and self.entries[self.index].is_dir():
            self.path = self.entries[self.index]
            self.index = self.offset = 0
            self.refresh()

    def parent(self):
        parent = self.path.parent
        if parent != self.path:
            self.path = parent
            self.index = self.offset = 0
            self.refresh()


def _clip(value, width):
    width = max(0, width - 1)
    if width <= 0:
        return ""
    return value if len(value) <= width else value[:max(0, width - 1)] + "…"


def _draw_pane(screen, pane, y, height, width, active):
    if height <= 0:
        return
    color = curses.color_pair(2 if active else 1)
    screen.attron(color | (curses.A_BOLD if active else 0))
    screen.addnstr(y, 0, _clip(("▶ " if active else "  ") + pane.label + "  " + str(pane.path), width), width)
    screen.attroff(color | (curses.A_BOLD if active else 0))
    if height > 1:
        screen.addnstr(y + 1, 0, _clip("────────────────────────────────────────", width), width)
    rows = max(0, height - 2)
    for row in range(rows):
        index = pane.offset + row
        line_y = y + 2 + row
        if index >= len(pane.entries):
            if row == 0 and pane.error:
                screen.addnstr(line_y, 0, _clip(pane.error, width), width)
            elif row == 0 and not pane.entries:
                screen.addnstr(line_y, 0, _clip("(خالی)" if not pane.error else pane.error, width), width)
            continue
        entry = pane.entries[index]
        marker = "[+] " if entry.is_dir() else "    "
        line = _clip(marker + entry.name, width)
        if index == pane.index:
            screen.attron(curses.color_pair(3) | curses.A_BOLD)
            screen.addnstr(line_y, 0, line, width)
            screen.attroff(curses.color_pair(3) | curses.A_BOLD)
        else:
            screen.addnstr(line_y, 0, line, width)


def _draw(screen, panes, active, status):
    screen.erase()
    height, width = screen.getmaxyx()
    screen.addnstr(0, 0, _clip("مدیر فایل ترموکس — دو پنل عمودی", width), width, curses.A_BOLD)
    usable = max(0, height - 5)
    top_height = usable // 2
    _draw_pane(screen, panes[0], 1, top_height, width, active == 0)
    bottom_y = 1 + top_height
    _draw_pane(screen, panes[1], bottom_y, usable - top_height, width, active == 1)
    footer = max(1, height - 3)
    screen.addnstr(footer, 0, _clip(status, width), width)
    screen.addnstr(height - 2, 0, _clip("↑↓ حرکت  Enter ورود  Backspace برگشت  Tab پنل  c کپی  m انتقال  r تازه‌سازی  q خروج", width), width)
    screen.addnstr(height - 1, 0, _clip("کپی/انتقال از پنل فعال به پنل دیگر؛ روی فایل‌های هم‌نام بازنویسی نمی‌شود.", width), width)
    screen.refresh()


def run(screen):
    curses.curs_set(0)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_CYAN, -1)
    curses.init_pair(2, curses.COLOR_YELLOW, -1)
    curses.init_pair(3, curses.COLOR_BLACK, curses.COLOR_CYAN)
    screen.keypad(True)
    home = Path.home()
    phone = home / "storage" / "shared"
    panes = [Pane(home, "ترموکس / خانه"), Pane(phone, "حافظهٔ مشترک گوشی")]
    active = 0
    status = ("پنل ترموکس بالا است؛ با Tab پنل گوشی را فعال کن."
              if phone.is_dir() else "اول در ترموکس اجرا کن: termux-setup-storage")

    while True:
        _draw(screen, panes, active, status)
        key = screen.getch()
        pane = panes[active]
        if key in (ord("q"), ord("Q")):
            break
        if key == 9:
            active = 1 - active
            status = "پنل فعال عوض شد."
        elif key in (curses.KEY_UP, ord("k")) and pane.entries:
            pane.index = max(0, pane.index - 1)
            pane.offset = min(pane.offset, pane.index)
        elif key in (curses.KEY_DOWN, ord("j")) and pane.entries:
            pane.index = min(len(pane.entries) - 1, pane.index + 1)
            visible = max(1, (screen.getmaxyx()[0] - 10) // 2)
            if pane.index >= pane.offset + visible:
                pane.offset = pane.index - visible + 1
        elif key in (curses.KEY_ENTER, 10, 13):
            old_path = pane.path
            pane.enter()
            status = f"پوشه: {pane.path}" if pane.path != old_path else "این مورد پوشه نیست."
        elif key in (curses.KEY_BACKSPACE, 127, 8):
            pane.parent()
            status = f"پوشه: {pane.path}"
        elif key in (ord("r"), ord("R")):
            panes[0].refresh()
            panes[1].refresh()
            status = "فهرست‌ها تازه شدند."
        elif key in (ord("c"), ord("C"), ord("m"), ord("M")):
            if not pane.entries:
                status = "این پنل فایل یا پوشه‌ای ندارد."
                continue
            item = pane.entries[pane.index]
            destination = panes[1 - active].path
            is_move = key in (ord("m"), ord("M"))
            if is_move:
                screen.addnstr(max(0, screen.getmaxyx()[0] - 4), 0,
                               _clip(f"انتقال {item.name}؟ برای تأیید y بزن، هر کلید دیگر لغو است.", screen.getmaxyx()[1]),
                               screen.getmaxyx()[1])
                screen.refresh()
                if screen.getch() not in (ord("y"), ord("Y")):
                    status = "انتقال لغو شد."
                    continue
            try:
                result = transfer(item, destination, move=is_move)
                status = ("منتقل شد: " if is_move else "کپی شد: ") + result.name
                panes[0].refresh()
                panes[1].refresh()
            except (OSError, ValueError) as exc:
                status = str(exc)
        elif key == ord("?"):
            status = "Tab پنل را عوض می‌کند؛ c کپی، m انتقال با تأیید، Enter ورود به پوشه."


def main():
    try:
        curses.wrapper(run)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
