use url::{Host, Url};

const CONFIGURED: Option<&str> = option_env!("TRACER_LIVE_ORIGIN");

fn approved(value: &str) -> Option<Url> {
    let url = Url::parse(value).ok()?;
    let named = matches!(url.host(), Some(Host::Domain(name)) if name.contains('.'));
    let bare = url.username().is_empty()
        && url.password().is_none()
        && url.query().is_none()
        && url.fragment().is_none()
        && url.path() == "/";
    (url.scheme() == "https" && named && bare).then_some(url)
}

pub fn origin() -> Option<Url> {
    CONFIGURED.and_then(approved)
}

#[cfg(test)]
mod tests {
    use super::approved;

    #[test]
    fn accepts_one_https_origin() {
        let url = approved("https://tracer.example.com").expect("an HTTPS origin");
        assert_eq!(url.as_str(), "https://tracer.example.com/");
    }

    #[test]
    fn refuses_everything_else() {
        for value in [
            "",
            "http://tracer.example.com",
            "https://user@tracer.example.com",
            "https://user:word@tracer.example.com",
            "https://tracer.example.com/path",
            "https://tracer.example.com/?next=x",
            "https://tracer.example.com/#x",
            "https://127.0.0.1",
            "https://localhost",
            "file:///C:/Windows",
            "javascript:alert(1)",
            "tracer.example.com",
        ] {
            assert!(approved(value).is_none(), "{value} was accepted");
        }
    }
}
