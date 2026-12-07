use std::{
    cell::RefCell,
    collections::VecDeque,
    env,
    ffi::OsString,
    io,
    os::unix::{ffi::OsStrExt, process::ExitStatusExt},
    path::{Path, PathBuf},
    process::{Command, ExitStatus, Stdio},
};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Program {
    Docker,
    Curl,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Mode {
    Capture,
    Stream,
}
#[derive(Debug, Clone, Eq, PartialEq)]
pub struct Call {
    pub program: Program,
    pub args: Vec<String>,
    pub cwd: PathBuf,
    pub mode: Mode,
}
#[derive(Default, Clone, Eq, PartialEq)]
pub struct Output {
    pub code: u8,
    pub stdout: String,
    pub stderr: String,
}
impl Output {
    pub fn ok(s: impl Into<String>) -> Self {
        Self {
            stdout: s.into(),
            ..Self::default()
        }
    }
    pub fn error(code: u8, message: impl AsRef<str>) -> Self {
        Self {
            code,
            stderr: format!("slipcase: {}\n", message.as_ref()),
            ..Self::default()
        }
    }
}
pub trait CommandRunner {
    fn execute(&self, call: &Call) -> io::Result<Output>;
}
pub struct RealRunner;
const PATH: &str = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin";
fn code(status: ExitStatus) -> u8 {
    status
        .code()
        .or_else(|| status.signal().map(|s| 128 + s))
        .and_then(|v| v.try_into().ok())
        .unwrap_or(1)
}
fn child(call: &Call) -> io::Result<Command> {
    let name = match call.program {
        Program::Docker => "docker",
        Program::Curl => "curl",
    };
    let bin = PATH
        .split(':')
        .map(|dir| Path::new(dir).join(name))
        .find(|p| p.is_file())
        .ok_or_else(|| io::Error::new(io::ErrorKind::NotFound, format!("{name} is required")))?;
    let mut cmd = Command::new(bin);
    cmd.args(&call.args)
        .current_dir(&call.cwd)
        .env("PATH", PATH)
        .stdin(Stdio::null());
    if call.program == Program::Docker && call.args.first().is_some_and(|s| s == "compose") {
        scrub_compose_env(&mut cmd, env::vars_os().map(|(key, _)| key));
    }
    Ok(cmd)
}

fn scrub_compose_env(cmd: &mut Command, keys: impl Iterator<Item = OsString>) {
    for key in keys {
        if key.as_bytes().starts_with(b"COMPOSE_") {
            cmd.env_remove(key);
        }
    }
    for key in ["PUID", "PGID", "SLIPCASE_BIND", "SLIPCASE_HTTP_PORT"] {
        cmd.env_remove(key);
    }
}
impl CommandRunner for RealRunner {
    fn execute(&self, call: &Call) -> io::Result<Output> {
        let mut cmd = child(call)?;
        match call.mode {
            Mode::Capture => {
                let o = cmd.output()?;
                Ok(Output {
                    code: code(o.status),
                    stdout: if call.program == Program::Curl && o.status.success() {
                        // Never hash or install a lossy rendering of a release asset.
                        String::from_utf8(o.stdout)
                            .map_err(|_| io::Error::other("release text asset is not UTF-8"))?
                    } else {
                        String::from_utf8_lossy(&o.stdout).into_owned()
                    },
                    stderr: String::from_utf8_lossy(&o.stderr).into_owned(),
                })
            }
            Mode::Stream => Ok(Output {
                code: code(cmd.status()?),
                ..Output::default()
            }),
        }
    }
}

/// Scripted answers and exact invocations for end-to-end tests without a Docker daemon.
#[derive(Default)]
pub struct FakeRunner {
    replies: RefCell<VecDeque<Output>>,
    calls: RefCell<Vec<Call>>,
}
impl FakeRunner {
    pub fn new(replies: impl IntoIterator<Item = Output>) -> Self {
        Self {
            replies: RefCell::new(replies.into_iter().collect()),
            ..Self::default()
        }
    }
    pub fn calls(&self) -> Vec<Call> {
        self.calls.borrow().clone()
    }
    pub fn remaining(&self) -> usize {
        self.replies.borrow().len()
    }
}
impl CommandRunner for FakeRunner {
    fn execute(&self, call: &Call) -> io::Result<Output> {
        self.calls.borrow_mut().push(call.clone());
        self.replies.borrow_mut().pop_front().ok_or_else(|| {
            io::Error::other(format!(
                "unexpected {:?} invocation: {:?}",
                call.program, call.args
            ))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scrubs_all_compose_overrides_including_unknown_keys() {
        let mut cmd = Command::new("docker");
        let keys = [
            "COMPOSE_PROJECT_NAME",
            "COMPOSE_ENV_FILES",
            "COMPOSE_FILE",
            "COMPOSE_FUTURE_KEY",
            "PUID",
            "PGID",
            "SLIPCASE_BIND",
            "SLIPCASE_HTTP_PORT",
        ];
        for key in keys {
            cmd.env(key, "untrusted");
        }
        cmd.env("DOCKER_CONTEXT", "local");
        scrub_compose_env(&mut cmd, keys.into_iter().map(OsString::from));
        let changes: std::collections::BTreeMap<_, _> = cmd.get_envs().collect();
        for key in keys {
            assert_eq!(changes[std::ffi::OsStr::new(key)], None);
        }
        assert_eq!(
            changes[std::ffi::OsStr::new("DOCKER_CONTEXT")],
            Some(std::ffi::OsStr::new("local"))
        );
    }
}
