# Google Photos shared-album widget for Tesserae

Photo carousel from a [Google Photos album shared by link](https://support.google.com/photos/answer/6131416), rendered full-bleed onto an e-ink panel. For [Tesserae](https://github.com/dmellok/tesserae), the e-ink dashboard companion.

## How it works

1. Open the album in Google Photos (web or app).
2. Tap **Share**, then **Create link**.
3. Paste the link (`https://photos.app.goo.gl/…` or `https://photos.google.com/share/…`) into the widget's cell options.

To mix several albums in one cell, paste one link per line in **Shared albums** (commas or spaces also work). The cell draws from all their photos together, a photo shared into two albums counts once, and every photo is equally likely whatever the album sizes. Sequential goes through the albums in the order listed, the caption names the photo's own album, and an album that fails to load is skipped while the others keep showing. A cell takes at most 10 albums. An album that loaded before keeps showing from its last copy when Google can't be reached; a link that has never loaded is left out, is tried again after five minutes rather than on every render, and is counted in the widget's data as `albums_skipped` (with `albums_skipped_reason`).

No Google account connection and no API key needed. The widget reads the public share page directly — the page embeds every photo's image URL, dimensions and capture date. Per cell you can filter by orientation, rotate randomly or sequentially, and pick fit / fill / stretch / blurred-letterbox scaling with an optional date + album-name overlay and a sequence indicator.

The caption is made of parts, each with its own switch under **Caption**: **Date**, **Location** and **Album name**. **Date format** is your language's own (such as 14 Jul 2026, following the server's language), written out with the full month name, or year-month-day. **Caption corner** puts the caption in any of the four corners, with the position in the album beside it, and **Caption size** is small, medium or large.

**Location** (off by default) adds the place the photo was taken, such as a suburb or town. It shows only when the album's owner has **Share photo locations** on in the album's sharing settings and the photo has a location; Google does not share estimated locations. The album page does not carry places, so the widget asks Google about one photo at a time, only the photo being shown, which adds about half a second the first time a photo comes up. The answer is kept, so each photo is asked about once; a photo with no place is asked about again after a day.

Orientation defaults to "Any". With "Auto", when the dashboard is on both portrait and landscape frames, each frame gets photos the shape of the cell on that frame (plus square ones), and otherwise any photo shows. "Match the frame" always does this. If an album has no photo of that shape, the whole album is used. On the Lineups page each frame lists only the photos it is shown. Auto needs a Tesserae server newer than 0.514.0; on 0.514.0 and older it behaves as Any.

The "Split view" orientation draws from the whole album: a portrait photo in a landscape cell (or a landscape photo in a tall cell) is shown with a second photo of the same shape, side by side or stacked; any other draw is shown alone. Each photo is equally likely to be drawn, so the odds follow the album's portrait/landscape mix. "Gap between pair" (pixels, 0 to 100) and "Divider colour" style the seam. Pairs apply to random selection only; sequential shows one photo. Split view shows no caption or sequence overlay.

Each photo is requested from Google just big enough to cover the cell it is drawn in, so a 4K screen gets a 4K photo and an 800 x 480 e-paper tag about 800 px; a photo smaller than the cell is not enlarged.

The page gets each photo from the widget's own route (`/plugins/picture_google_album/photo/…`), not from Google directly. The server fetches it with up to three tries, since Google now and then fails a request for no reason, and keeps it for an hour so a re-render doesn't fetch again.

On the Lineups page the album's photos (all albums' photos, each once) are listed with a small preview each and a real count, the arrows step through them, and Show chosen pins one (the `pinned_asset` option: that photo is shown instead of rotating, and the sequential position is left alone). The list follows the cell's orientation and video options and is read from the cached album, so it is quick; an album not yet cached is loaded for at most four seconds. The widget declares `"lineups": {"pin_option": "pinned_asset", "noun": "photos", "draw": true}`.

Note: this relies on the share page's markup, which Google could change; the parser has a fallback pattern but may need updating if that happens.

## Install

Settings → Widgets → Browse community widgets → Install.

## Folders shipped

- `picture_google_album`

## License

AGPL-3.0-or-later. See [LICENSE](LICENSE).
