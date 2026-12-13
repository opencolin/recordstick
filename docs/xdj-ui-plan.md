# Plan: make the app's stick screens work like an XDJ-XZ

Goal: a DJ who knows the XDJ-XZ should feel at home browsing their stick in the app. We copy the layout, the
navigation and the behaviour of the player's screens. We do not copy Pioneer's logo, name, artwork or icon
drawings: our icons, our name, our colours where theirs are brand marks.

Sources (from research, 12 Dec 2026): the XDJ-XZ Operating Instructions (docs.pioneerdj.com/manuals/XDJ_XZ_DRI1630B_manual/,
pages 66–127 and the screenshots on pp. 69, 75, 90), Digital DJ Tips' review, Bonedo's review. Colours below are
read off the manual's screenshots, not stated values.

## What the player shows

| Screen | On the player | In the app |
|---|---|---|
| **Browse** | Black screen, ~8 rows; breadcrumb header like `[PLAYLIST]`; thin artwork strip on the left; ♪ title; one user-chosen column on the right (artist, BPM, key, time…); cursor row is a light bar with black text; played tracks turn green; the bottom third keeps a small two-deck strip | Same: a 5:3 "screen" (~800×480 scaled), 8 rows, header breadcrumb, a right column the DJ can switch (Artist/BPM/Key/Time/Rating) with a small menu, light cursor bar, green for tracks played this session, deck strip underneath |
| **Top level** | The categories exported from rekordbox: PLAYLIST, TRACK, ARTIST, ALBUM, GENRE, KEY, BPM, HISTORY, SEARCH, FOLDER; BACK at the top shows a media summary (space used, track and playlist counts) | Same categories built from export.pdb; BACK at the top shows the stick summary card |
| **Navigation** | Rotary selector moves the cursor, press to enter; BACK goes up, hold BACK for the top; pressing a track opens LOAD TO DECK 1 / 2, CUE/LOOP LIST, CANCEL | Click or tap a row to enter; arrow keys move the cursor, Enter enters, Backspace/Esc goes back, Shift+Backspace goes to the top; on a track: Load to deck 1 / 2, Cue list, Cancel |
| **Jump** | Hold the selector: Letter Jump (big first letter, step A–Z) on sorted lists, Page Jump otherwise | Typing a letter jumps; an A–Z rail on the right of long lists |
| **Sort** | MENU on a track list opens sort items | A sort menu on the header (title, artist, BPM, key, time) |
| **Track filter** | Filter by BPM, key, tags, rating, colour; [MASTER DECK] takes the master's BPM and key | A filter chip row: BPM range, key (and "matches deck"), rating |
| **Search** | On-screen QWERTY, list narrows as you type | A search row at the top of the browse list (the computer keyboard; no on-screen keyboard needed) |
| **Tag list** | Up to 100 tagged tracks; tag icon on the row; can turn into a playlist | A tag button on each track row, a TAG LIST category, "Save as playlist" (goes through the normal approve-and-backup write) |
| **Info** | Two deck tabs; a light panel with title, artist, album, time, BPM, key, 5-star rating, colour; artwork on the right; tapping a field jumps to that category | Same panel for the highlighted or loaded track; fields link to the category (same artist, BPM, key) |
| **Deck (playback)** | Two stacked waveforms with playhead; per deck: blue title bar, TRACK nn, REMAIN time, TEMPO %, BPM box, overall waveform with hot cues A–H and memory cues, remaining time flashing near the end | Two decks: our current player becomes deck 1 and deck 2. Title bar, time remaining, BPM and key, overall waveform from the stick's analysis file (PWAV/PWV3 in ANLZ), hot cues A–H and memory cues from the same file; click the waveform to jump (only when paused, like the player's default). No tempo or effects: it's a preview player, not a DJ deck |
| **Shortcut / Utility** | Touch grid; settings lists | Skip for now (not useful in a browser), except a "waveform colour: blue / RGB" toggle |

## How to build it

1. **Screen shell.** A fixed 5:3 dark screen component with header, 8-row list, right column and a bottom deck strip. It scales to the sidebar width and has a full-screen mode (the chat moves aside). Condensed sans-serif with tabular numbers.
2. **Categories.** A Python `browse(category, key)` in web.py that returns rows for PLAYLIST (done), TRACK, ARTIST, ALBUM, GENRE, KEY, BPM and FOLDER from the library already loaded, with one test per category.
3. **Navigation and keys.** The nav stack we have now, plus cursor, keyboard, letter jump, the BACK summary and the track menu.
4. **Two decks.** Two audio elements, Load to deck 1/2, the deck strip, played-track colouring.
5. **Waveforms and cues.** Read the overview waveform and cue points from the ANLZ files we already copy for the cue tools; draw them on a canvas. Blue by default, RGB toggle.
6. **Info panel, sort, filter, search, tag list,** in that order.
7. **Check against the manual's screenshots** side by side at 800×480 and fix spacing, then test on a real stick in Chrome.

Steps 1–4 make it feel like the player; 5 is the biggest piece of work; 6 is polish.

## Unknowns

- No source gives the screen resolution, exact colours or font; we match the screenshots by eye.
- The player's default top-level order isn't documented; we use PLAYLIST, TRACK, ARTIST, ALBUM, GENRE, KEY, BPM, FOLDER, SEARCH.
- Chrome can't play AIFF; those tracks show in the list but say so when loaded.
