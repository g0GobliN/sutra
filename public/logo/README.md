# SUTRA logo assets

The logo is the SUTRA block mark: a white notched block (`28 × 30` units) with a
detached square at the top right (`8 × 8` units), centred on an ink-black
(`#07080d`) tile. The complete mark occupies a `31 × 33` unit box.

| File | Image | Use |
| --- | --- | --- |
| [sutra-logo.png](sutra-logo.png) | 512 × 512 RGB, opaque `#07080d` tile | Canonical tile; same asset as the website favicon |
| [sutra-logo-v2.png](sutra-logo-v2.png) | 1024 × 1024 RGB, opaque `#07080d` tile | Crisp README and PyPI image, referenced from the root README |
| [sutra-logo.svg](sutra-logo.svg) | vector master, 512 × 512 viewBox | Source for raster variants |

SHA-256:

```text
6073c54ef22fd163c3c880e57447abcabec31bc51cc67d495e97830923605b3d  sutra-logo.png
9831d3b88f3b4f61aa4c09484b29920e1db72e5ffbe8bf2b1a3fb5f29f178574  sutra-logo-v2.png
c848665df96605caecc6d14e624a1f45f3c2ce149c1119a5d2abd10e0c32a22a  sutra-logo.svg
```

## Usage

- PyPI has no separate project-icon upload; the project page image comes from
  the README long description. The image URL must be an absolute HTTPS URL.
- PyPI's image proxy and GitHub cache images by URL. When the artwork changes,
  add a new filename and point `README.md` at it instead of overwriting the
  existing asset, or the released page keeps showing the cached old image.
- Use the white mark on `#07080d` or dark grounds and the `#07080d` mark on
  light grounds. The opaque tile is the placement that reads on both light and
  dark page backgrounds.
- Keep clear space around the mark, do not stretch, rotate, outline or recolour
  it.

## Provenance

`sutra-logo.svg` and `sutra-logo.png` come from the final SUTRA logo artwork
converted to clean axis-aligned vector geometry; the block mark and `#07080d`
ink match the brand assets used on the website. `sutra-logo-v2.png` is rendered
from the same geometry at an integer pixel scale so its edges stay sharp at
1024 × 1024.
