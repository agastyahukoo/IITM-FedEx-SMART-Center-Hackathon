use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use serde_json::Value;

const PATIENCE: Duration = Duration::from_secs(30);

#[derive(Debug, PartialEq)]
pub enum Event {
    Status(String),
    Ready(String),
    Notice(String),
    Problem(String),
    Failed(String, String),
}

pub fn event_of(line: &str) -> Option<Event> {
    let value: Value = serde_json::from_str(line).ok()?;
    let word = |name: &str| {
        value
            .get(name)
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_owned()
    };
    match value.get("event")?.as_str()? {
        "status" => Some(Event::Status(word("text"))),
        "ready" => Some(Event::Ready(word("url"))),
        "notice" => Some(Event::Notice(word("text"))),
        "problem" => Some(Event::Problem(word("text"))),
        "failed" => Some(Event::Failed(word("text"), word("detail"))),
        _ => None,
    }
}

pub struct Backend {
    child: Mutex<Option<Child>>,
    input: Mutex<Option<ChildStdin>>,
}

fn command(payload: &Path) -> Command {
    if cfg!(windows) {
        return Command::new(payload.join("python").join("python.exe"));
    }
    let own = payload.join("python").join("bin").join("python3");
    if own.is_file() {
        return Command::new(own);
    }
    Command::new(std::env::var_os("TRACER_APP_PYTHON").unwrap_or_else(|| "python3".into()))
}

pub fn payload(resources: PathBuf) -> PathBuf {
    if cfg!(not(windows)) {
        if let Some(folder) = std::env::var_os("TRACER_APP_PAYLOAD") {
            return folder.into();
        }
    }
    resources.join("payload")
}
pub fn everyday(path: &Path) -> PathBuf {
    match path.to_str().and_then(|text| text.strip_prefix(r"\\?\")) {
        Some(rest) if rest.as_bytes().get(1) == Some(&b':') => rest.into(),
        _ => path.to_owned(),
    }
}

impl Backend {
    pub fn start(
        payload: &Path,
        data: &Path,
        heard: impl Fn(Option<Event>) + Send + 'static,
    ) -> std::io::Result<Self> {
        let mut command = command(payload);
        command
            .args(["-X", "utf8"])
            .arg(payload.join("app").join("launcher.py"))
            .arg("--data")
            .arg(data)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000);
        }
        let mut child = command.spawn()?;
        let input = child.stdin.take();
        if let Some(output) = child.stdout.take() {
            std::thread::spawn(move || {
                for line in BufReader::new(output).lines().map_while(Result::ok) {
                    if let Some(event) = event_of(&line) {
                        heard(Some(event));
                    }
                }
                heard(None);
            });
        }
        Ok(Self {
            child: Mutex::new(Some(child)),
            input: Mutex::new(input),
        })
    }

    pub fn say(&self, words: &str) {
        if words.contains(['\n', '\r']) {
            return;
        }
        if let Some(input) = self
            .input
            .lock()
            .ok()
            .as_mut()
            .and_then(|held| held.as_mut())
        {
            let _ = writeln!(input, "{words}").and_then(|()| input.flush());
        }
    }

    pub fn stop(&self) {
        if let Ok(mut held) = self.input.lock() {
            held.take();
        }
        let Some(mut child) = self.child.lock().ok().and_then(|mut held| held.take()) else {
            return;
        };
        let started = Instant::now();
        while started.elapsed() < PATIENCE {
            if !matches!(child.try_wait(), Ok(None)) {
                return;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let _ = child.kill();
    }
}

#[cfg(test)]
mod tests {
    use std::path::{Path, PathBuf};

    use super::{event_of, everyday, Event};

    #[test]
    fn gives_postgresql_paths_it_understands() {
        for (given, wanted) in [
            (r"\\?\C:\Users\a b\Tracer", r"C:\Users\a b\Tracer"),
            (r"C:\Users\Tracer", r"C:\Users\Tracer"),
            (r"\\?\UNC\server\share", r"\\?\UNC\server\share"),
            ("/usr/lib/tracer", "/usr/lib/tracer"),
        ] {
            assert_eq!(everyday(Path::new(given)), PathBuf::from(wanted));
        }
    }

    #[test]
    fn reads_only_known_events() {
        assert_eq!(
            event_of(r#"{"event":"ready","url":"http://127.0.0.1:5000/"}"#),
            Some(Event::Ready("http://127.0.0.1:5000/".into()))
        );
        assert_eq!(
            event_of(r#"{"event":"failed","text":"a","detail":"b"}"#),
            Some(Event::Failed("a".into(), "b".into()))
        );
        for line in ["", "text", "[]", r#"{"event":"run"}"#, r#"{"event":1}"#] {
            assert_eq!(event_of(line), None, "{line}");
        }
    }
}
