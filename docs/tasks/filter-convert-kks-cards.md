# Filter & Convert KKS Cards

- Functions similarly to [FlYiNGPoTAToChiP's KK_SunshineCardFilter](https://github.com/FlYiNGPoTAToChiP/KK_SunshineCardFilter).
- **Input Paths** is a list; each row is a **folder**, a **single PNG file**, or a **ZIP / RAR / 7z archive** (add them with **Add folders…** / **Add files…**; the file picker offers PNG, ZIP, RAR and 7z).
  - A folder is scanned recursively, and its archives are extracted (see **Extract Archives** below).
  - A single file is processed as it is, and only that file — the other files in its folder are left alone. Cards sorted by **Move** go into `_KK_card_/` / `_KKS_card_/` next to it, and a converted copy is saved beside it. A single PNG is never extracted from anything.
  - An archive row is extracted next to itself into a folder named after it (the same rule as the archives found inside folders), and that folder is then scanned like a listed folder — archives nested inside it are extracted too. Cards sorted by **Move** go into `_KK_card_/` / `_KKS_card_/` inside that extraction folder. It needs **Extract Archives** to be on (otherwise it is skipped with a warning); an archive whose extraction folder already exists is not extracted again, and a `.zip` that is really a mod (it has a `manifest.xml`) is skipped. An archive that lies inside a listed folder is handled by that folder's scan.
  - Every path is checked before anything runs, so a missing path stops the task before any file is moved or deleted. A file that lies inside a listed folder is handled by that folder's scan, and a path listed twice is processed once.
  - CLI: `--input` may be repeated (`-i D:\cards -i D:\one.png -i D:\pack.7z`).
- For each folder or file in the list, the task scans for PNG **character cards** and **Studio scenes**, then:
  - **Convert KKS → KK** _(Auto by default)_: produces a KK-compatible copy of each **KKS** (Koikatsu Sunshine) character card **and scene**, saved next to its original as `KKS2KK_<name>.png`. The copy is then treated as a KK file by **KK/KKSP Cards** below (not by **KKS Cards**).
    - **Character cards** get a header patch so KK accepts them.
    - **Scenes** are fully transcoded to the KK scene layout (ported from [KoikatsuSceneConverter](https://github.com/maguro-alternative/KoikatsuSceneConverter)): the scene version is rewritten to `1.0.4.2`; KKS-only fields (item `animePattern`, scene `shaderType` / `SkyInfo`) are removed; embedded KKS characters are down-converted; the background path is reduced to a file name; and KKSPE Timeline entries are renamed to KKPE so KK keeps them.
    - **Text objects are removed** from converted scenes because KK has no equivalent (a warning with the count is logged). Sky and shader settings can't carry over either. Keep your original KKS scenes — loading a converted scene back into KKS can lose data.
  - **KK/KKSP Cards** _(Auto by default)_: what to do with every **KK / KKSP** card found — including any KKS card or scene just converted above. **Keep** leaves them where they are; **Move** moves them into `_KK_card_/`; **Delete** sends them to the Recycle Bin.
  - **KKS Cards** _(Auto by default)_: the same three choices, applied to the original **KKS** cards and scenes (never to their converted copies — those are covered by **KK/KKSP Cards**).
  - Scenes are identified by their scene version (KKS = `1.1.0.0` or newer), not by card markers. Scenes already in KK format are left alone regardless of the actions above.
- **Auto** is the default of **Convert** and of both card actions. It follows the [Game Type](../getting-started/game-type.md):

  | Option        | Koikatsu / Koikatsu Party                                  | Koikatsu Sunshine                              |
  | ------------- | ---------------------------------------------------------- | ---------------------------------------------- |
  | Convert       | KKS cards that have no KK copy, and every KKS scene        | Nothing                                        |
  | KK/KKSP Cards | Keep                                                       | Recycle Bin for cards that have a KKS copy     |
  | KKS Cards     | Recycle Bin (anything that failed to convert is kept)      | Keep                                           |

  - A **copy** is the same character saved by the other game: same names, sex, personality, blood type, birthday, face sliders and hair colours, and every outfit of one card is also on the other. File names and cover images are ignored. A card edited in one game only is treated as a different card.
  - Copies are looked for across everything in **Input Paths** (including archives extracted in this run) and in the `_KK_card_/` / `_KKS_card_/` folders under them. The game folder is not searched.
  - With **KKS Cards** set to **Delete** (not Auto), Auto on **KK/KKSP Cards** keeps a card whose only KKS copy is being deleted.
  - With **Convert** off, Auto on **KKS Cards** in Koikatsu still deletes KKS cards that have no KK copy.
- **Optional:** **Extract Archives** _(on by default)_: extracts ZIP / RAR / 7z archives before filtering — if **Convert KKS → KK** is off and both actions are left at **Keep**, the task only extracts archives (it doesn't scan the PNGs at all), so it's also useful purely as an archive-extraction step.
- **Archive Password** _(`Skip` by default)_: `Skip` ignores password-protected archives; `Request Password` prompts you for one when an archive needs it.
- An archive whose extraction folder (named after the archive, next to it) already exists is not extracted again.
- Has a separate archive password setting from Install Contents.
