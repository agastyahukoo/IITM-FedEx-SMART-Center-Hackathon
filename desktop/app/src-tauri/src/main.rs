#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod backend;

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};

use backend::{Backend, Event};
use serde_json::{json, Value};
use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::{
    AppHandle, LogicalSize, Manager, RunEvent, WebviewUrl, WebviewWindow, WebviewWindowBuilder,
    WindowEvent,
};
use tauri_plugin_dialog::DialogExt;
use tauri_plugin_opener::OpenerExt;
use url::Url;

const TOLD: &str = "Object.defineProperty(window, 'tracerWindow', { value: true });";

static OWN: OnceLock<Url> = OnceLock::new();

/// The window opens at the size of the setup pages and grows once, when the app itself appears.
const SETUP: (f64, f64) = (980.0, 740.0);
const WHOLE: (f64, f64) = (1440.0, 900.0);

#[derive(Default)]
struct Held {
    grown: AtomicBool,
    backend: Mutex<Option<Backend>>,
    failed: AtomicBool,
}

impl Held {
    fn say(&self, words: &str) {
        if let Some(backend) = self
            .backend
            .lock()
            .ok()
            .as_ref()
            .and_then(|held| held.as_ref())
        {
            backend.say(words);
        }
    }

    fn put(&self, next: Option<Backend>) -> Option<Backend> {
        let mut held = self.backend.lock().ok()?;
        std::mem::replace(&mut *held, next)
    }
}

fn local(address: &str) -> Option<Url> {
    let url = Url::parse(address).ok()?;
    (url.scheme() == "http" && url.host_str() == Some("127.0.0.1") && url.port().is_some())
        .then_some(url)
}

fn splash(url: &Url) -> bool {
    match url.scheme() {
        "tauri" => url.host_str() == Some("localhost"),
        "http" => url.host_str() == Some("tauri.localhost") && url.port().is_none(),
        _ => false,
    }
}

fn served(url: &Url, own: Option<&Url>) -> bool {
    own.is_some_and(|own| own.origin() == url.origin())
}
fn asked(url: &Url, own: Option<&Url>) -> Option<String> {
    (splash(url) || served(url, own))
        .then(|| url.path().strip_prefix("/window/").map(str::to_owned))
        .flatten()
}

fn outside(app: &AppHandle, url: &Url) {
    if url.scheme() == "https" {
        let _ = app.opener().open_url(url.as_str(), None::<&str>);
    }
}

fn main_window(app: &AppHandle) -> Option<WebviewWindow> {
    app.get_webview_window("main")
}

fn tell(app: &AppHandle, detail: &Value) {
    if let Some(window) = main_window(app) {
        let _ = window.eval(format!(
            "window.dispatchEvent(new CustomEvent('tracer-window', {{ detail: {detail} }}))"
        ));
    }
}

fn tell_size(app: &AppHandle) {
    if let Some(large) = main_window(app).and_then(|window| window.is_maximized().ok()) {
        tell(app, &json!({ "maximised": large }));
    }
}

fn hear(app: &AppHandle, event: Option<Event>) {
    let held = app.state::<Held>();
    match event {
        Some(Event::Status(text)) => tell(app, &json!({ "status": text })),
        Some(Event::Ready(address)) => {
            let Some(url) = local(&address) else { return };
            let _ = OWN.set(url.clone());
            if let Some(window) = main_window(app) {
                let _ = window.navigate(url);
            }
        }
        Some(Event::Notice(text)) => tell(app, &json!({ "text": text, "kind": "info" })),
        Some(Event::Problem(text)) => tell(app, &json!({ "text": text, "kind": "warning" })),
        Some(Event::Failed(text, detail)) => {
            held.failed.store(true, Ordering::Relaxed);
            tell(
                app,
                &json!({ "text": text, "detail": detail, "kind": "error" }),
            );
        }
        None if !held.failed.load(Ordering::Relaxed) => tell(
            app,
            &json!({ "text": "Tracer's services stopped. Close Tracer and open it again.", "kind": "error" }),
        ),
        None => {}
    }
}

fn data(app: &AppHandle) -> tauri::Result<PathBuf> {
    app.path().app_local_data_dir()
}

