//! Headless driver for DJ USB Tkit's backend (github.com/haivala/dj-usb-tkit, AGPL-3.0).
//!
//! It calls the same BackendService methods the desktop app's buttons call.
//! Every export is forced to ADDITIVE mode (prune_stale: false). The app's
//! on-stick backup is off: recordstick (src/dj4eva/addtracks.py) backs up PIONEER/ first.
//!
//!   tkit-driver <data_dir> scan <folder>...          add source folders (index tags)
//!   tkit-driver <data_dir> playlist <name> <list> [folder]  playlist from a file of paths (one per line)
//!   tkit-driver <data_dir> unlist <name> <idfile>   remove track ids (one per line) from a playlist
//!   tkit-driver <data_dir> list                      print id<TAB>filePath of every library track
//!   tkit-driver <data_dir> unsource <folder>         remove a source folder from the library
//!   tkit-driver <data_dir> analyze <name>            analyze that playlist's tracks (resumable)
//!   tkit-driver <data_dir> check <usb_root>          select USB + read-only check, print JSON
//!   tkit-driver <data_dir> export <usb_root> <name>  additive export of one playlist
use backend::service::BackendService;
use serde_json::{Value, json};
use std::path::Path;

fn fail(what: &str, err: impl std::fmt::Debug) -> ! {
    eprintln!("{what} failed: {err:?}");
    std::process::exit(1);
}

fn req<T: serde::de::DeserializeOwned>(v: Value) -> T {
    serde_json::from_value(v).unwrap_or_else(|e| fail("request", e))
}

fn print<T: serde::Serialize>(label: &str, v: &T) {
    println!("{label}: {}", serde_json::to_string_pretty(v).unwrap_or_default());
}

