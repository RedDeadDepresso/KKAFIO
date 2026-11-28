# Extract Characters from Scenes

- Saves the characters inside Studio scenes as ordinary character cards. The card picture is the character's face thumbnail.
- **Scene Files** — the scene PNGs to read. Scenes that can't be read are logged and skipped; the rest still run.
- **Extract Characters** — which characters to save: **Female** _(on by default)_ and/or **Male**. At least one must be ticked.
- **Custom Chara Directory** — where the cards are saved. Blank by default, which means the game's chara folders: females go to `UserData/chara/female` and males to `UserData/chara/male`. If you set a folder, every extracted card goes into it (pointing it at `UserData/chara` itself counts as blank).
- Cards are named `<character name>_<scene name>.png`; if that file already exists, a `_1`, `_2`, … suffix is added instead of overwriting it.

Command line: `kkafio_cli extract-chara-from-scenes SCENE... [--female/--no-female] [--male/--no-male] [--chara-dir DIR]`.

In the Explorer context menu it appears when you right-click scene PNGs (select several at once to extract them in one run).

The same extraction is also built into [Organize Library](organize-library.md): scenes marked to extract in its Scene tab are handed to this task when the library closes.
