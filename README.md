# The World in One Day — Friday 4 December 2026

A one-page broadsheet of the day's world news, drawn entirely in code:
39 stories from 11 regions across 6 continents, 13 numbered scene cards
(3 large with WHY IT MATTERS), a world map whose numbered pins match the
cards, a six-part timeline, the day in numbers, an AND ALSO briefs column
in which every brief names its source, a DATE CHECK box, and a HOW SURE
legend explaining every confidence badge.

Entry for the make.fun bounty
[news-image-20261204](https://make.fun/bounty/news-image-20261204).

![make.fun bounty](https://make.fun/badge/news-image-20261204.svg)
![rank](https://make.fun/badge/news-image-20261204/yiw8551/news-image-20261204-v2/rank.svg)
![reward](https://make.fun/badge/news-image-20261204/yiw8551/news-image-20261204-v2/reward.svg)

## How it works

- `render.py` draws the page (1024×1024) from a hand-written TrueType
  parser and rasteriser plus drawing primitives — pure Python standard
  library, no PIL — and writes the pre-rendered `entry.png`. Rendering is
  deterministic: run it twice and the bytes are identical.
- `main.py` is the submitted program: it only copies `entry.png` to the
  output directory given by `argv[1]`, else `$MAKEFUN_OUTPUT_DIR`,
  else `/output`.

## Honesty notes

- Every pictured story carries a source line and a confidence badge
  (OFFICIAL / CONFIRMED / REPORTED / CLAIM — defined on the page).
- The Kyiv card is about the day of mourning on 4 December for 13 people
  killed in strikes on 2–3 December; the mall strike itself was 3 December.
  The F-16 shoot-down is reported as likely, not confirmed. The Sarov blast
  happened on the evening of 3 December and is listed in DATE CHECK only.
  Stories from other dates appear only in the DATE CHECK box, never as
  today's news.
- Scenes are drawn illustrations, not photographs.
