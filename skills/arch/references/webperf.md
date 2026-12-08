# Delivered experience: web performance and layout stability

Judge what the user's browser receives, from the diff. A finding names the metric it moves and cites `file:line`.
Targets at the 75th percentile: LCP <= 2.5 s, INP <= 200 ms, CLS <= 0.1.

## webperf (LCP, INP, bytes)

| Look for | Why | Fix |
|---|---|---|
| the hero or largest image is `loading="lazy"` or discovered late (CSS background, set by script) | delays LCP | eager, `fetchpriority="high"`, in the HTML or preloaded |
| a font or image needed for first paint without preload or preconnect | extra round trip before paint | `<link rel="preload">` for that one asset only |
| script in `<head>` without `defer`, `async` or `type="module"`; large or `@import` CSS | blocks rendering | defer, split, inline the critical rules |
| a new dependency, or a whole-library import for one function | parse and execute cost on every visit | per-function import, a platform API, or lazy `import()` |
| a route or heavy widget added to the main bundle | everyone pays for what few open | code-split at the route or on interaction |
| work over 50 ms in an input, scroll or keydown handler; layout read after write in a loop | INP | yield, debounce, move to a worker, batch reads before writes |
| a whole page hydrated for a few interactive parts; large serialized state in the HTML | main thread busy before the first input | render static, hydrate islands, send only what is read |
| images served larger than shown, no `srcset` or `sizes`, PNG or JPEG where WebP or AVIF fits, uncompressed assets | bytes | resize, modern format, compression |
| static assets without a content hash and long `Cache-Control`; HTML cached hard | repeat visits refetch, or stale pages | hash + `immutable`; HTML revalidates |

## cls (layout stability)

| Look for | Why | Fix |
|---|---|---|
| `img`, `video`, `iframe` or ad slot without `width` and `height` or `aspect-ratio` | space appears when it loads | set the intrinsic size or the ratio |
| banner, consent bar, ad or notice injected above existing content | pushes the page down | reserve the space, or overlay it |
| web font without `font-display` and a size-adjusted fallback | text reflows on swap | `font-display` plus `size-adjust` and metric overrides |
| animation or transition of `top`, `left`, `width`, `height` or `margin` | relayout every frame | `transform` and `opacity` |
| skeleton or placeholder sized differently from the content that replaces it | shift on arrival | same box, `min-height` from the real component |
| content fetched on the client and inserted above what the user is reading | shift without input | render on the server, or reserve the box |
