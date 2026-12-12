# Project report (LaTeX, Polish)

There are two reports with the same content and different title pages, one per course:

- `raport-systemy-wbudowane.tex`: Systemy Wbudowane 2,
- `raport-czujniki.tex`: Czujniki w sieciach sensorowych.

Both only set the title page data and load `wspolne.tex`, which holds the preamble, the
title page layout and the list of chapters. The chapters are in `rozdzialy/`. The figures
are drawn in TikZ, the LCD preview comes from `docs/img/screen.png`.

## Build

From this folder:

```bash
latexmk -pdf raport-systemy-wbudowane.tex raport-czujniki.tex   # TeX Live or MiKTeX
# or
tectonic raport-systemy-wbudowane.tex   # downloads the packages it needs
tectonic raport-czujniki.tex
```

The output is `raport-systemy-wbudowane.pdf` and `raport-czujniki.pdf` (not in git, like
the other build files). `wspolne.tex` does not compile on its own.

## Still to fill in

- Places marked in red **[DO UZUPEŁNIENIA: ...]** and the **?** cells in the result tables:
  the Pi results from `docs/testing.md` (sections 1–4). The build
  log ends with `Raport: miejsc do uzupelnienia: N`.
- Screenshots: put them in `report/img/` under these names. Until a file is there, the
  PDF shows a red frame with what it should contain.

| File | Content | Chapter |
|---|---|---|
| `lcd-foto.jpg` | photo of the LCD on the device | 5.2 |
| `grafana-panel.png` | the Indoor climate dashboard | 6.2 |
| `test-tryb-lcd.jpg` | the LCD in the error state during an injected fault | 9.1 |
| `thingspeak-awaria.png` | the ThingSpeak channel chart around the network outage | 9.2 |
| `grafana-dlugi.png` | the dashboard over the whole long-run test | 9.3 |
