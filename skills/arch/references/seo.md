# Delivered experience: SEO

Judge what a crawler receives for each page the diff changes or adds. A finding names the signal and cites `file:line`.

| Look for | Why | Fix |
|---|---|---|
| page without a `<title>` or meta description, or one copied from another page | duplicate or rewritten snippets | one per page, from that page's content |
| missing canonical, or one pointing at another URL, language or environment | the page is dropped from the index | self-referencing absolute canonical |
| hreflang set without the page itself or a return link from each alternate | the whole set is ignored | complete reciprocal set, valid codes, `x-default` |
| no `h1`, several, or one that does not name the page | topic is unclear | one descriptive `h1` |
| structured data that does not parse, misses required properties, or states what the page does not show | no rich result, or a manual action | valid JSON-LD matching the visible content |
| `noindex`, `nofollow` or a robots `Disallow` reaching production; staging hosts in URLs | pages vanish | gate by environment, default to indexable in production only |
| internal link to a removed or renamed route; a moved URL without a redirect | broken crawl path, lost ranking | fix the link, add a permanent redirect |
| indexable content or links that exist only after client script; clickable `div` as navigation | not seen, or seen late | server render or prerender, real `<a href>` |
| new indexable route absent from the sitemap, or a removed one still in it | slow discovery, soft 404s | update the sitemap with the route |
| a not-found or error page answering 200 | soft 404 | the real status code |
