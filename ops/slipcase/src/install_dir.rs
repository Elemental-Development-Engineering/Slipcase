use std::{
    collections::BTreeMap,
    fs::{self, DirBuilder, File, OpenOptions},
    io::{self, Write},
    os::unix::{
        ffi::OsStrExt,
        fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
    },
    path::{Component, Path, PathBuf},
    sync::atomic::{AtomicU64, Ordering},
};

#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
pub(crate) const O_NOFOLLOW: i32 = 0x20000;
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
pub(crate) const O_NOFOLLOW: i32 = 0x8000;
#[cfg(target_os = "macos")]
pub(crate) const O_NOFOLLOW: i32 = 0x100;
unsafe extern "C" {
    fn geteuid() -> u32;
}

pub fn valid_project(s: &str) -> bool {
    s.starts_with(|c: char| c.is_ascii_lowercase() || c.is_ascii_digit())
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
}
pub fn valid_port(s: &str) -> bool {
    !s.starts_with('0') && s.bytes().all(|b| b.is_ascii_digit()) && s.parse::<u16>().is_ok()
}
pub fn valid_tag(s: &str) -> bool {
    !s.is_empty()
        && !s.starts_with('.')
        && s != "v"
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
}
pub fn valid_kind(s: &str) -> bool {
    s.starts_with(|c: char| c.is_ascii_lowercase())
        && s.len() <= 24
        && s.bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}
pub fn valid_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}
pub fn archive_path(s: &str) -> Result<String, String> {
    let (dir, name) = if let Some(n) = s.strip_prefix("/data/backups/") {
        ("/data/backups", n)
    } else {
        ("/backups", s.strip_prefix("/backups/").unwrap_or(s))
    };
    if !name.starts_with(|c: char| c.is_ascii_alphanumeric())
        || !name.ends_with(".zip")
        || name.len() > 255
        || !name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
    {
        return Err("expected a .zip filename in /backups or /data/backups".into());
    }
    Ok(format!("{dir}/{name}"))
}

pub fn parse_env(contents: &str) -> Result<BTreeMap<String, String>, String> {
    let mut result = BTreeMap::new();
    let mut lines = contents.lines().enumerate();
    while let Some((i, line)) = lines.next() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let bad = || format!("invalid .env entry on line {}", i + 1);
        let (key, raw) = line
            .strip_prefix("export ")
            .unwrap_or(line)
            .split_once('=')
            .ok_or_else(bad)?;
        let key = key.trim();
        if !key.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
            || !key.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        {
            return Err(bad());
        }
        let raw = raw.trim_start();
        let value = if let Some(quote) = raw.chars().next().filter(|c| matches!(c, '\'' | '"')) {
            let mut value = String::new();
            let mut part = &raw[1..];
            'quoted: loop {
                let mut chars = part.chars().peekable();
                while let Some(c) = chars.next() {
                    if c == quote {
                        let rest: String = chars.collect();
                        let rest = rest.trim_start();
                        if !rest.is_empty() && !rest.starts_with('#') {
                            return Err(bad());
                        }
                        break 'quoted;
                    }
                    if c == '\\' && chars.peek() == Some(&quote) {
                        chars.next();
                        value.push(quote);
                    } else if c == '\\' && quote == '"' {
                        match chars.next() {
                            Some('n') => value.push('\n'),
                            Some('t') => value.push('\t'),
                            Some('r') => value.push('\r'),
                            Some('\\') => value.push('\\'),
                            Some(other) => {
                                value.push('\\');
                                value.push(other)
                            }
                            None => value.push('\\'),
                        }
                    } else {
                        value.push(c);
                    }
                }
                part = lines.next().ok_or_else(bad)?.1;
                value.push('\n');
            }
            value
        } else {
            let end = raw
                .char_indices()
                .find(|(i, c)| *c == '#' && *i > 0 && raw[..*i].ends_with(char::is_whitespace))
                .map_or(raw.len(), |(i, _)| i);
            raw[..end].trim_end().to_owned()
        };
        result.insert(key.to_owned(), value);
    }
    Ok(result)
}

// symlink_metadata also catches dangling links, unlike Path::exists.
pub(crate) fn check_type(path: &Path, dir: bool, required: bool) -> io::Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(m) if (dir && m.is_dir()) || (!dir && m.is_file()) => Ok(true),
        Err(e) if !required && e.kind() == io::ErrorKind::NotFound => Ok(false),
        Ok(_) => Err(io::Error::other(format!(
            "unsafe file type at {}",
            path.display()
        ))),
        Err(e) => Err(io::Error::new(e.kind(), format!("{}: {e}", path.display()))),
    }
}
pub(crate) fn open_file(path: &Path) -> io::Result<File> {
    check_type(path, false, true)?;
    OpenOptions::new()
        .read(true)
        .custom_flags(O_NOFOLLOW)
        .open(path)
}
pub(crate) fn path_str(p: &Path) -> Result<&str, String> {
    p.to_str().ok_or_else(|| "path must be UTF-8".to_owned())
}