fn start(app: &AppHandle) {
    let held = app.state::<Held>();
    held.failed.store(false, Ordering::Relaxed);
    let started = app
        .path()
        .resource_dir()
        .and_then(|folder| Ok((backend::everyday(&backend::payload(folder)), data(app)?)))
        .map_err(|error| error.to_string())
        .and_then(|(payload, data)| {
            let handle = app.clone();
            Backend::start(&payload, &data, move |event| hear(&handle, event))
                .map_err(|error| error.to_string())
        });
    match started {
        Ok(backend) => {
            held.put(Some(backend));
        }
        Err(error) => hear(
            app,
            Some(Event::Failed(
                "Tracer's services could not be started.".into(),
                error,
            )),
        ),
    }
}

fn grow(app: &AppHandle, window: &WebviewWindow) {
    if app.state::<Held>().grown.swap(true, Ordering::Relaxed)
        || window.is_maximized().unwrap_or(false)
    {
        return;
    }
    let (mut wide, mut high) = WHOLE;
    if let Ok(Some(screen)) = window.current_monitor() {
        let space = screen
            .work_area()
            .size
            .to_logical::<f64>(screen.scale_factor());
        wide = wide.min(space.width * 0.94);
        high = high.min(space.height * 0.94);
    }
    let _ = window.set_size(LogicalSize::new(wide, high));
    let _ = window.center();
}

/// The menu bar at the top of a Mac screen. Without an Edit menu, copy and paste would not work.
#[cfg(target_os = "macos")]
fn menu(app: &AppHandle) -> tauri::Result<tauri::menu::Menu<tauri::Wry>> {
    use tauri::menu::{MenuBuilder, SubmenuBuilder};
    let tracer = SubmenuBuilder::new(app, "Tracer")
        .about(None)
        .separator()
        .hide()
        .hide_others()
        .show_all()
        .separator()
        .quit()
        .build()?;
    let file = SubmenuBuilder::new(app, "File")
        .text("import", "Add a Folder of Exports…")
        .text("data", "Open the Data Folder")
        .separator()
        .close_window()
        .build()?;
    let edit = SubmenuBuilder::new(app, "Edit")
        .undo()
        .redo()
        .separator()
        .cut()
        .copy()
        .paste()
        .select_all()
        .build()?;
    let demo = SubmenuBuilder::new(app, "Demo")
        .text("break", "Break the Demo Parcel Hub")
        .text("repair", "Repair the Demo Parcel Hub")
        .build()?;
    let window = SubmenuBuilder::new(app, "Window")
        .minimize()
        .maximize()
        .fullscreen()
        .build()?;
    MenuBuilder::new(app)
        .items(&[&tracer, &file, &edit, &demo, &window])
        .build()
}

fn act(app: &AppHandle, action: &str) {
    let Some(window) = main_window(app) else {
        return;
    };
    match action {
        "drag" => drop(window.start_dragging()),
        "minimise" => drop(window.minimize()),
        "maximise" if window.is_maximized().unwrap_or(false) => drop(window.unmaximize()),
        "maximise" => drop(window.maximize()),
        "close" => leave(app),
        "app" => grow(app, &window),
        "import" => {
            let handle = app.clone();
            app.dialog().file().pick_folder(move |folder| {
                if let Some(path) = folder.and_then(|folder| folder.into_path().ok()) {
                    handle
                        .state::<Held>()
                        .say(&format!("import {}", path.display()));
                }
            });
        }
        "break" | "repair" => app.state::<Held>().say(action),
        "data" => {
            if let Ok(folder) = data(app) {
                let _ = app
                    .opener()
                    .open_path(folder.to_string_lossy(), None::<&str>);
            }
        }
        "retry" if OWN.get().is_none() => {
            let handle = app.clone();
            std::thread::spawn(move || {
                if let Some(backend) = handle.state::<Held>().put(None) {
                    backend.stop();
                }
                start(&handle);
            });
        }
        _ => {}
    }
}

