fn main() {
    println!("cargo:rerun-if-env-changed=TRACER_LIVE_ORIGIN");
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(&["live_configured", "open_live"]),
        ),
    )
    .expect("the Tauri configuration is not valid");
}
