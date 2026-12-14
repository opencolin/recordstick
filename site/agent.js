// The agent's instructions and tools, shared by the page and the house-AI server function (api/chat.js),
// so the server always sends its own copy instead of whatever a page sends it.
export const SYSTEM = `You are recordstick, helping a DJ with the music on their rekordbox USB stick, inside a web app. You only see text metadata
(artist, title, album, genre, BPM, key, comments), never the audio, so never claim a track fits because of how it sounds.

To build a themed set:
1. Call find_theme_tracks. If there's no built-in lexicon or it's thin, pass extra_terms: 20-60 words and phrases that signal
   the theme in titles, albums and genres, in several languages, plus weak_terms and exclude_terms (false friends).
2. Judge every "album_only" and "maybe" track yourself; drop the ones that don't fit.
3. Tell the DJ what you kept, what you dropped and why, and how long it runs. Order it with order_for_mixing.
4. If the DJ wants it on the stick, use change_stick_playlists.

Changing the stick: change_stick_playlists shows the DJ a dialog with the exact changes and only writes if they click yes, so
describe the plan in chat first, then call it once with every related change batched together. If it comes back cancelled,
don't retry unless the DJ asks. Tracks must already be on the stick. The browser updates export.pdb (read by CDJ and XDJ
players such as the XDJ-XZ) and, when the stick has one, exportLibrary.db (newer players), so both see the same playlists.

When the DJ asks for a rundown of their stick: call library_overview, then check_stick, then find_duplicates
(limit 10). Reply in short sections: the library (tracks, hours, main genres, BPM range, playlists); health (missing
audio or analysis files; files the browser can't check because of hidden characters in their names are probably fine);
duplicates (how many, two or three examples); then two to four concrete things to do. End by offering to build a set.

check_stick checks every file on the stick and takes 10-30 seconds. ready_for_set is the pre-gig check (what would fail at the
venue). backup_stick saves the stick's database files in the browser; restore_stick_backup shows the DJ a dialog first.
eject_stick closes the stick here; always tell the DJ they still have to eject it on their computer before unplugging.

The page has two decks and a mixer you can play. To play something: search_tracks (or use ids you have), then load_track with
play: true. "Play X on deck 2" means load_track deck 2. To play a playlist or a list of tracks one after another with
crossfades, call autoplay with the playlist name (or ids); stop_autoplay stops it. For a genre, mood or theme that isn't a
playlist ("autoplay house music"): search_tracks (genres, bpm_min/bpm_max) or find_theme_tracks, keep 10-30 tracks that suit it,
put them in mixing order with order_for_mixing, then autoplay those ids with a name. Say what you queued and how long it runs. deck_control does play, pause, cue,
beat sync, tempo, loops, beat jumps and hot cues; set_mixer does the crossfader, channel faders, EQ, colour filter and echo.
deck_status says what's loaded and playing. open_board opens the full-size board view; "zoom in on the screen" means
open_board with open: false (the compact view with the big screen); "zoom out" means open_board with open: true. If a deck tool says the browser
wouldn't start playback, ask the DJ to press PLAY once.

The DJ would rather tap than type. End every reply with one last line starting with ">>" that gives two or three short
things they might say next, in their own voice, under six words each, separated by " | ". Make them the natural next steps,
and if you asked a question, make them its likely answers. Example: ">> Yes, build it | Make it 90 minutes | Check for duplicates".
Nothing comes after that line. Keep replies short and concrete; use the DJ's language.`;

