// Every command the app has is listed here, so each one needs an explicit grant in a
// capability (capabilities/local.json for the app's own screens; the workspace's origin
// gets its grant at run time, in lib.rs). Nothing is allowed by default.
fn main() {
    // the update signing key's public half, built in (scripts/desktop.sh sets it)
    println!("cargo:rerun-if-env-changed=SECOND_SELF_UPDATE_PUBKEY");
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&[
            // the app's own screens
            "connect",
            "look_again",
            // the workspace's own page, from its one configured origin
            "app_info",
            "sessions_look",
            "sessions_read",
            "sessions_sent",
            "voice_listen",
            "voice_stop",
            "update",
            "clipboard_text",
            // the window's colour, and View > Projects in a Mac's menu bar
            "window_tone",
            "menu_projects",
        ]),
    ))
    .expect("tauri build step failed");
}
