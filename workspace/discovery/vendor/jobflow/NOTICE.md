# Vendored JobFlow browser collectors

These files are copied from [lvzaixian/jobflow](https://github.com/lvzaixian/jobflow)
at commit `a1c6775acbe2cfcaf1cc0c6eecdb8b698cc27c36` and are used under the MIT
license in `LICENSE` (Copyright (c) 2026 lvzaixian).

- `_shared.mjs`: original SHA-256 `cccfd4cd8c3266e5675719c083ea8641436b765afe6bc383cf13508f7e65b4a7`
- `boss_collect.mjs`: original SHA-256 `176ee1c58150cdb59da4cf5042269e9030a8bc9c81ea37e887080dcf981f0636`
- `shixiseng_collect.mjs`: SHA-256 `b6dced389d3f47da998add2c096696a630e01152fe79171d4b4bcb780f5b1ba3` (unchanged)
- `LICENSE`: SHA-256 `126c691a58cd52a7a36d000e7de7ec834dd7102e0e0576b9584da6c146149b80` (unchanged)

## Minimal compatibility change

Two files differ from upstream:

- `_shared.mjs` (patched SHA-256
`98f954ebc85936e39d5a159f64fe77a81b02002b0110debce6ebe05b972f99f1`):
`detectRiskOrAuth` now requires a captcha/risk widget to be within the viewport,
have a non-trivial size, and have no `display:none`/`visibility:hidden`/`opacity:0`
ancestor before treating it as an active challenge. Shixiseng leaves a dormant
Tencent captcha iframe at `y = -1000000` inside an `opacity:0` container; the
upstream single-element visibility check false-positived on it and stopped every
Shixiseng run as `paused_risk`. Visible captcha/risk challenges still trigger
`paused_risk`; no verification or login check was bypassed.
- `boss_collect.mjs` (patched SHA-256
`3a61d51148a1fa623941127fb88a76cfe872ec48ac26b89505cf2fd95da2e7ee`):
`readDetail` now requires a visible matched node to also have non-empty text.
BOSS detail pages render an empty-text visible `/gongsi/` logo link before the
company-name link, which caused the upstream selector to return an empty
`company_name` and JobFlow to reject otherwise valid records. Login walls,
captcha/risk checks and detail extraction fields are unchanged.

The collection scripts, navigation rules, login-wall detection, search, pagination,
detail extraction and output shape are otherwise unchanged.