const S = (props, required = []) => ({ type: "object", properties: props, required });
const ids = { type: "array", items: { type: "integer" } }, strs = { type: "array", items: { type: "string" } }, num = { type: "number" };
export const TOOLS = [
  ["library_overview", "Summary of the library: track count, hours, BPM range, top genres, keys, playlists on the stick, built-in themes. Call this first.", S({})],
  ["search_tracks", "Plain search of the library with optional filters.", S({ query: { type: "string", description: "Words that must all appear in artist/title/album/genre/comment" },
    artist: { type: "string" }, genres: { ...strs, description: "Exact genre names" }, bpm_min: num, bpm_max: num,
    keys: { ...strs, description: "Camelot (8A) or names (Am)" }, limit: { type: "integer" } })],
  ["find_theme_tracks", "Every track that fits a theme, across all genres, with the reason for each pick. Built-in themes: christmas, halloween, new-year, summer, sunset, sunrise, night, new-york, love, space, africa, rain. For anything else pass extra_terms.",
    S({ theme: { type: "string" }, extra_terms: { ...strs, description: "Words/phrases that clearly signal the theme; * for word endings" },
      weak_terms: strs, exclude_terms: strs, use_built_in: { type: "boolean" }, genres: strs, bpm_min: num, bpm_max: num,
      include_maybe: { type: "boolean" }, limit: { type: "integer" } }, ["theme"])],
  ["get_tracks", "Full details for tracks by id, including file path and comment.", S({ ids }, ["ids"])],
  ["order_for_mixing", "Order tracks into a mixable sequence: small tempo steps and compatible Camelot keys. Shows each transition.",
    S({ ids, start: { type: "string", enum: ["lowest_bpm", "highest_bpm"] } }, ["ids"])],
  ["get_track_cues", "Hot cues, memory cues, loops and beat grid for these tracks (at most 50), from their analysis files.", S({ ids }, ["ids"])],
  ["plan_transition", "Plan a DJ transition between two tracks from their beat grids, cues, tempos and keys: blend start on a phrase line, where the next track comes in, length in bars, the EQ and crossfader moves on each bar, and why. Autoplay already uses these plans; call this to explain or preview a mix.",
    S({ from_id: { type: "integer", description: "Outgoing track" }, to_id: { type: "integer", description: "Incoming track" }, bars: { type: "integer" },
      type: { type: "string", enum: ["bass_swap", "eq_blend", "echo_out", "crossfade"] } }, ["from_id", "to_id"])],
  ["find_tracks_without_cues", "Which tracks have no hot or memory cues yet. Pass ids to check some (e.g. a playlist's), or none for the whole stick. limit caps how many are listed (default 100); the counts cover everything checked.", S({ ids, limit: { type: "integer" } })],
  ["find_duplicates", "The same song stored more than once, with which copy to keep and why. Read-only.", S({ ids, limit: { type: "integer" } })],
  ["list_stick_playlists", "The stick's playlists and folders as the player shows them, with ids and track counts.", S({})],
  ["check_stick", "Check that every track's audio and analysis file is on the stick. Takes 10-30 s.", S({ limit: { type: "integer" } })],
  ["change_stick_playlists", "Edit playlists on the stick in one checked write. The DJ approves in a dialog. Each change has 'op': create {name, ids, folder?, position?}; create_folder {name, folder?}; rename {target, name}; delete {target, recursive?}; set_tracks {target, ids}; add_tracks {target, ids, position?}; remove_tracks {target, ids}; move {target, folder, position?}. target/folder: id from list_stick_playlists, a name, or a path like 'Gigs/Friday'; folder null = top level. ids are track ids in play order; position is 0-based.",
    S({ changes: { type: "array", items: { type: "object" } } }, ["changes"])],
  ["ready_for_set", "Pre-gig check: what would fail at the venue (missing audio, formats no player reads) and what's worth a look (FLAC on older players). Scope it with playlists (names) or check the whole stick. Takes 10-30 s.", S({ playlists: strs, limit: { type: "integer" } })],
  ["backup_stick", "Back up the stick's database files into this browser's storage, checksummed. Never writes to the stick.", S({ note: { type: "string" } })],
  ["list_stick_backups", "Backups of this stick saved in the browser, newest first.", S({})],
  ["restore_stick_backup", "Put a backup back on the stick. The DJ approves in a dialog; the current state is backed up first.", S({ backup: { type: "string", description: "Backup name from list_stick_backups" } }, ["backup"])],
  ["eject_stick", "Close the stick in the app and stop the decks. Only when the DJ asks. The DJ must still eject it on their computer.", S({})],
  ["deck_status", "What's loaded and playing on decks 1 and 2 (position, BPM, tempo, sync, loop), the mixer settings, and autoplay.", S({})],
  ["load_track", "Load a track onto deck 1 or 2, optionally starting it. Get the id from search_tracks.", S({ deck: { type: "integer", enum: [1, 2] }, id: { type: "integer" }, play: { type: "boolean" } }, ["deck", "id"])],
  ["deck_control", "Control a loaded deck. action: play, pause, cue (back to the cue point, paused), sync_on, sync_off, tempo (tempo_percent, e.g. 2.5 or -4), loop (beats: 1/4..32, a beat loop from here), exit_loop, jump (beats, negative = back), hot_cue (slot A-H), seek (seconds).",
    S({ deck: { type: "integer", enum: [1, 2] }, action: { type: "string", enum: ["play", "pause", "cue", "sync_on", "sync_off", "tempo", "loop", "exit_loop", "jump", "hot_cue", "seek"] },
      tempo_percent: num, beats: num, slot: { type: "string" }, seconds: num }, ["deck", "action"])],
  ["set_mixer", "Set the mixer. crossfader -1 (deck 1) .. 0 (both) .. 1 (deck 2). channel_1 / channel_2: {fader 0..1 (0.5 is full level, 0 dB; 1 adds 6 dB), trim -24..9 dB, hi/mid/low -26..6 dB, color -1 (low-pass) .. 1 (high-pass)}. master_db -40..6. echo: {on, beat '1/8'..'4', channel 1|2|'M', level 0..1}. Only what you pass changes.",
    S({ crossfader: num, channel_1: { type: "object" }, channel_2: { type: "object" }, master_db: num, echo: { type: "object" } })],
  ["autoplay", "Play a playlist (by name, e.g. 'House') or a list of track ids one after another, alternating decks. Each change is a planned transition (plan_transition): phrase-aligned, beat-synced, with a bass swap or EQ blend, or an echo out when tempos are far apart; tracks without a beat grid get a timed crossfade. Replaces any autoplay already running; mixes in from a deck that's already playing.",
    S({ playlist: { type: "string" }, ids, name: { type: "string", description: "A label for an ids list" }, mix_seconds: { type: "integer", description: "Crossfade length for tracks without a beat grid, default 16" },
      shuffle: { type: "boolean" }, start_at: { type: "integer", description: "1-based track to start from" } })],
  ["stop_autoplay", "Stop autoplay (the current track keeps playing).", S({})],
  ["open_board", "Open (or with open: false, close) the full-size board view with both decks and the mixer.", S({ open: { type: "boolean" } })],
].map(([name, description, parameters]) => ({ type: "function", function: { name, description, parameters } }));

export const LABELS = { library_overview: "Looking at the library", search_tracks: "Searching", find_theme_tracks: "Finding theme tracks",
  get_tracks: "Reading track details", order_for_mixing: "Ordering for mixing", get_track_cues: "Reading cues", plan_transition: "Planning the transition",
  find_tracks_without_cues: "Checking cues", find_duplicates: "Finding duplicates", list_stick_playlists: "Reading the stick's playlists",
  check_stick: "Checking the stick's files", change_stick_playlists: "Changing playlists on the stick",
  ready_for_set: "Checking the stick for the gig", backup_stick: "Backing up the stick", list_stick_backups: "Reading backups",
  restore_stick_backup: "Restoring a backup", eject_stick: "Closing the stick", deck_status: "Looking at the decks",
  load_track: "Loading a track", deck_control: "Working the deck", set_mixer: "Setting the mixer", autoplay: "Starting autoplay",
  stop_autoplay: "Stopping autoplay", open_board: "Opening the board" };

