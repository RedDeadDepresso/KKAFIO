# Export Favorite Authors

- Exports the authors you follow on **pixiv** and the creators you favorited on **pawchive.pw** as one JSON file of profile links.
- Drop that file into [kk-authors](https://reddeaddepresso.github.io/kk-authors/): it matches the links against its own list of authors and marks the ones it finds as favorites.
- **Favorites Output Folder** defaults to `C:/KKAFIO/Favorite Authors`. The file is called `kkafio_favorite_authors.json` and is overwritten on every run.
- **Sources** — **Pixiv (followed users)** and **Pawchive (favorite creators)**, both on by default. Untick one to leave that site out.
- **Private Pixiv Follows** _(on by default)_ — also exports the users you follow privately on pixiv, not just the public ones. Only used when Pixiv is selected.

## Logins

Both lists are private, so each site needs the login cookie Download Content already uses — the **same stored session**, so if you have downloaded from pixiv or pawchive before there is nothing to enter.

- **pixiv** — the `PHPSESSID` cookie. Asked for with the same dialog as in [Download Content](download-content.md) and stored in `%APPDATA%/KKAFIO/sessions/pixiv.json` (the `PIXIV_PHPSESSID` environment variable also works). The number in front of the `_` in the cookie is your pixiv user id, which is how your follow list is found. A stored cookie is checked against pixiv and asked for again when it has expired.
- **pawchive** — the `session` cookie, stored in `%APPDATA%/KKAFIO/sessions/pawchive.json` (the `PAWCHIVE_SESSION` environment variable also works). It is checked against pawchive.pw first and asked for again when it has expired.

Unlike Download Content, cancelling a dialog does not mean "continue without a login": that site is skipped with an error and the other one is still exported. If no site can be read, no file is written.

## The file

```json
{
  "format": "kkafio-favorite-authors",
  "version": 1,
  "exported": "2026-11-28T12:00:00+00:00",
  "pixiv": ["https://www.pixiv.net/users/85712366"],
  "pawchive": ["https://pawchive.pw/patreon/user/58585170"]
}
```

A site that could not be read (or was left out) has an empty list. Importing into kk-authors only ever adds favorites, so an export that is missing a site never removes anything there.
