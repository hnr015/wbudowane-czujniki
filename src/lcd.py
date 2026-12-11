"""ILI9341 driver for the Waveshare 2.4" LCD (240x320) over SPI.

Own small driver on spidev + gpiozero, because RPi.GPIO (used by the Waveshare
examples and by luma.lcd's GPIO layer) does not work on the Pi 5.

Wiring (README > Pinout): SPI0 MOSI/SCLK, CS on CE1 (spidev 0.1, CE0 is used by
the Sense HAT), DC = BCM5, RST = BCM6, backlight BL = BCM18 (PWM brightness).

How it talks to the controller: DC low = the byte is a command, DC high = data.
A frame is sent by setting the column/page window (0x2A/0x2B), then memory
write (0x2C) and the pixels as RGB565, 2 bytes per pixel, big-endian.

Test on the Pi from the repo root (color bars and the orientation, 15 s):
    .venv/bin/python -m src.lcd
"""

from __future__ import annotations

import logging
import time

from src.config import ConfigError

log = logging.getLogger("climate.lcd")

NATIVE_WIDTH, NATIVE_HEIGHT = 240, 320

# Commands (ILI9341 datasheet, chapter 8)
SWRESET = 0x01
SLPIN = 0x10
SLPOUT = 0x11
INVOFF = 0x20
INVON = 0x21
DISPOFF = 0x28
DISPON = 0x29
CASET = 0x2A
PASET = 0x2B
RAMWR = 0x2C
MADCTL = 0x36
PIXFMT = 0x3A

# MADCTL bits: row/column order and RGB/BGR
MADCTL_MY = 0x80
MADCTL_MX = 0x40
MADCTL_MV = 0x20
MADCTL_BGR = 0x08
ROTATIONS = {  # rotation -> (MADCTL bits, width, height)
    0: (MADCTL_MX, 240, 320),
    90: (MADCTL_MV, 320, 240),
    180: (MADCTL_MY, 240, 320),
    270: (MADCTL_MX | MADCTL_MY | MADCTL_MV, 320, 240),
}

# Power-on settings: power control, VCOM, frame rate, gamma. This is the common
# ILI9341 init sequence (as in the Adafruit and Waveshare drivers).
INIT_SEQUENCE = (
    (0xEF, (0x03, 0x80, 0x02)),
    (0xCF, (0x00, 0xC1, 0x30)),        # power control B
    (0xED, (0x64, 0x03, 0x12, 0x81)),  # power on sequence
    (0xE8, (0x85, 0x00, 0x78)),        # driver timing A
    (0xCB, (0x39, 0x2C, 0x00, 0x34, 0x02)),  # power control A
    (0xF7, (0x20,)),                   # pump ratio
    (0xEA, (0x00, 0x00)),              # driver timing B
    (0xC0, (0x23,)),                   # power control 1: GVDD 4.6 V
    (0xC1, (0x10,)),                   # power control 2
    (0xC5, (0x3E, 0x28)),              # VCOM control 1
    (0xC7, (0x86,)),                   # VCOM control 2
    (PIXFMT, (0x55,)),                 # 16 bits per pixel (RGB565)
    (0xB1, (0x00, 0x18)),              # frame rate 79 Hz
    (0xB6, (0x08, 0x82, 0x27)),        # display function control
    (0xF2, (0x00,)),                   # 3-gamma off
    (0x26, (0x01,)),                   # gamma curve 1
    (0xE0, (0x0F, 0x31, 0x2B, 0x0C, 0x0E, 0x08, 0x4E, 0xF1,
            0x37, 0x07, 0x10, 0x03, 0x0E, 0x09, 0x00)),  # positive gamma
    (0xE1, (0x00, 0x0E, 0x14, 0x03, 0x11, 0x07, 0x31, 0xC1,
            0x48, 0x08, 0x0F, 0x0C, 0x31, 0x36, 0x0F)),  # negative gamma
)


