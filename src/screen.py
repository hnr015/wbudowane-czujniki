"""Main LCD screen: state bar, the three measurements and what is wrong.

    +--------------------------------------+
    | WARNING                        14:05 |  state bar: green / yellow / red
    | Temperature              26.4 °C     |  value colored by its threshold
    | Humidity                 45.3 %      |
    | Pressure               1012.3 hPa    |
    | temperature 26.4 outside warning ... |  reasons (codes, thresholds)
    +--------------------------------------+

In the error state the whole screen turns red. The layout adapts to portrait
(240x320) and landscape (320x240).

Preview without hardware (PNG files of the three states):
    .venv/bin/python -m src.screen --png /tmp
Demo on the LCD (cycles normal / warning / error):
    .venv/bin/python -m src.screen
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from functools import lru_cache
from typing import TYPE_CHECKING

from PIL import Image, ImageDraw, ImageFont

from src.state import State, Status

if TYPE_CHECKING:
    from src.lcd import ILI9341
    from src.sensors import Reading

log = logging.getLogger("climate.screen")

FONT_DIR = "/usr/share/fonts/truetype/dejavu/"  # fonts-dejavu-core (apt)

# state -> (bar color, bar text color, screen background)
STATE_STYLE = {
    State.NORMAL: ((46, 125, 50), "white", (0, 0, 0)),
    State.WARNING: ((249, 168, 37), "black", (0, 0, 0)),
    State.ERROR: ((198, 40, 40), "white", (90, 0, 0)),
}
# threshold level of a value -> its color
LEVEL_COLORS = {
    State.NORMAL: (255, 255, 255),
    State.WARNING: (255, 213, 79),
    State.ERROR: (255, 138, 128),
}
LABEL_COLOR = (176, 190, 197)

# (reading field, label, unit, decimals)
ROWS = (
    ("temperature", "Temperature", "°C", 1),
    ("humidity", "Humidity", "%", 1),
    ("pressure", "Pressure", "hPa", 1),
)


@lru_cache(maxsize=16)
def font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    names = ("DejaVuSans-Bold.ttf", "arialbd.ttf") if bold else ("DejaVuSans.ttf", "arial.ttf")
    for path in (FONT_DIR + names[0], *names):  # the Pi, then system fonts (e.g. Windows preview)
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)  # Pillow's built-in font


def fit(draw: ImageDraw.ImageDraw, text: str, fnt, width: int) -> str:
    """Cut text with an ellipsis so it fits in width pixels."""
    if draw.textlength(text, font=fnt) <= width:
        return text
    while text and draw.textlength(text + "…", font=fnt) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def wrap(draw: ImageDraw.ImageDraw, text: str, fnt, width: int, max_lines: int) -> list[str]:
    """Word-wrap text into at most max_lines lines, the last one cut with an ellipsis."""
    lines: list[str] = []
    words = text.split()
    while words and len(lines) < max_lines:
        line = words.pop(0)
        while words and draw.textlength(line + " " + words[0], font=fnt) <= width:
            line += " " + words.pop(0)
        lines.append(line)
    if words and lines:
        lines[-1] = fit(draw, lines[-1] + " " + " ".join(words), fnt, width)
    return [fit(draw, line, fnt, width) for line in lines]


def short_reasons(status: Status | None) -> str:
    """'E04 temperature sensors disagree: |T...| = 3.4' -> 'E04 temperature sensors disagree'."""
    if status is None:
        return "Starting…"
    if not status.reasons:
        return "All readings OK"
    return "; ".join(dict.fromkeys(reason.split(":")[0] for reason in status.reasons))


def render(size: tuple[int, int], reading: Reading | None, status: Status | None,
           now: datetime | None = None) -> Image.Image:
    width, height = size
    state = status.state if status else State.NORMAL
    bar_color, bar_text, background = STATE_STYLE[state]
    if status is None:  # before the first reading: neutral, not "normal"
        bar_color = (84, 110, 122)
    levels = status.levels if status else {}
    now = now or datetime.now()

    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    unit = min(width, height)  # 240 in both orientations
    pad = unit // 24

    # State bar
    bar_h = unit // 5
    draw.rectangle((0, 0, width, bar_h), fill=bar_color)
    title = font(bar_h * 11 // 20, bold=True)
    clock = font(bar_h * 2 // 5)
    draw.text((pad, bar_h // 2), state.label.upper() if status else "STARTING", font=title,
              fill=bar_text, anchor="lm")
    draw.text((width - pad, bar_h // 2), now.strftime("%H:%M"), font=clock, fill=bar_text, anchor="rm")

    # Reasons at the bottom, 2 lines
    small = font(unit // 15)
    line_h = unit // 15 + 4
    footer_h = 2 * line_h + pad
    lines = wrap(draw, short_reasons(status), small, width - 2 * pad, 2)
    for i, line in enumerate(lines):
        draw.text((pad, height - footer_h + i * line_h), line, font=small, fill=LABEL_COLOR)

    # Measurements between the bar and the footer
    top = bar_h + pad
    row_h = (height - footer_h - top) // len(ROWS)
    portrait = height > width
    value_font = font(row_h * (9 if portrait else 11) // 20, bold=True)
    label_font = font(unit // 14)
    for i, (field, label, unit_text, decimals) in enumerate(ROWS):
        y = top + i * row_h
        value = getattr(reading, field, None) if reading is not None else None
        if value is None or not math.isfinite(value):
            text, color = "--", LABEL_COLOR
        else:
            text = f"{value:.{decimals}f} {unit_text}"
            color = LEVEL_COLORS[levels.get(field, State.NORMAL)]
        if portrait:  # label above the value
            draw.text((pad, y), label, font=label_font, fill=LABEL_COLOR)
            draw.text((width - pad, y + row_h - pad), text, font=value_font, fill=color, anchor="rs")
        else:  # label left, value right
            draw.text((pad, y + row_h // 2), label, font=label_font, fill=LABEL_COLOR, anchor="lm")
            draw.text((width - pad, y + row_h // 2), text, font=value_font, fill=color, anchor="rm")
    return image


class Screen:
    """Draws the main screen on the LCD. A display error is logged, not raised."""

    def __init__(self, lcd: ILI9341) -> None:
        self._lcd = lcd
        self._failed = False
        self.show(None, None)

    def show(self, reading: Reading | None, status: Status | None) -> None:
        try:
            self._lcd.display(render((self._lcd.width, self._lcd.height), reading, status))
        except Exception as exc:  # e.g. SPI write error: keep measuring
            if not self._failed:
                log.error("LCD update failed: %s: %s", type(exc).__name__, exc)
            self._failed = True
        else:
            if self._failed:
                log.info("LCD works again")
            self._failed = False

    def close(self) -> None:
        self._lcd.close()


def demo_screens() -> list[tuple[str, Reading, Status]]:
    """Example readings for the three states."""
    from datetime import timezone

    from src.sensors import Reading

    def reading(t, h, p=1012.3):
        return Reading(datetime.now(timezone.utc), t, t - 1.2, h, p)

    return [
        ("normal", reading(22.4, 45.3), Status(State.NORMAL)),
        ("warning", reading(26.4, 45.3),
         Status(State.WARNING, ("temperature 26.4 outside warning range 18..26",),
                levels={"temperature": State.WARNING})),
        ("error", reading(22.4, 72.5),
         Status(State.ERROR, ("humidity 72.5 outside critical range 20..70",
                              "E05 InfluxDB write failed: HTTP 401 Unauthorized"),
                levels={"humidity": State.ERROR})),
    ]


def main() -> None:
    import argparse
    import time
    from pathlib import Path

    from src.config import ConfigError, load_config
    from src.lcd import ILI9341, LcdError

    parser = argparse.ArgumentParser(description="Main screen preview")
    parser.add_argument("--png", metavar="DIR", help="save PNG previews instead of using the LCD")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if args.png:
        for name, reading, status in demo_screens():
            for size in ((320, 240), (240, 320)):
                path = Path(args.png) / f"screen_{name}_{size[0]}x{size[1]}.png"
                render(size, reading, status).save(path)
                log.info("Saved %s", path)
        return

    try:
        lcd = ILI9341(load_config()["lcd"])
    except (LcdError, ConfigError) as exc:
        log.critical("%s", exc)
        raise SystemExit(1) from exc
    screen = Screen(lcd)
    try:
        for _ in range(2):
            for name, reading, status in demo_screens():
                log.info("Showing %s", name)
                screen.show(reading, status)
                time.sleep(3)
    except KeyboardInterrupt:
        pass
    finally:
        screen.close()


if __name__ == "__main__":
    main()
