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
players such as the XDJ-XZ) but not exportLibrary.db (newer players); say so if the stick has one.

When the DJ asks for a rundown of their stick: call library_overview, then check_stick, then find_duplicates
(limit 10). Reply in short sections: the library (tracks, hours, main genres, BPM range, playlists); health (missing
audio or analysis files; files the browser can't check because of hidden characters in their names are probably fine);
duplicates (how many, two or three examples); then two to four concrete things to do. End by offering to build a set.

check_stick checks every file on the stick and takes 10-30 seconds.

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
  ["find_tracks_without_cues", "Which tracks have no hot or memory cues yet. Pass ids to check some (e.g. a playlist's), or none for the whole stick. limit caps how many are listed (default 100); the counts cover everything checked.", S({ ids, limit: { type: "integer" } })],
  ["find_duplicates", "The same song stored more than once, with which copy to keep and why. Read-only.", S({ ids, limit: { type: "integer" } })],
  ["list_stick_playlists", "The stick's playlists and folders as the player shows them, with ids and track counts.", S({})],
  ["check_stick", "Check that every track's audio and analysis file is on the stick. Takes 10-30 s.", S({ limit: { type: "integer" } })],
  ["change_stick_playlists", "Edit playlists on the stick in one checked write. The DJ approves in a dialog. Each change has 'op': create {name, ids, folder?, position?}; create_folder {name, folder?}; rename {target, name}; delete {target, recursive?}; set_tracks {target, ids}; add_tracks {target, ids, position?}; remove_tracks {target, ids}; move {target, folder, position?}. target/folder: id from list_stick_playlists, a name, or a path like 'Gigs/Friday'; folder null = top level. ids are track ids in play order; position is 0-based.",
    S({ changes: { type: "array", items: { type: "object" } } }, ["changes"])],
].map(([name, description, parameters]) => ({ type: "function", function: { name, description, parameters } }));

export const LABELS = { library_overview: "Looking at the library", search_tracks: "Searching", find_theme_tracks: "Finding theme tracks",
  get_tracks: "Reading track details", order_for_mixing: "Ordering for mixing", get_track_cues: "Reading cues",
  find_tracks_without_cues: "Checking cues", find_duplicates: "Finding duplicates", list_stick_playlists: "Reading the stick's playlists",
  check_stick: "Checking the stick's files", change_stick_playlists: "Changing playlists on the stick" };

