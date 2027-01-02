//! Notifications of the system itself: the Windows notification centre, or the one of a Mac.

use tauri::{AppHandle, Builder, Wry};

#[cfg(windows)]
pub fn ready(builder: Builder<Wry>) -> Builder<Wry> {
    builder
}

/// Choosing the notification opens Tracer at the page it is about. Windows shows it under the name
/// and icon of the Start menu entry, which carries the same identifier.
#[cfg(windows)]
pub fn send(app: &AppHandle, title: &str, body: &str, open: String) {
    use tauri_winrt_notification::Toast;
    let (handle, name) = (app.clone(), app.config().identifier.clone());
    let _ = Toast::new(&name)
        .title(title)
        .text1(body)
        .on_activated(move |_| {
            crate::show(&handle, &open);
            Ok(())
        })
        .show();
}

#[cfg(not(windows))]
pub fn ready(builder: Builder<Wry>) -> Builder<Wry> {
    builder.plugin(tauri_plugin_notification::init())
}

/// A Mac brings the app to the front by itself when its notification is chosen.
#[cfg(not(windows))]
pub fn send(app: &AppHandle, title: &str, body: &str, _open: String) {
    use tauri_plugin_notification::NotificationExt;
    let _ = app.notification().builder().title(title).body(body).show();
}
