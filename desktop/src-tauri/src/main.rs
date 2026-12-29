#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod live;

use tauri::{webview::NewWindowResponse, AppHandle, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_opener::OpenerExt;
use url::Url;

#[tauri::command]
fn live_configured() -> bool {
    live::origin().is_some()
}

#[tauri::command]
fn open_live(app: AppHandle) -> Result<(), String> {
    let origin = live::origin().ok_or("no live address is configured")?;
    app.opener()
        .open_url(origin.as_str(), None::<&str>)
        .map_err(|_| "the browser could not be opened".to_owned())
}

fn own_page(url: &Url) -> bool {
    match url.scheme() {
        "tauri" => url.host_str() == Some("localhost"),
        "http" => url.host_str() == Some("tauri.localhost") && url.port().is_none(),
        _ => false,
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(
            tauri_plugin_opener::Builder::new()
                .open_js_links_on_click(false)
                .build(),
        )
        .invoke_handler(tauri::generate_handler![live_configured, open_live])
        .setup(|app| {
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Tracer Review")
                .inner_size(1280.0, 820.0)
                .min_inner_size(960.0, 640.0)
                .disable_drag_drop_handler()
                .on_navigation(own_page)
                .on_new_window(|_, _| NewWindowResponse::Deny)
                .on_download(|_, _| false)
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("Tracer Review could not start");
}

#[cfg(test)]
mod tests {
    use super::own_page;
    use url::Url;

    #[test]
    fn stays_on_its_own_page() {
        for (address, stays) in [
            ("http://tauri.localhost/index.html", true),
            ("tauri://localhost/", true),
            ("http://tauri.localhost:8080/", false),
            ("http://tauri.localhost.example.com/", false),
            ("https://example.com/", false),
            ("http://localhost:8000/", false),
            ("file:///etc/hosts", false),
            ("data:text/html,x", false),
        ] {
            let url = Url::parse(address).expect("a valid address");
            assert_eq!(own_page(&url), stays, "{address}");
        }
    }
}