pub struct InstallDir {
    pub path: PathBuf,
    pub project: String,
    pub has_override: bool,
}
impl InstallDir {
    pub fn open(path: &Path) -> Result<Self, String> {
        let raw = path.as_os_str().as_bytes().trim_ascii_end();
        if path.file_name().is_none()
            || raw.ends_with(b"/.")
            || path.components().any(|c| c == Component::ParentDir)
        {
            return Err("choose a dedicated install directory".into());
        }
        // Strip trailing slash before lstat: POSIX follows a final symlink with a trailing slash.
        let path: PathBuf = path.components().collect();
        check_type(&path, true, true).map_err(|e| e.to_string())?;
        let path = fs::canonicalize(path).map_err(|e| e.to_string())?;
        let m = fs::metadata(&path).map_err(|e| e.to_string())?;
        // SAFETY: geteuid has no arguments or memory preconditions on either supported host.
        if m.uid() != unsafe { geteuid() } || m.mode() & 0o022 != 0 || m.mode() & 0o300 != 0o300 {
            return Err(
                "the install directory must be yours, accessible and writable only by you".into(),
            );
        }
        let check = |name: &str, dir, required| {
            check_type(&path.join(name), dir, required).map_err(|e| e.to_string())
        };
        check("compose.yaml", false, true)?;
        let has_override = check("compose.override.yaml", false, false)?;
        check("data", true, !has_override)?;
        check("backups", true, true)?;
        let env = if check(".env", false, false)? {
            let file = open_file(&path.join(".env")).map_err(|e| e.to_string())?;
            parse_env(&std::io::read_to_string(file).map_err(|e| e.to_string())?)?
        } else {
            BTreeMap::new()
        };
        // Compose defaults the project to its normalized directory basename.
        let project = env
            .get("COMPOSE_PROJECT_NAME")
            .filter(|s| !s.is_empty())
            .cloned()
            .unwrap_or_else(|| {
                path.file_name()
                    .unwrap_or_default()
                    .to_string_lossy()
                    .to_ascii_lowercase()
                    .chars()
                    .filter(|&c| {
                        c.is_ascii_lowercase() || c.is_ascii_digit() || matches!(c, '_' | '-')
                    })
                    .collect::<String>()
                    .trim_start_matches(['-', '_'])
                    .to_owned()
            });
        if !valid_project(&project) {
            return Err("invalid Compose project name".into());
        }
        if env
            .get("SLIPCASE_HTTP_PORT")
            .is_some_and(|v| !v.is_empty() && !valid_port(v))
        {
            return Err("invalid SLIPCASE_HTTP_PORT".into());
        }
        Ok(Self {
            path,
            project,
            has_override,
        })
    }
}

static SERIAL: AtomicU64 = AtomicU64::new(0);
fn temp_name(dir: &Path) -> PathBuf {
    dir.join(format!(
        ".slipcase-{}-{}",
        std::process::id(),
        SERIAL.fetch_add(1, Ordering::Relaxed)
    ))
}
pub(crate) struct Stage(pub PathBuf);
impl Stage {
    pub fn new(dir: &Path) -> io::Result<Self> {
        loop {
            let p = temp_name(dir);
            match DirBuilder::new().mode(0o700).create(&p) {
                Ok(()) => return Ok(Self(p)),
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => return Err(e),
            }
        }
    }
}
impl Drop for Stage {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
pub fn atomic_write(path: &Path, data: &[u8]) -> io::Result<()> {
    let dir = path
        .parent()
        .ok_or_else(|| io::Error::other("missing parent"))?;
    check_type(path, false, false)?;
    let stage = Stage::new(dir)?;
    let temp = stage.0.join("new");
    // create_new uses O_CREAT | O_EXCL; std also sets O_CLOEXEC on Unix.
    let mut f = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .custom_flags(O_NOFOLLOW)
        .open(&temp)?;
    f.write_all(data)?;
    f.sync_all()?;
    fs::rename(&temp, path)?;
    File::open(dir)?.sync_all()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn validators() {
        for p in ["", "_p", "-p", "Bad", "a/b"] {
            assert!(!valid_project(p));
        }
        assert!(valid_project("a_1-2"));
        for p in ["0", "080", "65536", "+80", "abc"] {
            assert!(!valid_port(p));
        }
        assert!(valid_port("65535"));
        for t in ["../v", "v", ".tag", "a/b", "a?b"] {
            assert!(!valid_tag(t));
        }
        assert!(valid_tag("v1.0.0-rc.3"));
        for a in [
            "../x.zip",
            "/tmp/a.zip",
            "-x.zip",
            "a.zip/a.zip",
            "/backups/../x.zip",
            ".zip",
        ] {
            assert!(archive_path(a).is_err());
        }
        assert!(archive_path("/data/backups/test.zip").is_ok());
        assert!(valid_kind("pre-update"));
        assert!(!valid_kind("-keep"));
        assert!(!valid_kind(&"a".repeat(25)));
    }
    #[test]
    fn dotenv() {
        let env=parse_env("# comment\nexport COMPOSE_PROJECT_NAME = 'house-1' # ok\nNOTE=\"multi\nline\"\nVALUE=a#b # note\n").unwrap();
        assert_eq!(env["COMPOSE_PROJECT_NAME"], "house-1");
        assert_eq!(env["NOTE"], "multi\nline");
        assert_eq!(env["VALUE"], "a#b");
        for s in ["missing", "A='x", "A=\"ok\" trailing", "1BAD=no"] {
            assert!(parse_env(s).is_err());
        }
    }
}
