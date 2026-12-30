# Basecoat (vendored)

- Package: `basecoat-css` 1.5.2 (MIT)
- Files: `basecoat-vega.cdn.min.css` (Vega style bundle, built with Tailwind CSS 4.3.5), `all.min.js` (Basecoat runtime + native JS components, no external JS dependencies), `LICENSE.md`
- Source: https://github.com/hunvreus/basecoat / https://basecoatui.com / npm `https://registry.npmjs.org/basecoat-css/-/basecoat-css-1.5.2.tgz`
- SHA-256:
  - `basecoat-vega.cdn.min.css`: `9a833021fbf975c646535497515c0eb5d20fb0fefd957c7bd99720017a967cac`
  - `all.min.js`: `d994b6b3de8e737516dad6f15ae963f5e86bb11f45c7885e7a4bd3dc3c7cf921`
  - `LICENSE.md`: `160a6cea26ff1931297957499ab739e94c4bc79ecea18b490c9f533fa76ace78`
- Loaded by `templates/base.html` and `templates/base_public.html`: Basecoat CSS before `static/app.css`; Basecoat JS (`defer`) before `static/app.js`.
- License: MIT (see `LICENSE.md`). No second component library is used.
