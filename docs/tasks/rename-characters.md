# Rename Characters

- Translates character card names to English using an LLM. Works on KK, KKSP, and KKS character cards; a KKS card stays a KKS card when its metadata is updated.
- Workflow:
  1. Optionally set a **Custom Chara Directory** (blank = the game's female and male chara folders) and enable **Rename Characters**.
  2. Click **Start** — KKAFIO scans all PNG cards (recursively), builds a JSON mapping `{character_key: {lastname, firstname, nickname}}`, and opens a dialog showing the combined prompt + JSON.
  3. Click **Copy** in the dialog, paste into your LLM of choice. The LLM fills in the English name for each key.
  4. Copy the LLM's reply, click **Paste** in the same dialog — KKAFIO immediately writes the translated names into each card's internal metadata and/or renames the file, depending on the options below.
- **Update card metadata** (off by default): writes the translated names into the card file.
- **Rename PNG files** (on by default): also renames the file on disk to `Lastname_Firstname.png`. Files in subfolders stay in their subfolder.
- **Skip already renamed** (on by default): skips cards whose name is already in the local cache.
- Results are cached in `kkafio_rename_cache.json` inside each chara folder and reused across runs. This translation cache is always used.
- **Use Cache** _(on by default)_ — a separate cache of each card's identity fields, `kkafio_chara_info_cache.json` (shared with Group Characters), so unchanged cards aren't re-parsed on every run; with *Rename PNG files* only, no card needs to be parsed at all once the cache is warm. It follows the changes Rename makes: a renamed card's entry moves to its new file name, and a card whose metadata was rewritten gets its new fields. Saved when the run ends. Turn it off to read every card.
- **Prompt Language** _(`detect` by default; CLI: `--prompt-language`)_ — which prompt is sent to the LLM. `detect` sends the built-in prompt for the **Character Index Language** (English when that is `no`). A language (`en_us`, `zh_cn`, `zh_tw`, `ja_jp`, `ko_kr`, `ru_ru`) sends the built-in prompt for that language, which asks for names in it. `custom` sends the **Custom Prompt** text, which is ignored otherwise.
- **Character Index Language** _(`en_us` by default; CLI: `--chara-index-language`)_ — the language of the series titles and names taken from the character indexes. `no` turns the indexes off.
- **Method** _(both on by default)_
  - **Resolve locally** _(needs **Character Index Language** other than `no`)_ — takes the name from the character indexes, without the LLM, when they name exactly one character for a card, or one of several with the card's own birth month and day (or, failing that, the only one whose hair colour fits). The nickname is set to the first name. Names are in the character index language where the index has them, otherwise in a fallback language. If cards sharing a name turn out to be different characters, they aren't resolved locally. With **LLM** off, unresolved cards are left unchanged. CLI: `--resolve-locally` / `--no-resolve-locally`.
  - **LLM** — asks through the Copy/Paste dialog. With **Resolve locally** also on, only the unresolved characters are sent. CLI: `--llm` / `--no-llm`.
- **Open LLM Website** _(on by default)_ and **LLM Website URL** _(`https://claude.ai/` by default)_ — open the LLM website in your browser right before the Copy/Paste dialog appears; same as in Group Characters (see above).
- The prompt is fully editable in the settings panel.
- **Recommended LLMs:** same as Group Characters (see above).
- **Warning:** Group Characters uses card metadata to extract character names. It is recommended to use **Rename Characters after Group Characters if Update card metadata is turned on**, as LLMs might not recognize the characters by their translated names.
- **Warning:** It is possible to modify the prompt to allow for transliteration, rather than limiting it to just the character's English name. However, the transliteration of Chinese characters can differ significantly from that of English characters. Transliterating Japanese characters tends to yield better results, although there may be exceptions.