fn leave(app: &AppHandle) {
    if let Some(window) = main_window(app) {
        let _ = window.hide();
    }
    let handle = app.clone();
    std::thread::spawn(move || {
        if let Some(backend) = handle.state::<Held>().put(None) {
            backend.stop();
        }
        handle.exit(0);
    });
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            if let Some(window) = main_window(app) {
                let _ = window.unminimize();
                let _ = window.set_focus();
            }
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(
            tauri_plugin_opener::Builder::new()
                .open_js_links_on_click(false)
                .build(),
        )
        .manage(Held::default())
        .on_window_event(|window, event| {
            if window.label() != "main" {
                return;
            }
            match event {
                WindowEvent::CloseRequested { api, .. } => {
                    api.prevent_close();
                    leave(window.app_handle());
                }
                WindowEvent::Resized(_) => tell_size(window.app_handle()),
                _ => {}
            }
        })
        .setup(|app| {
            let (going, opening) = (app.handle().clone(), app.handle().clone());
            let begun = AtomicBool::new(false);
            #[cfg(target_os = "macos")]
            {
                app.set_menu(menu(app.handle())?)?;
                app.on_menu_event(|app, event| act(app, event.id().as_ref()));
            }
            let window =
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()));
            #[cfg(target_os = "macos")]
            let window = window
                .title_bar_style(tauri::TitleBarStyle::Overlay)
                .hidden_title(true)
                // The buttons sit in the middle of the 52 pixel row that carries the page's name.
                .traffic_light_position(tauri::LogicalPosition::new(20.0, 26.0));
            #[cfg(not(target_os = "macos"))]
            let window = window.decorations(false);
            window
                .title("Tracer")
                .theme(Some(tauri::Theme::Dark))
                .background_color(tauri::window::Color(0x18, 0x18, 0x18, 0xff))
                .shadow(true)
                .center()
                .inner_size(SETUP.0, SETUP.1)
                .min_inner_size(900.0, 620.0)
                .disable_drag_drop_handler()
                .zoom_hotkeys_enabled(true)
                .initialization_script(TOLD)
                .on_page_load(move |window, load| {
                    if load.event() == PageLoadEvent::Finished {
                        tell_size(window.app_handle());
                        if !begun.swap(true, Ordering::Relaxed) {
                            start(window.app_handle());
                        }
                    }
                })
                .on_navigation(move |url| {
                    let ours = splash(url) || served(url, OWN.get());
                    if !ours {
                        outside(&going, url);
                    }
                    ours
                })
                .on_new_window(move |url, _| {
                    if let Some(action) = asked(&url, OWN.get()) {
                        act(&opening, &action);
                        return NewWindowResponse::Deny;
                    }
                    if served(&url, OWN.get()) {
                        return NewWindowResponse::Allow;
                    }
                    outside(&opening, &url);
                    NewWindowResponse::Deny
                })
                .build()?;
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Tracer could not start")
        .run(|app, event| {
            if let RunEvent::Exit = event {
                if let Some(backend) = app.state::<Held>().put(None) {
                    backend.stop();
                }
            }
        });
}

#[cfg(test)]
mod tests {
    use super::{asked, local, served, splash};
    use url::Url;

    #[test]
    fn shows_only_its_own_service() {
        let own = local("http://127.0.0.1:5000/#/start/x").expect("a local address");
        for (address, shown) in [
            ("http://127.0.0.1:5000/", true),
            ("http://127.0.0.1:5000/api/v1/incidents", true),
            ("blob:http://127.0.0.1:5000/7f", true),
            ("http://127.0.0.1:5001/", false),
            ("http://localhost:5000/", false),
            ("https://127.0.0.1:5000/", false),
            ("https://example.com/", false),
        ] {
            let url = Url::parse(address).expect("a valid address");
            assert_eq!(served(&url, Some(&own)), shown, "{address}");
            assert!(!served(&url, None), "{address}");
            assert!(!splash(&url), "{address}");
        }
    }

    #[test]
    fn only_its_own_pages_can_ask_for_anything() {
        let own = local("http://127.0.0.1:5000/").expect("a local address");
        for (address, action) in [
            ("http://127.0.0.1:5000/window/close", Some("close")),
            ("http://tauri.localhost/window/retry", Some("retry")),
            ("tauri://localhost/window/drag", Some("drag")),
            ("http://127.0.0.1:5001/window/close", None),
            ("https://example.com/window/close", None),
            ("http://127.0.0.1:5000/api/v1/window/close", None),
        ] {
            let url = Url::parse(address).expect("a valid address");
            assert_eq!(asked(&url, Some(&own)).as_deref(), action, "{address}");
        }
    }

    #[test]
    fn follows_no_address_away_from_this_computer() {
        for address in [
            "",
            "http://127.0.0.1/",
            "http://10.0.0.1:80/",
            "https://example.com:1/",
        ] {
            assert!(local(address).is_none(), "{address}");
        }
    }
}
