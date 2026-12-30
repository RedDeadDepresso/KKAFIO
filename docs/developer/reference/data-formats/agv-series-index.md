# AGV series index

Published by [agv-scraper](https://github.com/RedDeadDepresso/agv-scraper) and cached as `indices/agv_series.json` (refreshed like every [downloaded index](index.md#downloaded-indices)).

It is the [AGV character index](agv-index.md) without the characters: `{"version", "langs", "series", "scores", "aliases"}` (format version 1), about a tenth of its size. The library dialog's Character tab downloads it, when *Character Index Language* is not `no`, to suggest series folders (`kkafio.indices.agv_series.suggest_series`).

- `langs` names the language of each position of a `series` entry (`["en_us", "ja_jp", "zh_cn", "zh_tw"]`); a title missing in a language is `""`.
- `scores` has one integer per `series` entry: its popularity, the summed `collects` of its characters in agv.json (the same number the character index's own suggestions used). A gacha game, which has no characters in agv.json, gets the highest score of all. The key may be missing (older files): every series then counts as 0.
- `aliases` maps every normalised title and alias (`text.norm`) to its index in `series`.
- The series of the [gacha games](gacha-index.md) (the scraper's `config/series.json`) are appended after the anime / visual novel / JRPG ones; where a name is shared, the gacha game owns the alias.

A suggestion list is ordered by prefix match first, then `scores` (highest first), then the shorter title, then the order of the index.
