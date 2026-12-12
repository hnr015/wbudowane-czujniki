# Project report (LaTeX, Polish)

`raport.tex` is the main file, the chapters are in `rozdzialy/`. The figures are drawn in
TikZ, the LCD preview comes from `docs/img/screen.png`.

## Build

From this folder:

```bash
latexmk -pdf raport.tex     # TeX Live or MiKTeX
# or
tectonic raport.tex         # downloads the packages it needs
```

The output is `raport.pdf` (not in git, like the other build files).

## Still to fill in

- Places marked in red **[DO UZUPEŁNIENIA: ...]** and the **?** cells in the result tables:
  the Pi results from `docs/testing.md` (sections 1–4) and `docs/wireshark.md`. The build
  log ends with `Raport: miejsc do uzupelnienia: N`.
- Screenshots: put them in `report/img/` under these names. Until a file is there, the
  PDF shows a red frame with what it should contain.

| File | Content | Chapter |
|---|---|---|
| `lcd-foto.jpg` | photo of the LCD on the device | 5.2 |
| `email-alert.png` | an alert email from Grafana | 5.4 |
| `grafana-panel.png` | the Indoor climate dashboard | 6.2 |
| `wireshark-1883-connect.png` | port 1883: CONNECT with username and password (blur the password) | 8.2 |
| `wireshark-8883-clienthello.png` | port 8883: ClientHello with server_name | 8.2 |
| `test-tryb-lcd.jpg` | the LCD in the error state during an injected fault | 9.1 |
| `thingspeak-awaria.png` | the ThingSpeak channel chart around the network outage | 9.2 |
| `grafana-dlugi.png` | the dashboard over the whole long-run test | 9.3 |