class LcdError(Exception):
    """The LCD could not be opened (SPI or GPIO)."""


def parse_config(cfg: dict) -> dict:
    try:
        settings = {
            "spi_bus": int(cfg["spi_bus"]),
            "spi_device": int(cfg["spi_device"]),
            "spi_speed_hz": int(cfg["spi_speed_hz"]),
            "dc_pin": int(cfg["dc_pin"]),
            "rst_pin": int(cfg["rst_pin"]),
            "bl_pin": int(cfg["bl_pin"]),
            "brightness": float(cfg["brightness"]),
            "rotation": int(cfg["rotation"]),
            "bgr": bool(cfg["bgr"]),
            "invert": bool(cfg["invert"]),
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigError(
            "lcd: needs spi_bus, spi_device, spi_speed_hz, dc_pin, rst_pin, bl_pin, "
            "brightness, rotation, bgr and invert"
        ) from exc
    if settings["rotation"] not in ROTATIONS:
        raise ConfigError("lcd.rotation must be 0, 90, 180 or 270")
    if not 0 <= settings["brightness"] <= 1:
        raise ConfigError("lcd.brightness must be between 0 and 1")
    if not 1_000_000 <= settings["spi_speed_hz"] <= 80_000_000:
        raise ConfigError("lcd.spi_speed_hz must be between 1000000 and 80000000")
    return settings


def to_rgb565(image) -> bytes:
    """Pillow image -> RGB565 big-endian bytes, row by row."""
    import numpy as np

    rgb = np.asarray(image.convert("RGB"), dtype=np.uint16)
    pixels = ((rgb[..., 0] & 0xF8) << 8) | ((rgb[..., 1] & 0xFC) << 3) | (rgb[..., 2] >> 3)
    return pixels.astype(">u2").tobytes()


class ILI9341:
    def __init__(self, cfg: dict, pin_factory=None, spi=None) -> None:
        self.settings = parse_config(cfg)
        madctl, self.width, self.height = ROTATIONS[self.settings["rotation"]]
        self._madctl = madctl | (MADCTL_BGR if self.settings["bgr"] else 0)
        self._spi = self._dc = self._rst = self._bl = None
        try:
            if spi is None:
                import spidev

                spi = spidev.SpiDev()
                spi.open(self.settings["spi_bus"], self.settings["spi_device"])
            spi.max_speed_hz = self.settings["spi_speed_hz"]
            spi.mode = 0
            self._spi = spi

            from gpiozero import DigitalOutputDevice, PWMOutputDevice

            self._dc = DigitalOutputDevice(self.settings["dc_pin"], initial_value=False, pin_factory=pin_factory)
            self._rst = DigitalOutputDevice(self.settings["rst_pin"], initial_value=True, pin_factory=pin_factory)
            # 1 kHz: no visible flicker with the software PWM of the Pi 5
            self._bl = PWMOutputDevice(self.settings["bl_pin"], frequency=1000, initial_value=0,
                                       pin_factory=pin_factory)
        except Exception as exc:  # no /dev/spidev0.1 (SPI off), no GPIO, pin in use ...
            self.close()
            s = self.settings
            raise LcdError(
                f"cannot open LCD (SPI {s['spi_bus']}.{s['spi_device']}, DC GPIO{s['dc_pin']}, "
                f"RST GPIO{s['rst_pin']}, BL GPIO{s['bl_pin']}): {type(exc).__name__}: {exc}"
            ) from exc
        self.init()

    # Low level

    def command(self, cmd: int, data: bytes | tuple[int, ...] = ()) -> None:
        self._dc.off()
        self._spi.writebytes2([cmd])
        if data:
            self._dc.on()
            self._spi.writebytes2(bytes(data))

    def hardware_reset(self) -> None:
        self._rst.on()
        time.sleep(0.01)
        self._rst.off()  # reset pulse, at least 10 us
        time.sleep(0.01)
        self._rst.on()
        time.sleep(0.12)  # the controller needs up to 120 ms after reset

    def init(self) -> None:
        self.hardware_reset()
        self.command(SWRESET)
        time.sleep(0.15)
        for cmd, data in INIT_SEQUENCE:
            self.command(cmd, data)
        self.command(MADCTL, (self._madctl,))
        self.command(INVON if self.settings["invert"] else INVOFF)
        self.command(SLPOUT)
        time.sleep(0.12)  # wait after sleep out before the next command
        self.command(DISPON)
        self.brightness = self.settings["brightness"]
        log.info("LCD %dx%d ready (rotation %d)", self.width, self.height, self.settings["rotation"])

    def set_window(self, x0: int, y0: int, x1: int, y1: int) -> None:
        """Area that the next pixel data fills, inclusive."""
        self.command(CASET, (x0 >> 8, x0 & 0xFF, x1 >> 8, x1 & 0xFF))
        self.command(PASET, (y0 >> 8, y0 & 0xFF, y1 >> 8, y1 & 0xFF))

    # Drawing

    def display(self, image) -> None:
        """Show a Pillow image of exactly width x height pixels."""
        if image.size != (self.width, self.height):
            raise ValueError(f"image is {image.size}, the LCD is {self.width}x{self.height}")
        self.set_window(0, 0, self.width - 1, self.height - 1)
        self.command(RAMWR)
        self._dc.on()
        self._spi.writebytes2(to_rgb565(image))  # writebytes2 splits it into SPI-sized chunks

    def fill(self, color) -> None:
        from PIL import Image

        self.display(Image.new("RGB", (self.width, self.height), color))

    @property
    def brightness(self) -> float:
        return self._bl.value

    @brightness.setter
    def brightness(self, value: float) -> None:
        self._bl.value = max(0.0, min(1.0, value))

    def close(self) -> None:
        """Turn the display off (a frozen screen would show stale values) and free the pins."""
        if self._spi is not None and self._dc is not None and not self._dc.closed:
            try:
                self.command(DISPOFF)
                self.command(SLPIN)
            except Exception:
                pass
        for device in (self._bl, self._dc, self._rst):
            if device is not None:
                device.close()
        if self._spi is not None:
            self._spi.close()
        self._spi = self._dc = self._rst = self._bl = None


def test_pattern(width: int, height: int):
    """Color bars, a frame and a label at the top, to check colors and orientation."""
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "black")
    draw = ImageDraw.Draw(image)
    colors = [("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255)),
              ("white", (255, 255, 255))]
    top, bottom = height // 4, height - 10
    bar = (width - 20) // len(colors)
    for i, (name, color) in enumerate(colors):
        x = 10 + i * bar
        draw.rectangle((x, top, x + bar - 4, bottom), fill=color)
        draw.text((x + 4, bottom - 14), name, fill="white" if name == "blue" else "black")
    draw.rectangle((0, 0, width - 1, height - 1), outline="yellow")
    draw.text((10, 8), f"TOP  ILI9341 {width}x{height}", fill="white")
    draw.text((10, 24), "bars: red green blue white", fill="white")
    return image


def main() -> None:
    """Hardware test: show the test pattern for 15 s."""
    from src.config import load_config

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        lcd = ILI9341(load_config()["lcd"])
    except (LcdError, ConfigError) as exc:
        log.critical("%s", exc)
        raise SystemExit(1) from exc
    try:
        start = time.monotonic()
        lcd.display(test_pattern(lcd.width, lcd.height))
        log.info("Frame sent in %.0f ms. Check: 'TOP' at the top, bars red, green, blue, white "
                 "(red and blue swapped: set lcd.bgr; inverted colors: set lcd.invert)",
                 (time.monotonic() - start) * 1000)
        time.sleep(15)
    except KeyboardInterrupt:
        pass
    finally:
        lcd.close()


if __name__ == "__main__":
    main()