fn playlist_id(svc: &BackendService, name: &str) -> Option<String> {
    svc.playlists_state()
        .unwrap_or_else(|e| fail("playlists_state", e))
        .playlists
        .into_iter()
        .find(|p| p.name == name)
        .map(|p| p.id)
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 3 {
        eprintln!("see the header of src/main.rs for usage");
        std::process::exit(2);
    }
    let data_dir = &a[1];
    backend::service::usb::staging::init_cache_root(Path::new(data_dir));
    let svc = BackendService::new(data_dir).unwrap_or_else(|e| fail("open backend", e));
    match a[2].as_str() {
        "scan" => {
            let r = svc
                .add_source_folders(req(json!({ "paths": &a[3..] })))
                .unwrap_or_else(|e| fail("add_source_folders", e));
            print("scan", &r);
        }
        "playlist" => {
            let name = &a[3];
            let wanted: Vec<String> = std::fs::read_to_string(&a[4])
                .unwrap_or_else(|e| fail("read list", e))
                .lines()
                .map(str::trim)
                .filter(|l| !l.is_empty())
                .map(String::from)
                .collect();
            let items = svc
                .browse_source_files(req(json!({ "query": "", "limit": 0 })))
                .unwrap_or_else(|e| fail("browse_source_files", e))
                .items;
            let items = serde_json::to_value(items).unwrap();
            let items = items.as_array().cloned().unwrap_or_default();
            let mut ids = Vec::new();
            for w in &wanted {
                let nfc = |s: &str| s.chars().collect::<String>();
                match items.iter().find(|t| t["filePath"].as_str().map(nfc) == Some(nfc(w))) {
                    Some(t) => ids.push(t["id"].as_str().unwrap().to_string()),
                    None => eprintln!("NOT IN LIBRARY: {w}"),
                }
            }
            let folder_id = a.get(5).map(|f| {
                svc.playlists_state()
                    .unwrap_or_else(|e| fail("playlists_state", e))
                    .folders
                    .into_iter()
                    .find(|x| &x.name == f)
                    .map(|x| x.id)
                    .unwrap_or_else(|| {
                        svc.create_playlist_folder(req(json!({ "name": f })))
                            .unwrap_or_else(|e| fail("create_playlist_folder", e))
                            .folder_id
                    })
            });
            let id = playlist_id(&svc, name).unwrap_or_else(|| {
                svc.create_playlist(req(json!({ "name": name, "folderId": folder_id })))
                    .unwrap_or_else(|e| fail("create_playlist", e))
                    .playlist_id
            });
            let roots: Vec<String> = svc
                .get_library_sources()
                .unwrap_or_else(|e| fail("get_library_sources", e))
                .folders
                .into_iter()
                .map(|f| f.path)
                .collect();
            svc.add_library_selection_to_playlists(req(json!({
                "playlistIds": [id], "sourceRoots": roots, "trackIds": ids
            })))
            .unwrap_or_else(|e| fail("add_library_selection_to_playlists", e));
            println!("playlist {name} ({id}): {} of {} tracks matched", ids.len(), wanted.len());
        }
        "list" => {
            let items = svc
                .browse_source_files(req(json!({ "query": "", "limit": 0 })))
                .unwrap_or_else(|e| fail("browse_source_files", e))
                .items;
            for t in serde_json::to_value(items).unwrap().as_array().unwrap() {
                println!("{}\t{}", t["id"].as_str().unwrap_or(""), t["filePath"].as_str().unwrap_or(""));
            }
        }
        "unlist" => {
            let id = playlist_id(&svc, &a[3]).unwrap_or_else(|| fail("playlist", "not found"));
            let ids: Vec<String> = std::fs::read_to_string(&a[4])
                .unwrap_or_else(|e| fail("read ids", e))
                .lines().map(str::trim).filter(|l| !l.is_empty()).map(String::from).collect();
            if !ids.is_empty() {
                svc.remove_tracks_from_playlist(req(json!({ "playlistId": id, "trackIds": ids })))
                    .unwrap_or_else(|e| fail("remove_tracks_from_playlist", e));
            }
            println!("unlisted {} from {}", ids.len(), a[3]);
        }
        "unsource" => {
            let r = svc
                .remove_source_folder(req(json!({ "path": &a[3] })))
                .unwrap_or_else(|e| fail("remove_source_folder", e));
            print("unsource", &r);
        }
        "analyze" => {
            let id = playlist_id(&svc, &a[3]).unwrap_or_else(|| fail("playlist", "not found"));
            let mut n = 0usize;
            let r = svc
                .analyze_new_tracks_with_progress(req(json!({ "playlistIds": [id] })), |p| {
                    if p.track_ready {
                        n += 1;
                        eprintln!("analyzed {n} (failed={})", p.failed);
                    }
                })
                .unwrap_or_else(|e| fail("analyze_new_tracks", e));
            print("analyze", &r);
        }
        "check" => {
            let usb = &a[3];
            let s = svc
                .select_usb(req(json!({ "path": usb })))
                .unwrap_or_else(|e| fail("select_usb", e));
            print("select_usb", &s);
            let d = svc
                .run_usb_diagnostics_with_progress(req(json!({ "usbRoot": usb })), |_, _, _| {})
                .unwrap_or_else(|e| fail("run_usb_diagnostics", e));
            print("diagnostics", &d);
        }
        "export" => {
            let (usb, name) = (&a[3], &a[4]);
            let id = playlist_id(&svc, name).unwrap_or_else(|| fail("playlist", "not found"));
            let r = svc
                .export_to_usb_with_progress(
                    req(json!({
                        "usbRoot": usb,
                        "playlistId": id,
                        "options": {
                            "includeArtwork": true,
                            "includeAnalysis": true,
                            "pruneStale": false,
                            "backupBeforeExport": false
                        }
                    })),
                    |a, b, c| eprintln!("export progress {a:?} {b:?} {c:?}"),
                )
                .unwrap_or_else(|e| fail("export_to_usb", e));
            print("export", &r);
        }
        other => fail("command", other),
    }
}
