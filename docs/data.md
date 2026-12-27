# Data and licence

Meter, weather and building metadata come from the
[Building Data Genome Project 2](https://github.com/buds-lab/building-data-genome-project-2)
(Miller et al., *Scientific Data* 7, 368, 2020, https://doi.org/10.1038/s41597-020-00712-x).

The upstream [`LICENSE`](https://github.com/buds-lab/building-data-genome-project-2/blob/master/LICENSE) file is
headed "Attribution-ShareAlike 4.0 Unported", but no such licence exists (4.0 is called "International"); its text
is [CC BY-SA 3.0 Unported](https://creativecommons.org/licenses/by-sa/3.0/), so that is the licence treated as
governing the source data. The dataset's [Zenodo record](https://zenodo.org/records/3887306) is tagged CC BY 4.0,
which is more permissive; the stricter repository licence is followed here. **No raw data is committed**; it is
downloaded from the source. The live demo publishes rounded excerpts of the 36 sampled buildings (three weeks of
readings with forecasts, fault and alert summaries for the test quarter, and a 150-day sample file from one office
building), shared as an adaptation under
[CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), which 3.0 allows.

Not everything here is MIT:

| Files | Licence |
|---|---|
| Code, tests, configuration | [MIT](../LICENSE) |
| [`static/fonts/`](../src/chillerwatch/static/fonts/) (Barlow, latin subset from [Fontsource](https://fontsource.org)) | [SIL Open Font License 1.1](../src/chillerwatch/static/fonts/OFL.txt) |
| [`src/chillerwatch/artifacts/`](../src/chillerwatch/artifacts/) (model, calibration, metrics), the live demo's `snapshot.json`, `whatif.json` and `sample.csv`, [`docs/dashboard.png`](dashboard.png), [`docs/try-rule.png`](try-rule.png), [`docs/demo.mp4`](demo.mp4) | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), derived from BDG2 ([notice](../src/chillerwatch/artifacts/NOTICE.md)) |
