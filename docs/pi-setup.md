# Raspberry Pi setup

Step-by-step setup of the Raspberry Pi 5 from a blank NVMe SSD to a working Python
environment with the Sense HAT, I2C and SPI.

## 1. Install the OS on the NVMe SSD

The system boots from an NVMe SSD on an M.2 adapter connected to the Pi's PCIe port.
Write the OS to the SSD with [Raspberry Pi Imager](https://www.raspberrypi.com/software/),
either:

- on a PC, with the SSD in a USB M.2 enclosure, or
- on the Pi itself, booted once from any SD card or USB stick, with the SSD on the M.2 adapter
  (it shows up as `/dev/nvme0n1`).

Imager settings:

1. **Device:** Raspberry Pi 5
2. **OS:** Raspberry Pi OS (64-bit). The Lite version is enough, the Pi runs headless.
3. **Storage:** the NVMe SSD
4. **OS customisation** (edit settings):
   - hostname, e.g. `klimat`
   - username and password
   - Wi-Fi network and country
   - locale / time zone
   - **Services:** enable SSH (password or public key)

Then power off, remove any SD card or USB stick and boot. With no SD card inserted the Pi 5
boots from NVMe with the default boot order. If it does not, see Troubleshooting.

## 2. Assemble the hardware

With the power **off**: Pi → 40-pin ribbon → Maker HAT Base → Sense HAT on the HAT
header. Keep the Sense HAT away from the CPU so its heat does not skew the temperature.
Then wire the LCD to the Maker HAT Base breakout pins, see the pinout in the
[README](../README.md#pinout): VCC to 3.3 V (not 5 V), CS to CE1 (BCM7, physical pin 26),
not CE0.

## 3. Connect over SSH

```bash
ssh <user>@klimat.local
```

If `.local` does not resolve, find the Pi's IP address in your router.

## 4. Update the system and clone the repo

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y git
git clone https://github.com/hnr015/wbudowane-czujniki.git
cd wbudowane-czujniki
```

## 5. Run the setup script

```bash
./scripts/setup_pi.sh
sudo reboot
```

[`scripts/setup_pi.sh`](../scripts/setup_pi.sh) is safe to run again. It:

- installs system packages (`python3-sense-hat`, `python3-lgpio`, `i2c-tools`, build tools),
- enables SSH, I2C and SPI with `raspi-config nonint`,
- adds your user to the `gpio`, `i2c` and `spi` groups,
- creates `.venv` with `--system-site-packages` and installs `requirements.txt`,
- creates `.env` from `.env.example` if missing.

## 6. Check the setup

After the reboot:

```bash
cd wbudowane-czujniki
.venv/bin/python scripts/check_pi.py
```

All checks should show `[ OK ]`, including live Sense HAT readings.

You can also list the devices on the I2C bus:

```bash
i2cdetect -y 1
```

| Address | Device |
|---|---|
| `1c`, `6a` | LSM9DS1 (IMU, not used) |
| `46` | LED matrix / joystick controller (may show as `UU`) |
| `5c` | LPS25HB (pressure) |
| `5f` | HTS221 (humidity) |

## Troubleshooting

| Problem | Fix |
|---|---|
| Pi does not boot from NVMe | Boot once from an SD card, update the bootloader (`sudo rpi-eeprom-update -a`, reboot) and check that the SSD is visible in `lsblk`. Non-official M.2 adapters may need `dtparam=pciex1` in `/boot/firmware/config.txt`. To boot NVMe first even with an SD card inserted, set `BOOT_ORDER=0xf416` with `sudo rpi-eeprom-config --edit`. |
| Sense HAT not found / no addresses in `i2cdetect` | Check the ribbon and the HAT seating. If the HAT is not auto-detected through the Maker HAT Base, add `dtoverlay=rpi-sense` to `/boot/firmware/config.txt` and reboot. |
| `/dev/i2c-1` or `/dev/spidev0.1` missing | Run `./scripts/setup_pi.sh` again and reboot. |
| `Permission denied` on GPIO, I2C or SPI | Group changes need a new login: log out and back in, or reboot. |
| `pip` fails building a package | Make sure `python3-dev` and `build-essential` are installed (the setup script does this). |
| First pressure reading is `0` | Normal for the LPS25HB right after start, the next reading is valid. |
| `RuntimeError: ... RPi.GPIO` | RPi.GPIO does not work on the Pi 5. Use gpiozero, never RPi.GPIO. |
| LCD stays white or black | The controller gets no data: check DIN (MOSI, pin 19), CLK (pin 23), CS on CE1 (pin 26), DC (pin 29), RST (pin 31) and 3.3 V. Run `.venv/bin/python -m src.lcd` and read its error. |
| LCD picture garbled or flickering | Lower `lcd.spi_speed_hz` in `config/config.yaml`, e.g. to `16000000` (long wires). |
| LCD red and blue swapped / colors inverted / picture rotated | Flip `lcd.bgr` / `lcd.invert`, change `lcd.rotation` (0, 90, 180, 270) in `config/config.yaml`. |
| LCD dark, but the picture is there | Backlight: check BL (pin 12, BCM18) and `lcd.brightness`. |
