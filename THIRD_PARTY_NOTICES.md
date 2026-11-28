# Third-party notices

Jetvo's own code is licensed under the MIT License (see [`LICENSE`](LICENSE)).
The components below are third-party code included in this repository under their own licences. Those licences
apply to those files only.

## React Bits

- Source: https://github.com/DavidHDev/react-bits ([reactbits.dev](https://reactbits.dev))
- Licence: MIT + Commons Clause (see the React Bits repository for the full text)
- Files: [`dashboard/src/components/reactbits/`](dashboard/src/components/reactbits/), copied into this repo with
  [`dashboard/scripts/add-reactbits.mjs`](dashboard/scripts/add-reactbits.mjs). Components used: AnimatedContent, Aurora, CountUp,
  DecryptedText, GradientText, HoldButton, Radar, ShinyText, SplitFlapText, SplitText, SpotlightCard,
  StarBorder, StatusMark.
- The Commons Clause forbids *selling* the components themselves (or a product whose value derives substantially
  from them). Jetvo uses them only for the dashboard's visual styling and is distributed free of charge.

## Runtime dependencies (not vendored)

Installed from their registries at build time, each under its own licence:

- [Flagsmith](https://github.com/Flagsmith/flagsmith): Docker image `flagsmith/flagsmith` and Python SDK `flagsmith`, BSD-3-Clause
- [Toxiproxy](https://github.com/Shopify/toxiproxy): MIT
- Python packages listed in [`pyproject.toml`](pyproject.toml) and npm packages in
  [`dashboard/package.json`](dashboard/package.json)
