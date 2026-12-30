# Changelog

## Unreleased

### Added

- **New tasks:**
  - **Organize Library**: sort scenes, characters and outfits by hand, with a mod dependencies sidebar, To Archive / To Delete / To Extract lists and keyboard navigation.
  - **Download Missing Mods**, **Delete Unused Mods** and **Export Mods**.
  - **Group Scenes** (by author) and **Group Coordinates** (by character).
  - **Review Similar Cards**: find duplicate or similar scenes, characters and outfits.
  - **Extract Characters from Scenes**, **Compress Card Textures** and **Export Favorite Authors**.
- **Download Content** sources: pixiv, pawchive.pw, gofile.io, catbox.moe, mega.nz and Google Drive, including supported links found in pixiv descriptions and pawchive posts. Mega, Drive and Gofile downloads resume, and a report is written for each run.
- **Group / Rename Characters**: character index hints (with VTubers and hair colours), local resolving, prompt and character index language options, a key cache and an option to open the LLM website.
- **Filter & Convert KKS Cards** can convert Studio scenes.
- **Uninstall Content** can keep mods that other cards still use.
- Translations for Japanese, Korean, Simplified and Traditional Chinese and Russian, including native dialogs.

### Changed

- **Renamed** (set saved settings again and re-register the context menu):
  - **Download / Install / Uninstall Contents** → **… Content**
  - **Filter Duplicate Contents** → **Delete Duplicate Content**
  - **Archive / Delete Characters** → **Archive / Delete Cards**, now also for scenes and coordinates
  - **Ungroup Characters** → **Ungroup Cards**
  - **Filter & Convert KKS Characters** → **Filter & Convert KKS Cards**
- **Input Paths** lists replace single input folders in several tasks. Old values are not carried over.
- **Install Content** renames conflicting files by default and skips identical ones. **Uninstall Content** only deletes identical files.
- **Delete Duplicate Content** scans by content type and keeps the oldest file by default.
- Login sessions and indices moved to `%APPDATA%/KKAFIO/sessions/` and `indices/`. Sign in again; old files can be deleted.
- Presets are now **Install New Content**, **Organize Installed Content**, **Export Installed Content** and **Context Menu Setup**.
- Faster repeat scans through better caching.

### Fixed

- Auto-update and koikatsucards.com downloads work again.

### Removed

- **Delete Duplicate Content**: fuzzy matching, the **Duplicate Action** option and the **None** and file size keep strategies.