# XDJ-XZ features: what recordstick can do in the browser

Reviewed 12 Dec 2026 against the XDJ-XZ Operating Instructions (deck section p.32, jog display p.36, browse
section p.66, mixer and effects p.92, operation p.111–127).

**What the app is for.** recordstick is for preparing a stick and checking what's on it before a gig, not for
playing a gig from a laptop. So the test for each feature is: does it help a DJ find, hear, compare or fix tracks
before they play them on the real unit? Features that only matter live (scratching, effects, the microphone) stay out.

**What the browser can do.** Today each deck is an HTML `<audio>` element. That handles play, pause, seek,
speed (`playbackRate`) and keeping the pitch while changing speed (`preservesPitch`). Routing both decks through
the Web Audio API adds volume, crossfade, EQ and filters. What `<audio>` can't do well is sample-accurate
looping, reverse or slip. Those need the track decoded into memory, about 120 MB for a six-minute track.

## Already in the app

| XDJ-XZ | recordstick |
|---|---|
| Browse: categories, SEARCH, TAG LIST, INFO, MENU (sort), TRACK FILTER, BACK, LOAD 1/2 | Yes, laid out as on the unit |
| Playback display: title, REMAIN time, key, BPM, overall and zoomed waveforms (blue/RGB), beat grid, bar.beat, hot cue and memory cue marks | Yes |
| Needle search (touch the overall waveform while paused) | Yes |
| PLAY/PAUSE and CUE (back to cue, hold to preview, set cue while paused), park on the first memory cue when loading | Yes (new) |
| Hot cue call | Click a hot cue mark on the overall waveform |
| Playing history (tracks marked as played this session) | Shown in the list; no HISTORY category |

## Decision

### 1. Build next: small, fits the current player, helps checking tracks

| Feature | Manual | What it does here | Effort |
|---|---|---|---|
| Hot cue pads A–H | Performance Pads, HOT CUE (p.32) | A row of 8 lit pads per deck; press to jump to that hot cue and play | Small |
| CUE/LOOP CALL ◀ ▶ | p.32 #14 | Step to the previous or next memory cue | Small |
| TRACK SEARCH ⏮ ⏭ | p.32 #10 | Previous or next track in the list the track was loaded from | Small |
| SEARCH ◀◀ ▶▶ | p.32 #11 | Hold to scan back or forward | Small |
| TEMPO slider, range (±6/10/16/WIDE), TEMPO RESET, MASTER TEMPO | p.32 #22–24, #30 | Speed with or without key change; speed shown on the deck display as on the unit | Small |
| TIME MODE | Browse section #2 | Switch elapsed and remaining time | Tiny |
| Auto play mode | p.120 | Play the next track in the list when one ends: listen through a playlist | Small |
| HISTORY category | Browse | The stick's saved play histories, plus this session's | Small (needs reading the history table from export.pdb) |

### 2. Build after that: medium, makes it possible to try a transition before the gig

| Feature | Manual | What it does here | Effort |
|---|---|---|---|
| SYNC and MASTER | p.32 #20–21 | Match the tempo of the other deck, then line up the beats using both beat grids | Medium |
| BEAT JUMP | Performance Pads | Jump 1–32 beats on the beat grid | Small once tempo is in |
| BEAT LOOP, LOOP IN/OUT, RELOOP/EXIT, QUANTIZE | p.32 #1–3, #26 | Loops snapped to the beat grid. Clean, gap-free loops need the decoded-audio player | Medium, and needs the player change |
| Two-channel mixer: channel faders, crossfader, 3-band EQ, TRIM, filter (one COLOR knob) | Mixer p.94–96 | Hear two tracks together and blend them | Medium |
| Headphone CUE | Mixer #18, HEADPHONES MIX | Send a deck to a second audio output (Chrome can pick the output device). Only useful with a two-output interface | Medium |

### 3. Writes to the stick: highest value, biggest job

| Feature | Manual | What it does here | Effort |
|---|---|---|---|
| MEMORY / DELETE, saving hot cues | p.32 #15–16, HOT CUE | Save memory cues and hot cues set in the browser back to the stick so the XDJ-XZ shows them. Your stick has 15,569 tracks without cues. | Large: write cue sections into the ANLZ files (and exportLibrary.db for newer players), with the same back-up, preview and confirm steps as playlist changes |

### 4. Leave out

| Feature | Why |
|---|---|
| Jog wheel scratching, VINYL mode, JOG ADJUST, VINYL SPEED ADJUST | Performance only; a mouse can't do it well |
| SLIP, SLIP LOOP, REV | Performance only, and need the decoded-audio player |
| BEAT FX, SOUND COLOR FX, X-PAD, TAP | Live performance effects; nothing to prepare |
| Microphone, TALK OVER, feedback reducer, AUX, booth output | Hardware inputs and outputs |
| LINK, PRO DJ LINK, rekordbox (LINK Export), DJ software mode | Need the unit and a network |
| USB 1/2 (two sticks at once) | One stick at a time is enough for preparation; could revisit |
| Settings: language, touch calibration, brightness, auto standby, color set | Hardware settings |
| AUTO CUE (skip silence at the start) | Parking on the first memory cue covers most of it; revisit if asked |

## Where the new controls go

Following the unit: hot cue pads, CUE/LOOP CALL and TRACK SEARCH in a row under each deck's half of the screen;
the TEMPO slider at the outside edge of each deck; SYNC and MASTER beside the tempo. The mixer, if built, as a
narrow strip between the two decks.
